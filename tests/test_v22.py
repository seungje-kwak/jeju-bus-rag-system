"""v2.2 시험: 출발·도착 칸과 바로 길찾기, 지도 꾹 눌러 주소, 실제 길 기준 걷기 (tasks/prd-origin-dest-walk-v2.2.md US-013·US-014).

걷기 도로망(data/walk.db)·경로 계산·새 API(/api/address·places·route)·사용 기록(events)·화면 글 사전·index.html의 정적인 약속을 본다.
꾹 누르기·검색 후보·경로 그리기 동작은 브라우저에서 확인한다 (scripts/web.py --demo --public, 미리보기 bus-web-demo).
Gemini·카카오·Supabase를 부르지 않는다 (카카오는 가짜 함수로 바꿈).
"""

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from test_server import client, rows  # noqa: E402,F401 — pytest 준비물 (환경 변수를 먼저 정함)

import agent as A  # noqa: E402
import busdb  # noqa: E402
import kakao  # noqa: E402
import planner as P  # noqa: E402
import server as S  # noqa: E402
import walknet as W  # noqa: E402
import webapi as WA  # noqa: E402

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 7, 14, 0)  # 월요일(평일) 낮
CITY_HALL = (33.49962, 126.53118)   # 제주시청 앞
AIRPORT = (33.50705, 126.49297)     # 제주국제공항
NEW_KEYS = {"ep_from", "ep_to", "ep_from_ph", "ep_to_ph", "ep_swap", "ep_clear", "ep_gps", "ep_summary", "ep_need_from",
            "ep_need_to", "ep_tip", "route_go", "route_busy", "route_head", "route_sum", "route_walk", "route_none",
            "route_ask", "route_ask_q", "route_fail", "meta_route", "addr_loading", "addr_picked", "addr_none", "addr_fail",
            "addr_jibun", "addr_label", "addr_from", "addr_to", "stop_to", "places_stop",  # pick2·pick_hint2는 v2.3.2에서 없앰
            "places_none", "places_kakao_fail", "walk_about", "walk_min_t", "about_n", "osm_credit", "err_out_of_area",
            "err_no_address", "tap_too_fast"}
FAKE_ADDR = {"road": "제주시 광양9길 10", "jibun": "제주시 이도이동 1176-1", "building": "제주시청", "region": "제주시 이도이동"}


@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=NOW)


@pytest.fixture(scope="module")
def net():
    n = W.WalkNet.load()
    assert n is not None, "data/walk.db가 있어야 함 (scripts/build_walk.py)"
    return n


@pytest.fixture()
def api(client, monkeypatch):  # noqa: F811
    """새 API 준비: 횟수 기록·주소 캐시를 비우고, 카카오는 가짜, 기준 시각은 NOW."""
    for h in S.RATE_HITS.values():
        h.clear()
    WA._ADDR.clear()
    calls = {"reverse": 0, "search": 0, "ask": 0}

    def reverse(lat, lon):
        calls["reverse"] += 1
        return dict(FAKE_ADDR)

    def search(q, size=5, near=None, by_distance=True):
        assert by_distance is False, "이름 검색 칸은 이름이 잘 맞는 순"
        calls["search"] += 1
        return [{"name": "제주국제공항", "address": "제주시 공항로 2", "category": "교통시설", "lat": AIRPORT[0], "lon": AIRPORT[1]}]

    real_db = S.request_db

    def fixed_db():
        c = real_db()
        c.now = NOW
        return c

    monkeypatch.setattr(kakao, "reverse", reverse)
    monkeypatch.setattr(kakao, "search", search)
    monkeypatch.setattr(S, "request_db", fixed_db)
    monkeypatch.setattr(A.Agent, "ask", lambda *a, **k: calls.__setitem__("ask", calls["ask"] + 1))
    client.calls = calls
    yield client
    WA._ADDR.clear()


def events(c):
    return [r for r in rows(c) if r["kind"] == "event"]


def no_coords(r):
    """기록 한 줄에 좌표가 숫자로든 글로든 들어 있지 않음."""
    s = json.dumps(r, ensure_ascii=False)
    return not re.search(r"\b3[23]\.\d{3}", s) and not re.search(r"\b12[67]\.\d{3}", s)


# ---------- 걷기 도로망 ----------
def test_version():
    assert A.VERSION.startswith("v2.")  # 정확한 값은 마지막 버전의 시험(test_v231)이 본다


def test_walk_db(net):
    m = net.meta
    assert "ODbL" in m["license"] and "OpenStreetMap" in m["license"] and m["osm_base"].startswith("2026-")
    assert net.available() and len(net.stop_snap) >= 4000 and sum(map(len, net.transfers.values())) > 10000
    assert float(m["stops_within_50m"]) >= 0.95
    assert W.WalkNet.load(ROOT / "data" / "없는파일.db") is None  # 파일이 없으면 None (서버는 직선으로)


def test_snap_and_road_distance(net):
    s = net.snap(*CITY_HALL)
    assert s and s.snap_m < 60
    assert net.snap(33.0, 126.0) is None  # 바다 위는 길에 붙지 않음 (SNAP_MAX 300m)
    t = net.search(s, 2000)
    a = net.snap(CITY_HALL[0] + 0.004, CITY_HALL[1] + 0.003)  # 북동쪽 약 500m
    d, _ = net.dist_to(t, a)
    straight = P.haversine(CITY_HALL[0], CITY_HALL[1], CITY_HALL[0] + 0.004, CITY_HALL[1] + 0.003)
    assert straight * 0.95 <= d <= straight * 2.0  # 길은 직선보다 길고, 터무니없이 돌지 않음
    path = net.path(t, a)
    assert len(path) >= 2 and all(len(p) == 2 for p in path) and len(path) <= W.MAX_PATH_POINTS
    assert W.walk_minutes(750) == 10 and W.walk_minutes(1) == 1  # 분당 75m, 1.3을 곱하지 않음
    assert P.walk_min_road(750) == 10 and P.walk_min(750) == 13


def test_nearby_stations_by_road(db):
    r = db.nearby_stations(*CITY_HALL, radius_m=500)
    items = r["stations"] if isinstance(r, dict) and "stations" in r else r.get("items", r)
    assert items and all(x["walk_basis"] in ("road", "straight") for x in items)
    road = [x for x in items if x["walk_basis"] == "road"]
    assert road, "시청 앞 정류장은 길로 잰다"


def test_planner_transfers_use_road(db):
    day = db._day(db.day_info("2026-12-07"))
    basis = {b for xs in day["net"].foot.values() for _s2, _w, _m, b in xs}
    assert basis == {"road", "straight"} or basis == {"road"}
    some = next(xs for xs in day["net"].foot.values() if any(b == "road" for *_x, b in xs))
    for _s2, w, m, b in some:
        if b == "road":
            assert w == P.walk_min_road(m) and m <= W.TRANSFER_M


def test_plan_trip_walks_along_roads(db):
    res = db.plan_trip({"lat": AIRPORT[0], "lon": AIRPORT[1], "label": "공항"},
                       {"lat": CITY_HALL[0], "lon": CITY_HALL[1], "label": "시청"}, depart_at="14:00", date="2026-12-07")
    assert res["options"] and res["walk_basis"] in ("road", "mixed")
    opt = res["options"][0]
    walks = [g for g in opt["_geo"] if g["kind"] == "walk"]
    assert walks and all(len(g["path"]) >= 2 and all(g["path"]) for g in walks)
    assert any(len(g["path"]) > 2 for g in walks), "길 따라 그린 선은 점이 여럿"
    wl = [g for g in opt["_legs"] if g["kind"].startswith("walk")]
    assert wl and all("est" in g for g in wl)
    if not any(g["est"] for g in wl):  # 모두 길로 잰 걷기면 '약'을 붙이지 않음
        assert not any("약 " in s for s in opt["steps"] if "걷기" in s)


def test_short_trip_is_walk_only(db):
    res = db.plan_trip({"lat": CITY_HALL[0], "lon": CITY_HALL[1], "label": "시청"},
                       {"lat": CITY_HALL[0] + 0.002, "lon": CITY_HALL[1] + 0.001, "label": "근처"}, depart_at="14:00", date="2026-12-07")
    assert not res["options"] and res["walk_basis"] == "road" and res["walk_m"] <= busdb.WALK_SHORT
    assert res["walk_min"] == P.walk_min_road(res["walk_m"]) and len(res["_geo"]["walk_path"]) >= 2


def test_without_walk_db_falls_back_to_straight(monkeypatch):
    monkeypatch.setattr(busdb, "_WALK_NET", {"net": None})
    d = busdb.BusDB(now=NOW)
    assert d.walk is None
    res = d.plan_trip({"lat": AIRPORT[0], "lon": AIRPORT[1], "label": "공항"},
                      {"lat": CITY_HALL[0], "lon": CITY_HALL[1], "label": "시청"}, depart_at="14:00", date="2026-12-07")
    assert res["options"] and res["walk_basis"] == "straight"
    walk_steps = [s for s in res["options"][0]["steps"] if "걷기" in s]
    assert walk_steps and all("약 " in s for s in walk_steps)  # 직선 어림은 '약'


# ---------- 주소 API ----------
def test_address_api(api):
    r = api.post("/api/address", json={"lat": CITY_HALL[0], "lon": CITY_HALL[1]}, headers={"X-Bus-Session": "abc"})
    assert r.status_code == 200
    d = r.json()
    assert d["building"] == "제주시청" and d["road"] and d["jibun"] and d["region"] == "제주시 이도이동"
    api.post("/api/address", json={"lat": CITY_HALL[0] + 0.00001, "lon": CITY_HALL[1]})
    assert api.calls["reverse"] == 1, "같은 곳(약 11m 안)은 캐시"
    (e1, e2) = events(api)
    assert e1["event"] == "address" and e1["data"] == {"region": "제주시 이도이동", "found": True, "error": None}
    assert e1["person"] == hashlib.sha256((S.SURVEY_SALT + "abc").encode()).hexdigest()[:10] and e2["person"] == "-"
    assert e1["version"] == A.VERSION
    assert all(no_coords(x) and "광양9길" not in json.dumps(x, ensure_ascii=False) for x in events(api))
    assert api.calls["ask"] == 0 and not S.HITS and not S.TOTAL, "Gemini·질문 수와 무관"


def test_address_errors(api, monkeypatch):
    assert api.post("/api/address", json={"lat": 37.56, "lon": 126.97}).json()["code"] == "out_of_area"
    assert api.post("/api/address", json={"lat": "x", "lon": 1}).status_code == 400
    nan = api.post("/api/address", content='{"lat": NaN, "lon": 126.5}', headers={"Content-Type": "application/json"})
    assert nan.status_code == 400
    monkeypatch.setattr(kakao, "available", lambda: False)
    r = api.post("/api/address", json={"lat": CITY_HALL[0], "lon": CITY_HALL[1]})
    assert r.status_code == 503 and r.json()["code"] == "no_address"
    assert events(api)[-1]["data"] == {"region": None, "found": False, "error": "no_address"}
    assert not rows(api)[0].get("lat")


def test_address_rate_limit(api, monkeypatch):
    monkeypatch.setitem(S.RATE_PER_MIN, "address", 2)
    codes = [api.post("/api/address", json={"lat": CITY_HALL[0] + i * 0.01, "lon": CITY_HALL[1]}).status_code for i in range(3)]
    assert codes == [200, 200, 429]
    assert api.post("/api/places", json={"q": "공항"}).status_code == 200, "종류마다 따로 센다"


# ---------- 이름 검색 API ----------
def test_places_api(api):
    r = api.post("/api/places", json={"q": "제주대학교", "lat": CITY_HALL[0], "lon": CITY_HALL[1]})
    assert r.status_code == 200
    d = r.json()
    assert d["kakao_ok"] and d["places"][0]["name"] == "제주국제공항"
    assert d["stops"] and all(re.fullmatch(r"\d{9}", s) for x in d["stops"] for s in x["station_ids"])
    assert any("제주대학교" in x["name"] for x in d["stops"]) and all("score" in x and x["routes"] for x in d["stops"])
    assert not rows(api), "입력 중 글자마다 불리므로 저장하지 않음 (검색어도)"


def test_places_kakao_down(api, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(kakao, "search", boom)
    d = api.post("/api/places", json={"q": "제주시청"}).json()
    assert d["kakao_ok"] is False and d["places"] == [] and d["stops"]
    assert api.post("/api/places", json={"q": ""}).status_code == 400
    assert api.post("/api/places", json={"q": "가" * 51}).status_code == 400


# ---------- 바로 길찾기 API ----------
def airport_stop(db):
    g = db._station_groups("제주국제공항", 0.6, 3)[0]
    return {"lat": g["lat"], "lon": g["lon"], "label": g["name"], "how": "stop", "stations": g["station_ids"][:20]}


def test_route_api(api, db):
    body = {"origin": {"lat": CITY_HALL[0], "lon": CITY_HALL[1], "label": "제주시 광양9길 10", "how": "map"},
            "destination": airport_stop(db), "lang": "en"}
    r = api.post("/api/route", json=body, headers={"X-Bus-Session": "abc"})
    assert r.status_code == 200
    d = r.json()
    assert d["now"] == "2026-12-07 14:00" and d["result"]["options"] and d["result"]["_geo"]
    assert d["result"]["walk_basis"] in ("road", "mixed")
    assert api.calls["ask"] == 0 and not S.HITS and not S.TOTAL, "Gemini 없음, 질문 수·하루 한도에 안 셈"
    (ev,) = events(api)
    x = ev["data"]
    assert ev["event"] == "route" and x["lang"] == "en" and x["error"] is None
    assert x["from"] == {"how": "map", "name": None, "stations": 0}, "지도로 고른 곳은 이름(주소)도 남기지 않음"
    assert x["to"]["how"] == "stop" and x["to"]["name"] == body["destination"]["label"]
    assert x["n_options"] >= 1 and x["best"]["routes"] and x["best"]["total_min"] > 0 and x["walk_only"] is False
    assert no_coords(ev) and "광양9길" not in json.dumps(ev, ensure_ascii=False)


def test_route_walk_only(api):
    body = {"origin": {"lat": CITY_HALL[0], "lon": CITY_HALL[1], "how": "gps"},
            "destination": {"lat": CITY_HALL[0] + 0.002, "lon": CITY_HALL[1] + 0.001, "how": "search", "label": "근처 카페"}}
    d = api.post("/api/route", json=body).json()["result"]
    assert not d["options"] and d["walk_min"] and d["walk_basis"] == "road"
    x = events(api)[-1]["data"]
    assert x["walk_only"] is True and x["from"]["name"] is None and x["to"]["name"] == "근처 카페"


def test_route_errors(api, monkeypatch):
    ok = {"lat": CITY_HALL[0], "lon": CITY_HALL[1]}
    bad = [{"origin": ok, "destination": {**ok, "stations": ["abc"]}},
           {"origin": ok, "destination": {**ok, "stations": ["405000331"] * 21}},
           {"origin": ok},
           {"origin": ok, "destination": {"lat": 37.56, "lon": 126.97}}]
    res = [api.post("/api/route", json=b) for b in bad]
    assert [x.status_code for x in res] == [400, 400, 400, 400]
    assert res[3].json()["code"] == "out_of_area"
    assert not rows(api), "형식이 틀린 요청은 저장하지 않음"
    monkeypatch.setitem(S.RATE_PER_MIN, "route", 1)
    body = {"origin": ok, "destination": {"lat": AIRPORT[0], "lon": AIRPORT[1]}}
    assert [api.post("/api/route", json=body).status_code for _ in range(2)] == [200, 429]


def test_route_failure_is_recorded(api, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("비밀")
    monkeypatch.setattr(busdb.BusDB, "plan_trip", boom)
    r = api.post("/api/route", json={"origin": {"lat": CITY_HALL[0], "lon": CITY_HALL[1]}, "destination": {"lat": AIRPORT[0], "lon": AIRPORT[1]}})
    assert r.status_code == 500 and r.json()["code"] == "failed" and "비밀" not in r.text
    assert events(api)[-1]["data"]["error"] == "failed"


def test_endpoint_cleaning():
    e = WA.endpoint({"lat": "33.5", "lon": 126.5, "label": "가\n나" + "다" * 100, "how": "evil", "stations": []})
    assert e["how"] == "map" and len(e["label"]) == WA.LABEL_MAX and "\n" not in e["label"]
    with pytest.raises(WA.BadRequest):
        WA.point(True, 126.5)


# ---------- 화면 ----------
def test_dictionary_has_new_keys_in_all_languages():
    for lang in ("ko", "en", "zh", "ja"):
        assert NEW_KEYS <= set(I18N[lang]), lang
        for k in NEW_KEYS:
            assert set(re.findall(r"\{(\w+)\}", I18N[lang][k])) == set(re.findall(r"\{(\w+)\}", I18N["ko"][k])), (lang, k)
    assert {k[4:] for k in I18N["ko"] if k.startswith("err_") and k != "err_prefix"} == set(S.ERRORS)
    assert "OpenStreetMap" in I18N["en"]["osm_credit"]


def test_page_rules():
    # 좌표·검색어는 POST 본문으로 (URL·서버 접속 기록에 남지 않게)
    for path in ("/api/address", "/api/places", "/api/route"):
        assert re.search(r'fetch\("' + re.escape(path) + r'", \{ method: "POST"', PAGE), path
    assert "X-Bus-Session" in PAGE
    # 길찾기는 Gemini(/api/chat)를 부르지 않고, 'AI에게 더 묻기'는 입력칸을 채우기만 한다
    fr = PAGE[PAGE.index("async function findRoute"):PAGE.index("function renderRoute")]
    assert "/api/chat" not in fr and "ask(" not in fr
    rr = PAGE[PAGE.index("function renderRoute"):PAGE.index("ask.onclick") + 400]
    assert '$("q").value = t("route_ask_q"' in rr and "requestSubmit" not in rr
    # 꾹 누르기·오른쪽 클릭·고르기 모드 → 주소 카드
    assert "const LP_MS = 500" in PAGE and 'addListener(map, "rightclick"' in PAGE and "bindLongPress();" in PAGE
    assert 'href="https://www.openstreetmap.org/copyright"' in PAGE
    # 예전 위치 칩은 없어짐 (출발 칸이 대신)
    for old in ("locChip", "locText", "userLoc", "setLoc("):
        assert old not in PAGE, old
    assert "body.lat = ep.from.lat" in PAGE
