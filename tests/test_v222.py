"""v2.2.2 시험: 실제 질문에서 틀린 것 고치기, 출발·도착 시각 정하기, 언어를 바꾸면 카드도 (tasks/prd-questions-time-lang-v2.2.2.md US-017).

카카오는 tests/fixtures/kakao_v222.json에 기록해 둔 응답을 돌려주는 가짜 (만들기: tests/fixtures/record_kakao_v222.py).
그 파일은 카카오 검색 결과라 저장소에 올리지 않는다 (kakao.py: 결과를 저장하지 않음). 없으면 장소 시험은 건너뛴다.
로컬 서버(scripts/web.py)도 저장소에 없으므로, 없으면 그 시험은 건너뛴다.
Gemini·Supabase를 부르지 않는다. 시각 칩·도착 기준 카드·언어 바꾸기 화면 동작은 브라우저에서 확인한다 (PRD 10장).
"""

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from test_server import REAL_ASK, SEEN, client, rows  # noqa: E402,F401 — pytest 준비물 (환경 변수를 먼저 정함)

import agent as A  # noqa: E402
import busdb  # noqa: E402
import kakao  # noqa: E402
import planner as P  # noqa: E402
import server as S  # noqa: E402
import webapi as WA  # noqa: E402

FIX_PATH = ROOT / "tests" / "fixtures" / "kakao_v222.json"
FIX = json.loads(FIX_PATH.read_text(encoding="utf-8")) if FIX_PATH.exists() else None
I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 8, 14, 0)        # 화요일(평일) 낮
JNUH = (33.469125, 126.547579)            # 제주대학교병원 정류장 (실제 질문 '제주한라병원'을 물은 사람 근처)
MANJANG = "33.530981,126.771879"          # 만장굴 정류장
NEW_KEYS = {"when_now", "when_depart", "when_arrive", "when_done", "when_to_now", "when_label", "when_date", "when_time",
            "when_chip_now", "when_chip_depart", "when_chip_arrive", "day_today", "day_tomorrow", "day_md", "when_past",
            "when_reset", "err_past_time", "route_sum_arrive", "route_none_arrive", "route_late", "route_none_depart",
            "route_walk_leave", "card_slack", "card_late", "route_last_today", "route_next_day", "route_none_all",
            "meta_route_when", "ans_lang_note"}


@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=NOW)


@pytest.fixture(autouse=True)
def no_real_kakao(monkeypatch):
    """시험 중 실제 카카오를 부르지 않는다 (키는 test_server가 'test'로 둠). 가짜가 필요한 시험은 fake_kakao를 쓴다."""
    def boom(*a, **k):
        raise RuntimeError("시험 중 실제 카카오 호출")
    for name in ("search", "address", "reverse"):
        monkeypatch.setattr(kakao, name, boom)


@pytest.fixture()
def fake_kakao(monkeypatch):
    """기록한 카카오 응답. 부른 검색어와 by_distance를 남긴다 (FR-1: 이름이 잘 맞는 순으로만 찾음)."""
    if FIX is None:
        pytest.skip("카카오 기록 파일 없음 — python -X utf8 tests/fixtures/record_kakao_v222.py로 만든다")
    seen = []

    def search(q, size=5, near=None, by_distance=True):
        seen.append(("search", q, by_distance))
        out = [dict(x) for x in FIX["keyword"].get(q, [])]
        for x in out:
            x["distance_m"] = round(P.haversine(near[0], near[1], x["lat"], x["lon"])) if near else None
        return out

    def address(q, size=3):
        seen.append(("address", q))
        return [dict(x) for x in FIX["address"].get(q, [])]

    monkeypatch.setattr(kakao, "available", lambda: True)
    monkeypatch.setattr(kakao, "search", search)
    monkeypatch.setattr(kakao, "address", address)
    return seen


@pytest.fixture()
def near_jnuh(db):
    db.location = JNUH
    yield db
    db.location = None


# ---------- A. 장소 이름은 이름이 맞는 곳 먼저 (US-002) ----------
def test_full_name_picks_that_place_not_the_nearest(near_jnuh, fake_kakao):
    """실제 질문(👎): '제주한라병원'이 사용자 근처 '한라속시원내과의원'이 되었다."""
    r = near_jnuh.search_place("제주한라병원")
    assert r["places"][0]["name"] == "제주한라병원" and r["match"] == "exact"
    e = near_jnuh._endpoint("제주한라병원")
    assert e["label"] == "제주한라병원" and "카카오" in e["how"]
    assert all(x[2] is False for x in fake_kakao if x[0] == "search"), "거리순(20km) 검색을 쓰지 않음"


def test_short_name_and_spaced_name(near_jnuh, fake_kakao):
    assert near_jnuh.search_place("한라병원")["places"][0]["name"] == "제주한라병원"
    for q in ("제주관광대학교", "제주 관광대학교"):
        assert near_jnuh.search_place(q)["places"][0]["name"] == "제주관광대학교", q
    assert near_jnuh.search_place("만장굴")["places"][0]["name"] == "만장굴"


def test_chain_name_picks_nearest_branch(near_jnuh, fake_kakao):
    r = near_jnuh.search_place("스타벅스")
    branches = [x for x in FIX["keyword"]["스타벅스"] if x["name"].startswith("스타벅스") and x["name"].endswith("점")]
    nearest = min(branches, key=lambda x: P.haversine(*JNUH, x["lat"], x["lon"]))
    assert r["match"] == "prefix" and r["places"][0]["name"] == nearest["name"]


def test_pick_place_order():
    xs = [{"name": "한라속시원내과의원", "lat": 33.47, "lon": 126.55}, {"name": "제주한라병원", "lat": 33.49, "lon": 126.48}]
    assert busdb.pick_place("제주 한라병원", xs)[0]["name"] == "제주한라병원"  # 띄어쓰기는 무시
    assert busdb.pick_place("없는이름", xs) == (xs[0], "top")
    assert busdb.pick_place("x", []) == (None, None)


# ---------- A. 주소, 몰래 바꾸지 않기 (US-003) ----------
def test_address_like_and_query():
    assert busdb.address_like("제주시 남성로 7, 1") and busdb.address_like("광양9길 10") and busdb.address_like("이도이동 1176-1")
    assert not busdb.address_like("제주한라병원") and not busdb.address_like("281번")
    assert busdb.address_query("제주시 남성로 7, 1") == "제주시 남성로 7"
    assert busdb.address_query("광양9길 10 (제주시청)") == "광양9길 10"
    assert busdb.address_query("이도이동 1176-1 2층") == "이도이동 1176-1"


def test_address_goes_to_address_search_not_a_fuzzy_stop(db, fake_kakao):
    """실제 질문: '제주시 남성로 7, 1'이 점수 0.8인 '대천환승정류장'으로 말없이 바뀌었다."""
    e = db._endpoint("제주시 남성로 7, 1")
    assert "error" not in e and "주소" in e["how"] and "대천" not in e["label"]
    assert ("address", "제주시 남성로 7") in fake_kakao
    e2 = db._endpoint("광양9길 10")
    assert "주소" in e2["how"] and e2["label"]
    r = db.search_place("제주시 남성로 7, 1")
    assert r["via"] == "주소 검색" and r["match"] == "address"


def test_unknown_place_is_asked_back_with_candidates(db, fake_kakao):
    e = db._endpoint("제대한빛누리관")
    assert "error" in e and "되물을 것" in e["error"] and isinstance(e["candidates"], list)
    r = db.plan_trip("제대한빛누리관", "제주국제공항")
    assert "error" in r and not r.get("options")


def test_kakao_error_falls_back_to_stop_names(db, monkeypatch):
    monkeypatch.setattr(kakao, "available", lambda: True)
    monkeypatch.setattr(kakao, "search", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("카카오 API 쿼터 초과(429)")))
    r = db.search_place("제주대학교병원")
    assert "kakao_error" in r and r["places"] and r["places"][0]["source"] == "정류소"


# ---------- A. 오타 ㅐ/ㅔ (US-004) ----------
def test_typo_variants():
    v = busdb.typo_variants("펩렙제주")
    assert "팹랩제주" in v and all(x.endswith("제주") for x in v), "'제주'는 바꾸지 않음"
    assert len(v) == len(set(v)) and "펩렙제주" not in v
    assert v.index("팹랩제주") == 0, "바꾼 음절이 많은 것부터"
    assert busdb.typo_variants("제주시청") == [] and busdb.typo_variants("abc") == []
    assert all(x[3:] == "에에에" for x in busdb.typo_variants("에에에에에에")), "앞 3음절만"


def test_typo_is_fixed_and_told(db, fake_kakao):
    r = db.search_place("펩렙제주")
    assert r["typo_fixed"] == "팹랩제주" and "팹랩" in r["places"][0]["name"] and "밝힐 것" in r["note"]
    e = db._endpoint("펩렙제주")
    assert e.get("typo_fixed") == "팹랩제주"


# ---------- D. 경로가 없을 때 (US-005) ----------
def test_no_route_after_the_last_bus(db):
    """실제 질문: 15시에 만장굴 → 제주대학교, '경로 없음'만 답했다."""
    r = db.plan_trip(MANJANG, "제주대학교", depart_at="15:02")
    nr = r["no_route"]
    assert not r["options"] and nr["reason"] == "after_last"
    assert "04:00" <= nr["last_today"] < "15:02"
    nd = nr["next_day"]
    assert nd["day"]["date"] == "2026-12-09" and 1 <= len(nd["options"]) <= 2
    assert all(o["leave_at"] >= "04:00" and "wait_min" not in o for o in nd["options"])
    assert "_geo" in nd["options"][0], "다음 날 경로도 지도에 그림"


def test_no_route_late_at_night(db):
    r = db.plan_trip("제주대학교병원", "제주국제공항", depart_at="23:11")
    assert not r["options"] and r["no_route"]["last_today"] and r["no_route"]["next_day"]["options"]


# ---------- B. 도착 기준 (US-010) ----------
PAIRS = [("제주국제공항", "제주대학교병원"), ("제주시청", "중문관광단지"), ("제주버스터미널", "성산일출봉"),
         ("한라병원", "제주대학교"), ("동문시장", "제주시청")]  # v2.2 다섯 쌍 (도청은 정류장 이름이 없어 제주대학교로)


def _hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


@pytest.mark.parametrize("pair", PAIRS)
def test_arrive_by_matches_minute_by_minute_scan(db, pair):
    """정답: 도착 시각부터 1분씩 앞당겨 가며 그 시각까지 닿는 경로가 처음 생기는 출발 시각 (지금 방식 탐색 그대로)."""
    o, d = db._endpoint(pair[0]), db._endpoint(pair[1])
    acc, egr = db._access(o), db._access(d)
    net = db._day(db.day_info("2026-12-09"))["net"]
    for T in ("09:00", "14:00", "19:00"):
        r = db.plan_trip(pair[0], pair[1], arrive_by=T, date="2026-12-09")
        t_end = busdb.parse_hhmm(T)
        best = next(t for t in range(t_end, t_end - busdb.ARRIVE_WINDOW, -1)
                    if any(j["arrive"] <= t_end for j in net.plan(acc, egr, t) or []))
        opts = r["options"]
        assert r["mode"] == "arrive" and r["arrive_by"] == T and 1 <= len(opts) <= 3, (pair, T)
        if max(x["leave_at"] for x in opts) != _hm(best):
            # 더 늦게 떠나는 경로가 빠진 것은 '환승 1회 = 5분' 규칙일 때만 (예: 12:10 환승 1회 대신 12:07 바로 가는 111번)
            js = [j for j in net.plan(acc, egr, best) if j["arrive"] <= t_end]
            x = min((db._format_journey(j, best, o, d) for j in js), key=lambda x: x["transfers"])
            assert any(y["transfers"] < x["transfers"] and best - busdb.parse_hhmm(y["leave_at"]) < busdb.TRANSFER_COST * (x["transfers"] - y["transfers"])
                       for y in opts), (pair, T, [x["leave_at"] for x in opts], _hm(best))
        assert all(x["arrive_at"] <= T and x["slack_min"] == t_end - busdb.parse_hhmm(x["arrive_at"]) for x in opts), (pair, T)
        assert all("wait_min" not in x for x in opts)


def test_arrive_by_is_fast_enough(db):
    for a, b in PAIRS:  # 데우기
        db.plan_trip(a, b, arrive_by="14:00", date="2026-12-09")
    worst = 0.0
    for _ in range(3):
        for a, b in PAIRS:
            t = time.perf_counter()
            db.plan_trip(a, b, arrive_by="14:00", date="2026-12-09")
            worst = max(worst, time.perf_counter() - t)
    assert worst <= 1.5, worst


def test_arrive_by_too_early_gives_late_option(db):
    r = db.plan_trip(MANJANG, "제주대학교", arrive_by="06:00", date="2026-12-09")
    late = r["late_option"]
    assert not r["options"] and r["mode"] == "arrive" and "no_route" not in r
    assert late["arrive_at"] > "06:00" and late["late_min"] == busdb.parse_hhmm(late["arrive_at"]) - 360


def test_both_times_means_arrive(db):
    r = db.plan_trip("제주시청", "제주국제공항", depart_at="08:00", arrive_by="09:00", date="2026-12-09")
    assert r["mode"] == "arrive" and "note_time" in r


def test_walk_only_arrive_by_gives_leave_time(db):
    r = db.plan_trip("33.49962,126.53118", "33.50062,126.53218", arrive_by="10:00", date="2026-12-09")
    assert r["walk_min"] and r["leave_at"] == _hm(600 - r["walk_min"])


def test_depart_mode_shape_unchanged(db):
    r = db.plan_trip("제주시청", "제주국제공항", depart_at="14:00")
    assert r["mode"] == "depart" and r["depart_at"] == "14:00" and r["options"]
    assert all("wait_min" in x and "slack_min" not in x for x in r["options"])


# ---------- E·I. 탈 곳 찾기 (US-006, US-009) ----------
def test_nearby_with_route_lists_only_boarding_stops(db):
    """실제 질문 '281 어디서 타야해?': 281이 끝나기만 하는 터미널(종점)은 탈 곳이 아니다."""
    r = db.nearby_stations(33.4996, 126.5148, route="281")
    assert r["route"] == "281" and r["stations"]
    for s in r["stations"]:
        assert s["toward"] and all(x["route"] == "281" and x["next"] and x["last"] for x in s["toward"]), s
    assert "제주버스터미널(종점)" not in [s["name"] for s in r["stations"]]
    assert "center" not in r, "보이는 결과에 사용자 좌표를 두지 않음 (지도용 _geo에만)"
    assert db.nearby_stations(33.4996, 126.5148, route="9999")["note"]


def test_nearby_widens_when_nothing_close(db):
    r = db.nearby_stations(33.43, 126.68)
    assert r["widened_to"] in (1000, 2000) and r["radius_m"] == r["widened_to"] and r["stations"]
    assert all(s["meters"] > 300 for s in r["stations"])
    assert "widened_to" not in db.nearby_stations(*JNUH)


def test_nearby_uses_user_location(db):
    assert "error" in db.nearby_stations("현재 위치")
    db.location = JNUH
    try:
        assert db.nearby_stations()["stations"][0]["name"].startswith("제주대학교병원")
        assert db.nearby_stations("현재 위치")["stations"]
    finally:
        db.location = None


def test_minutes_until_departure(db):
    d = db.station_departures("제주시청", after="14:00")
    assert d["departures"] and all(x["in_min"] == busdb.parse_hhmm(x["time"]) - 840 for x in d["departures"])
    other = db.station_departures("제주시청", after="14:00", date="2026-12-09")
    assert all("in_min" not in x for x in other["departures"]), "오늘이 아니면 '몇 분 뒤'를 쓰지 않음"


# ---------- 좌표 감추기 (US-008) ----------
@pytest.mark.parametrize("text, n", [
    ("근거: 출발지(33.469125, 126.547579)에서", 1),
    ("위도 33.4691, 경도 126.5476", 1),
    ("lat: 33.46911 / lng: 126.54739", 1),
    ("좌표 33.469125 하나만", 1),
    ("365번 14:05 출발, 3.5km, 요금 1,150원, 33번 정류장", 0),
])
def test_mask_coords(text, n):
    out, k = A.mask_coords(text)
    assert k == n and not re.search(r"3[23]\.\d{4}|12[67]\.\d{4}", out)
    if not n:
        assert out == text


def test_context_has_no_coordinates(db, monkeypatch):
    monkeypatch.setattr("google.genai.Client", lambda **kw: SimpleNamespace(models=None))
    ag = A.Agent(now=NOW, location=JNUH, db=db)
    try:
        ctx = ag._context()
        assert "있음" in ctx and not re.search(r"3[23]\.\d{3}|12[67]\.\d{3}", ctx)
        assert "[화면에서 정한 시각]" not in ctx
        ag.when = {"mode": "depart", "date": "2026-12-09", "time": "07:30"}
        ctx = ag._context()
        assert "[화면에서 정한 시각] 2026-12-09(수) 07:30 출발 기준" in ctx and "depart_at=07:30" in ctx and "after=07:30" in ctx
    finally:
        db.location, db.now = None, NOW


# ---------- 시각 검사 (US-011, US-013) ----------
def test_when_of():
    now = datetime(2026, 12, 8, 14, 0)
    assert WA.when_of(None, now) is None and WA.when_of({"mode": "now"}, now) is None
    assert WA.when_of({"mode": "arrive", "date": "2026-12-09", "time": "09:00"}, now) == \
        {"mode": "arrive", "date": "2026-12-09", "time": "09:00", "day": 1}
    assert WA.when_of({"mode": "depart", "date": "2026-12-08", "time": "13:55"}, now)["day"] == 0, "10분 안은 받음"
    with pytest.raises(WA.BadRequest) as e:
        WA.when_of({"mode": "depart", "date": "2026-12-08", "time": "13:40"}, now)
    assert e.value.code == "past_time"
    for bad in ({"mode": "depart", "date": "2026-12-16", "time": "09:00"},   # 8일 뒤
                {"mode": "depart", "date": "2026-12-07", "time": "23:00"},   # 어제
                {"mode": "depart", "date": "2026-12-09", "time": "24:00"},
                {"mode": "depart", "date": "2026-12-09", "time": "9:00"},
                {"mode": "soon", "date": "2026-12-09", "time": "09:00"},
                {"mode": "arrive", "date": "12/09", "time": "09:00"}, "내일 9시"):
        with pytest.raises(WA.BadRequest) as e:
            WA.when_of(bad, now)
        assert e.value.code in ("bad_request", "past_time"), bad
    assert WA.when_of({"mode": "depart", "date": "2026-12-15", "time": "23:59"}, now)["day"] == 7


@pytest.fixture()
def api(client, monkeypatch):  # noqa: F811
    for h in S.RATE_HITS.values():
        h.clear()
    real_db = S.request_db

    def fixed_db():
        c = real_db()
        c.now = NOW
        return c
    monkeypatch.setattr(S, "request_db", fixed_db)
    return client


def _events(c):
    return [r for r in rows(c) if r["kind"] == "event"]


def test_route_api_with_when(api):
    body = {"origin": {"lat": 33.49962, "lon": 126.53118, "how": "map"}, "destination": {"lat": 33.50705, "lon": 126.49297, "how": "map"},
            "when": {"mode": "arrive", "date": "2026-12-09", "time": "09:00"}}
    d = api.post("/api/route", json=body).json()
    assert d["when"] == {"mode": "arrive", "date": "2026-12-09", "time": "09:00"}
    assert d["result"]["mode"] == "arrive" and d["result"]["day"]["date"] == "2026-12-09"
    assert all(o["arrive_at"] <= "09:00" for o in d["result"]["options"])
    x = _events(api)[-1]["data"]
    assert x["when"] == {"mode": "arrive", "day": 1, "time": "09:00"} and "slack_min" in x["best"]
    d2 = api.post("/api/route", json={**body, "when": None}).json()
    assert d2["when"] == {"mode": "now"} and d2["result"]["mode"] == "depart" and d2["result"]["depart_at"] == "14:00"
    assert _events(api)[-1]["data"]["when"] == {"mode": "now"}


def test_route_api_rejects_past_and_bad_when(api):
    body = {"origin": {"lat": 33.49962, "lon": 126.53118}, "destination": {"lat": 33.50705, "lon": 126.49297}}
    r = api.post("/api/route", json={**body, "when": {"mode": "depart", "date": "2026-12-08", "time": "10:00"}})
    assert r.status_code == 400 and r.json()["code"] == "past_time" and r.json()["error"] == S.ERRORS["past_time"]
    r = api.post("/api/route", json={**body, "when": {"mode": "depart", "date": "2027-01-30", "time": "10:00"}})
    assert r.status_code == 400 and r.json()["code"] == "bad_request"
    assert not rows(api), "형식이 틀린 요청은 저장하지 않음"


def test_chat_passes_when_and_checks_it(client):  # noqa: F811
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    r = client.post("/api/chat", json={"message": "공항", "when": {"mode": "depart", "date": yesterday, "time": "09:00"}})
    assert r.status_code == 400 and r.json()["code"] == "past_time" and not SEEN
    assert not S.HITS and not S.TOTAL and not rows(client), "잘못된 시각은 질문 수에 세지 않고 저장하지 않음"
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    w = {"mode": "arrive", "date": tomorrow, "time": "09:00"}
    assert client.post("/api/chat", json={"message": "공항 가는 버스", "when": w}).status_code == 200
    assert SEEN[-1]["when"] == {**w, "day": 1}
    assert client.post("/api/chat", json={"message": "공항", "when": {"mode": "now"}}).status_code == 200
    assert SEEN[-1]["when"] is None


def _gemini_calls_plan_trip(monkeypatch, args, final_text):
    """처음에는 plan_trip(args)을 부르고, 다음에는 final_text로 답하는 가짜 Gemini. 받은 시스템 지시를 남긴다."""
    from google.genai import types as T

    calls = []
    usage = SimpleNamespace(prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0)

    def generate_content(model, contents, config):
        calls.append(config.system_instruction)
        if len(calls) == 1:
            fc = T.FunctionCall(name="plan_trip", args=args)
            return SimpleNamespace(usage_metadata=usage, function_calls=[fc], text=None,
                                   candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(function_call=fc)]))])
        return SimpleNamespace(usage_metadata=usage, function_calls=None, text=final_text,
                               candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(text=final_text)]))])

    monkeypatch.setattr(A.Agent, "ask", REAL_ASK)
    monkeypatch.setattr("google.genai.Client", lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    return calls


def test_agent_uses_screen_time_and_masks_coordinates(client, monkeypatch):  # noqa: F811
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    calls = _gemini_calls_plan_trip(monkeypatch, {"origin": "제주시청", "destination": "제주국제공항", "date": tomorrow, "arrive_by": "09:00"},
                                    "늦어도 08:30에 출발하세요.\n근거: 출발지(33.499620, 126.531180) 기준 plan_trip")
    d = client.post("/api/chat", json={"message": "공항 가는 버스", "when": {"mode": "arrive", "date": tomorrow, "time": "09:00"}}).json()
    assert f"[화면에서 정한 시각] {tomorrow}" in calls[0] and "arrive_by=09:00" in calls[0]
    r = d["map"][0]["result"]
    assert r["mode"] == "arrive" and r["options"] and all(o["arrive_at"] <= "09:00" for o in r["options"])
    assert "33.4996" not in d["answer"] and "(좌표)" in d["answer"]
    (row,) = [x for x in rows(client) if x["kind"] == "qa"]
    assert row["usage"]["when"] == {"mode": "arrive", "time": "09:00", "day": 1}
    assert row["usage"]["coords_masked"] == 1 and "33.4996" not in json.dumps(row, ensure_ascii=False)


# ---------- 로컬 서버 (scripts/web.py): 같은 검사·같은 응답 (FR-44) ----------
@pytest.fixture(scope="module")
def local_server():
    from http.server import ThreadingHTTPServer

    if not (ROOT / "scripts" / "web.py").exists():
        pytest.skip("로컬 서버 scripts/web.py 없음 (저장소에는 올리지 않는 파일)")
    import web
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _post(base, path, body):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_local_server_when(local_server):
    body = {"origin": {"lat": 33.49962, "lon": 126.53118}, "destination": {"lat": 33.50705, "lon": 126.49297},
            "now": "2026-12-08 14:00", "when": {"mode": "arrive", "date": "2026-12-09", "time": "09:00"}}
    st, d = _post(local_server, "/api/route", body)
    assert st == 200 and d["when"] == body["when"] and d["result"]["mode"] == "arrive"
    st, d = _post(local_server, "/api/route", {**body, "when": {"mode": "depart", "date": "2026-12-08", "time": "10:00"}})
    assert st == 400 and d["code"] == "past_time" and d["error"] == S.ERRORS["past_time"]
    st, d = _post(local_server, "/api/chat", {"message": "공항", "now": "2026-12-08 14:00",
                                              "when": {"mode": "depart", "date": "2026-12-08", "time": "10:00"}})
    assert st == 400 and d["code"] == "past_time", "Gemini를 부르기 전에 막음"


# ---------- 화면·사전 (US-012, US-014 ~ US-016) ----------
def test_version():
    assert A.VERSION.startswith("v2.")  # 정확한 값은 마지막 버전의 시험(test_v231)이 본다


def test_dictionary_has_v222_keys_in_all_languages():
    for lang in ("ko", "en", "zh", "ja"):
        assert NEW_KEYS <= set(I18N[lang]), lang
        for k in NEW_KEYS:
            assert set(re.findall(r"\{(\w+)\}", I18N[lang][k])) == set(re.findall(r"\{(\w+)\}", I18N["ko"][k])), (lang, k)
    assert I18N["ko"]["err_past_time"] == S.ERRORS["past_time"]
    assert I18N["ko"]["route_sum_arrive"].format(by="09:00", leave="08:33", n=3) == "09:00까지 도착하려면 늦어도 08:33에 출발 (3개)"


def test_page_rules():
    # 시각 칩과 칸: 세 방식, 날짜 고르기, 5분 단위 시각, 저장하지 않음
    for s in ('id="whenChip"', 'id="whenBox"', 'role="radiogroup"', 'data-mode="now"', 'data-mode="depart"', 'data-mode="arrive"',
              'id="whenDate"', 'type="time" step="300"', 'aria-controls="whenBox"'):
        assert s in PAGE, s
    assert "const WHEN_DAYS = 7, WHEN_PAST_MIN = 10" in PAGE and 'timeZone: "Asia/Seoul"' in PAGE
    assert not re.search(r"localStorage\.setItem\(\"\w*[Ww]hen", PAGE), "정한 시각은 저장하지 않음"
    # 길찾기와 질문 모두 when을 보내고, 시각도 길찾기 판단 키에 들어간다
    fr = PAGE[PAGE.index("async function findRoute"):PAGE.index("function routeLines")]
    ak = PAGE[PAGE.index("async function ask(text)"):PAGE.index('$("form").onsubmit')]
    assert "whenForSend()" in fr and "body.when = ws.w" in fr and "whenForSend()" in ak and "body.when = ws.w" in ak
    assert 'when.mode === "now" ? "now" : [when.mode, when.date, when.time]' in PAGE
    # 언어를 바꾸면: 기록으로 다시 그리고, 지도는 위치를 그대로, API를 다시 부르지 않음
    sl = PAGE[PAGE.index("function setLang(lang"):PAGE.index("LANGS.forEach((l) =>")]
    # v2.4.1: 고른 단계(lastItems.step)도 함께 넘김 — keepView=true는 그대로
    assert "MSGS.forEach((rec, el) => RENDER[rec.kind](el, rec, LANG))" in sl and "draw(lastItems.items, lastItems.idx, LANG, true, false, lastItems.step)" in sl
    assert "fetch(" not in sl
    assert "if (!keepView) fit(pts);" in PAGE and "MSGS.clear()" in PAGE
    # Gemini 답 글은 다시 그리지 않는다 (.ans는 처음 한 번만)
    ra = PAGE[PAGE.index("function renderAnswerExtras"):PAGE.index("let turns = [];")]
    assert 'querySelector(".ans")' not in ra and 'el.querySelector(".ax")' in ra
