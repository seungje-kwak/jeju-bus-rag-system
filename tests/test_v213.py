"""v2.1.3 시험: 지도에서 정류장 확인 (tasks/prd-map-stops-v2.1.3.md US-009).

정류장 목록·카드 API와 BusDB.stop_list·stop_card, 화면 글 사전, index.html의 정적인 약속을 본다.
버튼·말풍선·하단 카드 동작은 브라우저에서 확인한다 (scripts/web.py --demo --public, 미리보기 bus-web-demo).
Gemini·카카오·Supabase를 부르지 않는다.
"""

import gzip
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
import busdb  # noqa: E402
import server as S  # noqa: E402
from test_server import client, rows  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
NEW_KEYS = {"stop_label", "stop_toward", "stop_terminal", "stop_basis", "stop_day_wd", "stop_day_we", "stop_loading",
            "stop_error", "stop_retry", "stop_more", "stop_done", "stop_ends_here", "stop_not_today", "stop_no_tt",
            "stop_none", "stop_from", "stop_ask", "stop_ask_q", "stop_ask_q2", "stop_close", "stop_zoom_hint",
            "about_time", "how_stop", "err_no_stop"}
BUSY = "405000331"  # 제주도청 신제주로터리: 노선 49개, 가장 붐비는 정류장 (2026-12-07 DB)
GROUPS = ("done", "ends_here", "not_today", "no_timetable")


@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=datetime(2026, 12, 7, 14, 5))  # 월요일(평일)


def card_routes(c):
    return [r["route"] for r in c["routes"]] + [x for g in GROUPS for x in c[g]]


def test_version():
    assert A.VERSION.startswith("v2.")  # 정확한 값은 마지막 버전의 시험(test_v22)이 본다


# ---------- BusDB ----------
def test_stop_list_has_every_stop_on_a_route(db):
    d = db.stop_list()
    assert d["v"] and len(d["stops"]) == sum(1 for sid in db.stations if db.station_routes.get(sid))
    assert len(d["stops"]) > 4000
    sid, name, lat, lon = d["stops"][0]
    assert re.fullmatch(r"\d{9}", sid) and name and 33.1 < lat < 33.6 and 126.1 < lon < 127.0
    assert len({s[0] for s in d["stops"]}) == len(d["stops"])


@pytest.mark.parametrize("sid", [BUSY, "405000368", "405000367", "405000153"])
def test_card_groups_cover_every_route_once(db, sid):
    c = db.stop_card(sid)
    got = card_routes(c)
    assert len(got) == len(set(got)), "무리끼리 겹침"
    assert set(db.station_routes[sid]) <= set(got)
    assert c["station_id"] == sid and c["name"] == db.stations[sid]["name"] and c["realtime"] is False
    assert c["after"] == "14:05" and c["day"]["day_class"] == "평일"


def test_card_next_departures(db):
    c = db.stop_card(BUSY)
    assert c["routes"], "평일 14:05 뒤 출발이 있어야 함"
    firsts = [r["next"][0]["time"] for r in c["routes"]]
    assert firsts == sorted(firsts), "첫 출발 시각 순"
    for r in c["routes"]:
        assert 1 <= len(r["next"]) <= 2 and r["dest"]
        assert all(n["time"] >= "14:05" for n in r["next"])
        assert [n["time"] for n in r["next"]] == sorted(n["time"] for n in r["next"])


def test_card_is_one_side_of_the_road(db):
    """같은 이름 '한라병원'이 길 양쪽에 있다: 카드는 누른 번호 하나만 보므로 방면과 첫 노선이 다르다."""
    a, b = db.stop_card("405000367"), db.stop_card("405000368")
    assert a["name"] == b["name"] == "한라병원"
    assert a["toward"] and b["toward"] and a["toward"] != b["toward"]


def test_toward_is_the_most_common_next_stop(db):
    sid = "405000367"
    nexts = {}
    for rid, sid2 in db.con.execute("SELECT route_id, station_id FROM route_stops ORDER BY route_id, ord"):
        nexts.setdefault(rid, []).append(sid2)
    count = {}
    for seq in nexts.values():
        for i in range(len(seq) - 1):
            if seq[i] == sid and seq[i + 1] != sid and seq[i + 1] in db.stations:
                nm = db.stations[seq[i + 1]]["name"]
                count[nm] = count.get(nm, 0) + 1
    best = min(count.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    assert db.stop_card(sid)["toward"] == best


def test_late_night_moves_routes_to_done(db):
    late = db.stop_card(BUSY, after="23:59")
    early = db.stop_card(BUSY, after="05:00")
    assert len(late["routes"]) < len(early["routes"]) and len(late["done"]) > len(early["done"])


def test_terminal_arrivals_are_not_departures(db):
    """종점 도착만 하는 회차는 출발로 치지 않는다 (station_departures와 같은 규칙)."""
    c = db.stop_card(BUSY, after="05:00")
    assert c["ends_here"], "202-1·202-2는 이 정류장이 종점 (2026-12-07 DB)"
    assert not set(c["ends_here"]) & {r["route"] for r in c["routes"]}


def test_weekend_and_timetable_groups(db):
    """어느 정류장이든: 시간표에 이 정류장 시각이 없으면 no_timetable, 오늘 운행 회차가 없으면 not_today."""
    seen = 0
    for sid in list(db.stations)[:400]:
        c = db.stop_card(sid)
        if not c:
            continue
        has_tt = {db.route_meta[rid]["num"] for (rid,) in db.con.execute(
            "SELECT DISTINCT route_id FROM stop_times WHERE station_id=?", (sid,))}
        assert set(c["no_timetable"]) == (set(db.station_routes[sid]) | has_tt) - has_tt
        assert set(c["not_today"]) <= has_tt
        seen += 1
    assert seen > 100


def test_unknown_or_unused_stop(db):
    assert db.stop_card("999999999") is None
    unused = next(sid for (sid,) in db.con.execute("SELECT station_id FROM stations WHERE use_yn<>'Y'"))
    assert db.stop_card(unused) is None


def test_card_is_fast_at_the_busiest_stop(db):
    import time
    db.stop_card(BUSY)  # 데우기
    worst = 0.0
    for _ in range(3):
        t0 = time.perf_counter()
        db.stop_card(BUSY)
        worst = max(worst, time.perf_counter() - t0)
    assert worst < 1.0


# ---------- 공개 서버 ----------
def test_stops_api(client):  # noqa: F811
    r = client.get("/api/stops?v=x", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert r.headers["x-frame-options"] == "DENY"
    d = r.json()
    assert len(d["stops"]) > 4000 and d["v"] == S.STATE["db"].stop_list()["v"]
    raw = client.get("/api/stops", headers={"Accept-Encoding": "identity"}).content
    assert len(gzip.compress(raw)) < 100_000


def test_other_responses_stay_no_store(client):  # noqa: F811
    assert client.get("/").headers["cache-control"] == "no-store"
    assert client.get("/api/stops/405000331").headers["cache-control"] == "no-store"


def test_page_gets_stops_version(client):  # noqa: F811
    html = client.get("/").text
    assert "{{STOPS_V" not in html
    v = S.STATE["db"].stop_list()["v"]
    assert f'const STOPS_V = "{v}";' in html


def test_stop_card_api(client, monkeypatch):  # noqa: F811
    called = []
    monkeypatch.setattr(A.Agent, "ask", lambda *a, **k: called.append(1))
    r = client.get(f"/api/stops/{BUSY}")
    assert r.status_code == 200
    d = r.json()
    assert d["name"] == "제주도청 신제주로터리" and d["toward"] and set(GROUPS) <= set(d)
    assert re.fullmatch(r"\d{2}:\d{2}", d["after"])
    assert not called, "Gemini를 부르지 않음"
    # v2.2부터 사용 기록(events) 한 줄: 정류장 번호와 노선 수만 (질문 기록 qa는 없음)
    (ev,) = rows(client)
    assert ev["kind"] == "event" and ev["event"] == "stop" and ev["data"] == {"station_id": BUSY, "n_routes": len(d["routes"])}
    assert not S.HITS and not S.TOTAL, "질문 수에 세지 않음"


@pytest.mark.parametrize("sid,status,code", [("40500033", 400, "bad_request"), ("abc", 400, "bad_request"),
                                             ("999999999", 404, "no_stop")])
def test_stop_card_errors(client, sid, status, code):  # noqa: F811
    r = client.get(f"/api/stops/{sid}")
    assert r.status_code == status and r.json()["code"] == code


def test_public_server_ignores_now(client):  # noqa: F811
    d = client.get(f"/api/stops/{BUSY}?now=2026-01-01%2005:00").json()
    assert d["day"]["date"] == datetime.now().date().isoformat()


def test_stop_card_rate_limit(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(S, "STOP_PER_MIN", 3)
    S.STOP_HITS.clear()
    codes = [client.get(f"/api/stops/{BUSY}").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert client.get(f"/api/stops/{BUSY}").json()["code"] == "too_fast"
    S.STOP_HITS.clear()


# ---------- 화면 ----------
def test_new_keys_in_every_language():
    for lang in ("ko", "en", "zh", "ja"):
        assert NEW_KEYS <= set(I18N[lang]), lang
        d = I18N[lang]
        assert "{name}" in d["stop_label"] and "{toward}" in d["stop_ask_q"] and "{toward}" not in d["stop_ask_q2"]
        assert "{n}" in d["stop_more"] and "{t}" in d["about_time"] and "{name}" in d["how_stop"]
    assert I18N["ko"]["stop_ask_q"].format(name="한라병원", toward="월랑마을") == "한라병원 정류장(월랑마을 방면)에서 지금 탈 수 있는 버스 알려줘"
    assert I18N["ko"]["err_no_stop"] == S.ERRORS["no_stop"]


def test_page_rules():
    assert "const STOP_LEVEL = 4" in PAGE
    assert 'id="stopSheet"' in PAGE and 'id="stopHint"' in PAGE
    assert 'addListener(map, "idle", refreshStops)' in PAGE
    # 정류장 버튼과 카드는 경로 표시(overlays)와 따로: clearMap()이 지우지 않는다
    assert "overlays.push" not in PAGE[PAGE.index("/* ---------- 지도 정류장 버튼과 카드"):PAGE.index("/* ---------- 대화 ---------- */")]
    # '이 정류장 묻기'는 입력칸에 채우기만 한다 (보내기 = Gemini는 사용자가)
    ask = PAGE[PAGE.index("function askStop"):PAGE.index("function keepStopVisible")]
    assert '$("q").value =' in ask and "ask(" not in ask.replace("function askStop(", "") and "requestSubmit" not in ask
    # v2.2: [여기서 출발]·[여기로 도착]은 출발·도착 칸을 채운다 (예전 위치 칩 대신)
    # v2.5.1: 정한 곳을 최근 목록에도 (const e = stopEp(c.st); saveRecent(e); setEp(…, e))
    assert 'const e = stopEp(c.st); saveRecent(e); setEp("from", e)' in PAGE and 'const e = stopEp(c.st); saveRecent(e); setEp("to", e)' in PAGE
