"""v2.6.1 시험: 실시간 버스 — 자료 받기(realtime.py) · 회차 맞추기와 환승 판정(busdb) · /api/live · 대화 도구 · 화면 계산
(tasks/prd-realtime-bus-v2.6.1.md 7-7).

제주 버스 API·Gemini·카카오를 부르지 않는다 (RT._request를 바꿔 끼움). 길을 가는 화면은 녹화 재생 미리보기에서 확인한다 (PRD 10장).
"""

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent as A  # noqa: E402
import busdb as B  # noqa: E402
import realtime as RT  # noqa: E402
import server as S  # noqa: E402
import webapi as WA  # noqa: E402
from test_server import client, rows  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = ["lv_wait", "lv_bus", "lv_bus_soon", "lv_late", "lv_early", "lv_ontime", "lv_none", "lv_gone", "lv_gone_none", "lv_earlier",
            "lv_tight", "lv_miss", "lv_miss_none", "lv_reordered", "go_pill", "nx_from_to", "nx_soon", "nx_h_m",
            "lv_coming", "lv_where", "lv_basis", "lv_basis_min", "lv_lost", "lv_low", "lv_missed", "lv_stop",
            "lv_stop_soon", "stop_basis_live", "tool_live_arrivals", "tool_live_buses"]
NOW = datetime(2026, 12, 14, 14, 41)                       # 월요일
HALL, UNIV = "405002035", "405000207"                      # 제주시청(아라방면), 제주대학교
PLATE = "제주00가9001"


def m(s):
    return int(s[:2]) * 60 + int(s[3:5])


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def _line(start):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index("\n", i) + 1]


def _node(js):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    return json.loads(subprocess.run([node], input=js, capture_output=True, text=True, check=True, timeout=30, encoding="utf-8").stdout)


# ---------- 준비물 ----------
@pytest.fixture()
def api(monkeypatch):
    """가짜 제주 버스 API. api.data[(서비스, 번호)] = 줄들 또는 예외, api.calls = 부른 것."""
    class Api:
        data, calls, delay = {}, [], 0.0
        now = NOW
    a = Api()
    a.data, a.calls = {}, []

    def req(svc, param, key):
        a.calls.append((svc, key))
        time.sleep(a.delay)
        x = a.data.get((svc, key), [])
        if isinstance(x, Exception):
            raise x
        return x
    monkeypatch.setenv("BUS_REALTIME", "1")
    monkeypatch.delenv("BUS_RT_REPLAY", raising=False)
    monkeypatch.setattr(RT, "_request", req)
    monkeypatch.setattr(RT, "clock", lambda: a.now)
    _reset()
    yield a
    _reset()


def _reset():
    RT._cache.clear()
    RT._flight.clear()
    RT._state.update(fails=0, rest_until=0.0, last_ok=None, tokens=float(RT.BURST), at=time.monotonic())


def arr(route_id, mins, left, ord_, vh="7009001", calc=NOW):
    return {"routeId": route_id, "predictTravTm": str(mins), "leftStation": str(left), "stationOrd": str(ord_), "arrvVhId": vh,
            "calcDate": calc.strftime("%Y-%m-%dT%H:%M:%S+09:00"), "updnDir": "0"}


def loc(route_id, ord_, plate=PLATE, low="N"):
    return {"routeId": route_id, "stationOrd": str(ord_), "plateNo": plate, "lowPlateTp": low}


@pytest.fixture(scope="module")
def db():
    return B.BusDB(now=NOW)


@pytest.fixture(scope="module")
def trip(db):
    """제주시청 → 제주대학교, 14:41 출발로 찾은 첫 카드의 버스 단계와 그 회차의 변형·순번."""
    r = db.plan_trip("제주시청", "제주대학교", depart_at="14:41")
    g = next(x for x in r["options"][1]["_legs"] if x["kind"] == "bus")
    leg = {"route": g["route"], "bs": g["bs"], "as": g["as"], "bt": g["board_time"][:5], "at": g["alight_time"][:5], "xw": 0}
    for rid, meta in db.route_meta.items():
        if meta["num"] == g["route"] and meta["use"] == "Y":
            seq = db._path_ids(rid)
            if g["bs"] in seq and g["as"] in seq[seq.index(g["bs"]):]:
                return {"leg": leg, "rid": rid, "b": seq.index(g["bs"]) + 1, "a": seq.index(g["as"]) + 1, "seq": seq}
    raise AssertionError("변형 없음")


# ---------- 버전 · 화면 글 · 올릴 파일 ----------
def test_version():
    assert A.VERSION == "v2.6.1"


def test_i18n_new_keys_in_all_languages():
    assert len(NEW_KEYS) == len(set(NEW_KEYS)) == 30
    for k in NEW_KEYS:
        holes = set()
        for L in LANGS:
            assert (I18N[L].get(k) or "").strip(), (L, k)
            holes.add(tuple(sorted(re.findall(r"\{(\w+)\}", I18N[L][k]))))
        assert len(holes) == 1, (k, holes)
    assert len({tuple(sorted(I18N[L])) for L in LANGS}) == 1


def test_every_key_used_in_page_exists():
    used = set(re.findall(r'\bt\("([a-z_0-9]+[a-z0-9])"', PAGE))  # 끝이 _인 것은 뒤에 이름을 붙이는 열쇠
    assert used and not used - set(I18N["ko"])


def test_upload_lists_have_realtime_only():
    for f in ("Dockerfile", ".dockerignore", ".gcloudignore", ".gitignore"):
        s = (ROOT / f).read_text(encoding="utf-8")
        assert "scripts/realtime.py" in s and "measure_rt" not in s and "data/rt" not in s, f
    sql = (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8")
    assert sql.count("'alert', 'live'))") == 2


# ---------- 자료 받기 (realtime.py) ----------
def test_arrival_time_is_calc_plus_prediction(api):
    api.data[("BusArrives", HALL)] = [arr("405136522", 5, 3, 25, calc=NOW - timedelta(seconds=70))]
    a = RT.arrivals(HALL)[0]
    assert a.eta == NOW - timedelta(seconds=70) + timedelta(minutes=5) and a.left == 3 and a.ord == 25


def test_bad_rows_are_dropped(api):
    ok = arr("405136522", 5, 3, 25)
    api.data[("BusArrives", HALL)] = [
        ok, arr("405136522", 5, 3, 25, calc=datetime(2025, 5, 8, 10, 0)), arr("405136522", 5, 3, 25, calc=NOW - timedelta(minutes=6)),
        arr("405136522", 5, 3, 25, calc=NOW + timedelta(minutes=5)), arr("405136522", 5, 3, 25, vh="0"), arr("405136522", 999, 3, 25),
        {**ok, "predictTravTm": None}, {**ok, "routeId": "<b>"}, {**ok, "calcDate": "어제"}, {}]
    assert len(RT.arrivals(HALL)) == 1
    api.data[("BusLocation", "405136522")] = [loc("405136522", 3), loc("405136522", 4, plate=None), loc("999999999", 5), {"routeId": "405136522"}]
    xs, got = RT.positions("405136522")
    assert [x.ord for x in xs] == [3] and got == NOW


def test_off_never_calls(api, monkeypatch):
    for v in ("", "0", "true"):
        monkeypatch.setenv("BUS_REALTIME", v)
        with pytest.raises(RT.RealtimeError):
            RT.arrivals(HALL)
        RT.warm(HALL)
        assert RT.status() == {"state": "off", "last_ok": None}
    assert api.calls == []


def test_cache_and_single_flight(api):
    api.delay, api.data[("BusArrives", HALL)] = 0.15, [arr("405136522", 5, 3, 25)]
    got = []
    ts = [threading.Thread(target=lambda: got.append(len(RT.arrivals(HALL)))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert got == [1] * 6 and len(api.calls) == 1
    RT.arrivals(HALL)
    assert len(api.calls) == 1 and RT.status()["state"] == "ok"


def test_rests_after_three_failures(api):
    for n in range(3):
        api.data[("BusArrives", f"40500000{n}")] = OSError("x")
        with pytest.raises(RT.RealtimeError):
            RT.arrivals(f"40500000{n}")
    assert len(api.calls) == 3 and RT.status()["state"] == "fail"
    with pytest.raises(RT.RealtimeError):
        RT.arrivals(HALL)
    assert len(api.calls) == 3  # 쉬는 동안 부르지 않음
    RT._state["rest_until"] = 0.0
    RT.arrivals(HALL)
    assert RT.status()["state"] == "ok"


def test_rate_limit_and_stale(api):
    api.data[("BusArrives", HALL)] = [arr("405136522", 5, 3, 25)]
    RT.arrivals(HALL)
    k = ("BusArrives", HALL)
    RT._cache[k] = (RT._cache[k][0] - 30, *RT._cache[k][1:])  # 30초 묵음
    RT._state.update(tokens=0.0, at=time.monotonic())
    assert len(RT.arrivals(HALL)) == 1 and len(api.calls) == 1  # 한도에 걸리면 60초 안의 것을 그냥 준다
    RT._state.update(tokens=0.0, at=time.monotonic())
    with pytest.raises(RT.RealtimeError):
        RT.arrivals(UNIV)


def test_vehicle_ids_hide_plates(api):
    api.data[("BusArrives", HALL)] = [arr("405136522", 5, 3, 25)]
    api.data[("BusLocation", "405136522")] = [loc("405136522", 22)]
    a, p = RT.arrivals(HALL)[0], RT.positions("405136522")[0][0]
    assert a.id == p.id and re.fullmatch(r"405136522-[0-9a-f]{8}", a.id)
    assert "9001" not in repr(a) + repr(p) and "9001" not in a.id
    other = RT.Position("405136521", 3, None, 40, RT._vid("405136521", "9001"), "9001")
    assert other.id != a.id and RT.same_vehicle(a.id, other)  # 왕복 회차로 변형이 바뀌어도 같은 차


# ---------- 맞추기와 셈 (PRD 7-5) ----------
def test_match_examples():
    s = [m("14:15"), m("14:30"), m("14:45")]
    assert B.live_match([m("14:28"), m("14:44")], s) == {1: 0, 2: 1}
    assert B.live_match([m("14:22")], s) == {0: 0}
    assert B.live_match([], s) == {} and B.live_match([m("14:22")], []) == {}
    assert B.live_match([m("14:04")], [m("14:15")]) == {}      # 11분 이르면 다른 차
    assert B.live_match([m("14:36")], [m("14:15")]) == {}      # 21분 늦으면 다른 차
    assert B.live_match([m("14:16"), m("14:17")], [m("14:15")]) == {0: 0}  # 두 차가 한 회차를 다투면 하나만


def _leg(tr, etas=()):
    trips = [{"bt": m(a), "at": m(b), "est": False} for a, b in tr]
    veh = [{"eta": m(e), "sec": m(e) * 60, "left": 3} for e in etas]
    return {"trips": trips, "veh": veh, "match": B.live_match([v["eta"] for v in veh], [t["bt"] for t in trips])}


@pytest.mark.parametrize("eta,slack,v,nx,arrive,order,gone", [
    (None, 10, "ok", None, "15:05", [0, 1], None),
    ("14:26", 7, "ok", None, "15:05", [0, 1], None),
    ("14:30", 3, "tight", None, "15:05", [0, 1], None),
    ("14:35", -2, "miss", "15:15", "15:25", [1, 0], None),
    ("14:21", None, None, "15:15", "15:25", [1, 0], "14:53"),
])
def test_table_7_5(eta, slack, v, nx, arrive, order, gone):
    o1 = {"walk": 2, "egress": 0, "legs": [{"route": "365", "bt": m("14:23"), "at": m("14:43"), "xw": 2},
                                           {"route": "510", "bt": m("14:55"), "at": m("15:05"), "xw": 0}]}
    o2 = {"walk": 0, "egress": 0, "legs": [{"route": "302", "bt": m("14:25"), "at": m("15:12"), "xw": 0}]}
    now = m("14:20") * 60
    a = B.live_option(o1, now, [_leg([("14:23", "14:43"), ("14:53", "15:13")], [eta] if eta else []), _leg([("14:55", "15:05"), ("15:15", "15:25")])])
    b = B.live_option(o2, now, [_leg([("14:25", "15:12")])])
    assert a["arrive"] == arrive and B.live_order([o1, o2], [a, b]) == order
    assert (a["gone"] or {}).get("next", {"time": None})["time"] == gone
    if slack is not None:
        assert (a["xfers"][0]["slack"], a["xfers"][0]["v"]) == (slack, v)
    assert ((a["xfers"][0]["next"] or {}).get("time") if v == "miss" else nx) == nx
    assert b["live"] is False and b["arrive"] == "15:12"


def test_late_bus_in_front_and_leave_time():
    o = {"walk": 5, "egress": 0, "legs": [{"route": "1", "bt": m("14:40"), "at": m("15:00"), "xw": 0}]}
    tr = [("14:15", "14:35"), ("14:40", "15:00"), ("15:00", "15:20")]
    x = B.live_option(o, m("14:20") * 60, [_leg(tr, ["14:27"])])
    assert x["earlier"]["eta"] == "14:27" and x["earlier"]["sched"] == "14:15" and x["leave"] == "14:35"
    x = B.live_option(o, m("14:20") * 60, [_leg(tr, ["14:24"])])
    assert x["earlier"] is None                                   # 걸어가서는 못 탐
    x = B.live_option(o, m("14:20") * 60, [_leg(tr, ["14:47"])])
    assert x["leave"] == "14:40" and x["legs"][0]["late"] == 7     # 7분 늦으면 2분 여유를 두고 늦게
    x = B.live_option(o, m("14:20") * 60, [_leg(tr, ["14:38"])])
    assert x["leave"] == "14:33" and x["changed"] is False         # 이르면 일찍, 도착은 3분 안쪽이면 그대로


def test_order_keeps_cards_without_stops():
    o = {"walk": 0, "egress": 0, "legs": []}
    assert B.live_order([o, o], [None, None]) == [0, 1]


# ---------- 실제 시간표 위에서 ----------
def test_route_cards_carry_stop_ids(db):
    r = db.plan_trip("제주시청", "제주대학교", depart_at="14:41")
    for o in r["options"]:
        for g in o["_legs"]:
            if g["kind"] == "bus":
                assert re.fullmatch(r"\d{9}", g["bs"]) and re.fullmatch(r"\d{9}", g["as"])


def test_live_options_on_real_timetable(api, db, trip):
    g = trip["leg"]
    late = m(g["bt"]) - m("14:41") + 3
    other = next(k for k, v in db.route_meta.items() if v["num"] != g["route"] and v["use"] == "Y")
    back = next((k for k, v in db.route_meta.items() if v["num"] == g["route"] and v["use"] == "Y" and g["bs"] not in db._path_ids(k)), None)
    api.data[("BusArrives", g["bs"])] = [arr(trip["rid"], late, 4, trip["b"]), arr(other, 1, 1, 5, vh="7990001")] \
        + ([arr(back, 2, 1, 5, vh="7990002")] if back else [])  # 반대 방향·다른 번호는 붙지 않음
    d = db.live_options("2026-12-14", [{"walk": 0, "egress": 0, "legs": [dict(g)]}])
    x = d["opts"][0]
    assert d["on"] and x["legs"][0] == {"eta": B._hm(m(g["bt"]) + 3), "in": late * 60, "left": 4, "late": 3} and d["order"] == [0]
    assert db.live_options("2026-12-15", [{"walk": 0, "egress": 0, "legs": [dict(g)]}]) == {"on": False, "why": "range"}
    assert db.live_options("2026-12-14", [{"walk": 0, "egress": 0, "legs": [{**g, "bt": "16:00", "at": "16:20"}]}]) == {"on": False, "why": "range"}


def test_live_track_follows_one_bus(api, db, trip):
    g, b, a = trip["leg"], trip["b"], trip["a"]
    st, al, pos = ("BusArrives", g["bs"]), ("BusArrives", g["as"]), ("BusLocation", trip["rid"])
    wait = m(g["bt"]) - m("14:41")
    api.data[st], api.data[pos] = [arr(trip["rid"], wait, 4, b)], [loc(trip["rid"], b - 3, low="Y")]
    d = db.live_track("2026-12-14", dict(g))
    x = d["bus"]
    assert (x["i"], x["bi"], x["ai"]) == (b - 4, b - 1, a - 1) and x["left"] == 4 and x["passed"] is False and x["low"] is True
    assert x["next"] == db.stations[trip["seq"][b - 4]]["name"]
    S = [db.stations[n] for n in trip["seq"][b - 5:b]]                         # 1-8: 막 지난 정류장 ~ 탈 곳
    assert d["path"] == [[x["lat"], x["lon"]] for x in S]
    vid = x["id"]
    # 탈 곳을 지남: 그 정류장의 도착 줄에서 사라지고 위치에만 있다
    api.now = NOW + timedelta(minutes=wait + 2)
    RT._cache.clear()
    api.data[st], api.data[al] = [], [arr(trip["rid"], 9, 5, a, calc=api.now)]
    api.data[pos] = [loc(trip["rid"], b + 2)]
    d = db.live_track("2026-12-14", dict(g), vid)
    x = d["bus"]
    assert "path" not in d                                                     # 탄 뒤에는 지도에 그리지 않으므로 좌표도 주지 않는다
    assert x["id"] == vid and x["passed"] and not x["done"] and x["eta"] is None and x["eta_as"] == f"{api.now + timedelta(minutes=9):%H:%M}" and x["est_as"] is False
    # 내릴 곳을 지남
    RT._cache.clear()
    api.data[al], api.data[pos] = [], [loc(trip["rid"], a + 1)]
    if a < len(trip["seq"]):
        assert db.live_track("2026-12-14", dict(g), vid)["bus"]["done"] is True
    # 사라짐
    RT._cache.clear()
    api.data[pos] = []
    d = db.live_track("2026-12-14", dict(g), vid)
    assert d["on"] and d["bus"] is None


def test_live_track_next_bus(api, db, trip):
    """이어 탈 버스 판정은 내릴 곳 도착 예정 + 걷기와 견준다."""
    g = trip["leg"]
    api.data[("BusArrives", g["bs"])] = [arr(trip["rid"], m(g["bt"]) - m("14:41") + 3, 9, trip["b"])]
    nxt = {**g, "bt": g["at"], "at": B._hm(m(g["at"]) + 20)}
    x = db.live_track("2026-12-14", {**g, "xw": 2}, nxt=nxt)["xfer"]
    assert x["slack"] == -5 and x["v"] == "miss"  # 3분 늦음 + 걷기 2분


def test_live_stop(api, db, trip):
    api.data[("BusArrives", HALL)] = [arr(trip["rid"], 4, 3, trip["b"]), arr(trip["rid"], 9, 7, trip["b"], vh="7990009")]
    d = db.live_stop(HALL)
    assert [(r["route"], r["min"], r["left"]) for r in d["rows"]] == [(trip["leg"]["route"], 4, 3)]  # 번호·종점마다 다음 차 하나
    assert db.live_stop("999999999") is None


# ---------- /api/live ----------
def _cards(g, **k):
    return {"date": "2026-12-14", "opts": [{"walk": 0, "egress": 0, "legs": [g]}], **k}


def test_live_body_validation(trip):
    g = trip["leg"]
    bad = [None, [], {}, {"stop": "1"}, {"stop": "40500203x"}, {"stop": HALL, "opts": []}, _cards({**g, "bs": "제주시청"}), _cards({**g, "bt": "25:00"}),
           _cards({**g, "route": "<b>"}), _cards({**g, "xw": -1}), {**_cards(g), "date": "오늘"}, {"date": "2026-12-14", "opts": []},
           {"date": "2026-12-14", "opts": [{"legs": [g]}] * 4}, {"date": "2026-12-14", "opts": [{"legs": [g] * 4}]},
           {"date": "2026-12-14", "track": {**g, "id": "405136522"}}, {"date": "2026-12-14", "track": {**g, "id": "405136522-zzzzzzzz"}},
           {"date": "2026-12-14", "track": {**g, "walk": 999}}, {"date": "2026-12-14", "track": {**g, "next": {"route": "1"}}}]
    for x in bad:
        with pytest.raises(WA.BadRequest):
            WA.live_body(x)
    assert WA.live_body(_cards(g, first=True))["first"] is True
    assert WA.live_body({"date": "2026-12-14", "track": {**g, "id": "405136522-0a1b2c3d", "walk": 3, "next": g}})["next"]["route"] == g["route"]


def test_api_live_off(client, trip, monkeypatch):
    monkeypatch.setenv("BUS_REALTIME", "0")
    monkeypatch.setattr(RT, "_request", lambda *a: pytest.fail("API를 부름"))
    S.RATE_HITS["live"].clear()
    for b in (_cards(trip["leg"], first=True), {"stop": HALL}, {"date": "2026-12-14", "track": trip["leg"]}):
        r = client.post("/api/live", json=b)
        assert r.status_code == 200 and r.json() == {"on": False, "why": "off"}
    assert rows(client) == []
    assert client.get("/api/health").json() == {"ok": True, "realtime": {"state": "off", "last_ok": None}}
    assert re.search(r"const REALTIME = false\b|REALTIME = false;", client.get("/").text)


def test_api_live_on(api, client, trip):  # api가 먼저: 서버가 실시간을 켠 채로 시작
    g = trip["leg"]
    S.RATE_HITS["live"].clear()
    api.data[("BusArrives", g["bs"])] = [arr(trip["rid"], m(g["bt"]) - m("14:41") + 3, 4, trip["b"])]
    api.data[("BusLocation", trip["rid"])] = [loc(trip["rid"], trip["b"] - 3)]
    rs = [client.post("/api/live", json=b) for b in (_cards(g, first=True), _cards(g), {"date": "2026-12-14", "track": {**g, "next": g}}, {"stop": g["bs"]})]
    assert all(r.status_code == 200 and r.json()["on"] for r in rs)
    for r in rs:  # 번호판·차 번호는 어디에도 없다
        assert "7009001" not in r.text and "9001" not in re.sub(r'"lat.*', "", r.text) and "제주00" not in r.text
    ev = [x for x in rows(client) if x["kind"] == "event"] or rows(client)
    assert len(ev) == 1                                            # 처음 붙일 때만 기록
    text = json.dumps(ev[0], ensure_ascii=False)
    assert g["bs"] not in text and "9001" not in text and '"n_live": 1' in text
    assert client.post("/api/live", json={"stop": "999999999"}).status_code == 404
    assert client.post("/api/live", json={"stop": "x"}).status_code == 400
    assert re.search(r"REALTIME = true\b", client.get("/").text)


def test_api_live_down_and_limit(client, api, trip, monkeypatch):
    S.RATE_HITS["live"].clear()
    api.data[("BusArrives", HALL)] = OSError("x")
    assert client.post("/api/live", json={"stop": HALL}).json() == {"on": False, "why": "down"}
    monkeypatch.setattr(B.BusDB, "live_stop", lambda *a, **k: 1 / 0)
    r = client.post("/api/live", json={"stop": HALL})
    assert r.status_code == 200 and r.json() == {"on": False, "why": "down"}
    monkeypatch.setitem(S.RATE_PER_MIN, "live", 2)
    assert client.post("/api/live", json={"stop": HALL}).status_code == 429


# ---------- 대화 도구 ----------
def _agent(db, fixed=None):
    a = A.Agent.__new__(A.Agent)
    a.db, a.fixed_now, a.when, a.tool_cfg, a.tool_cfg_rt = db, fixed, None, ["기본"], ["실시간"]
    return a


def test_agent_unchanged_when_off(db, monkeypatch):
    """FR-35: 꺼져 있거나 시각을 정한 질문·고정 시각 실행이면 규칙·도구가 v2.5.2와 같다."""
    monkeypatch.setenv("BUS_REALTIME", "0")
    assert _agent(db)._setup() == (A.SYSTEM, ["기본"])
    monkeypatch.setenv("BUS_REALTIME", "1")
    assert _agent(db)._setup() == (A.SYSTEM + A.RT_RULE, ["실시간"])
    assert _agent(db, NOW)._setup() == (A.SYSTEM, ["기본"])
    a = _agent(db)
    a.when = {"mode": "depart", "date": "2026-12-15", "time": "09:00"}
    assert a._setup() == (A.SYSTEM, ["기본"])
    assert not A.LIVE_NAMES & {t["name"] for t in A.TOOLS} and "live_arrivals" not in A.SYSTEM


def test_live_tools(api, db, trip):
    g = trip["leg"]
    api.data[("BusArrives", g["bs"])] = [arr(trip["rid"], 5, 3, trip["b"])]
    api.data[("BusLocation", trip["rid"])] = [loc(trip["rid"], trip["b"] - 2)]
    d = db.live_arrivals("제주시청(아라방면)", g["route"])
    assert d["arrivals"][0]["in_min"] == 5 and d["arrivals"][0]["stops_left"] == 3 and "실시간" in d["source"]
    e = db.live_buses(g["route"])
    assert e["buses"] and all("stop_no" not in x for x in e["buses"])         # 순번 "4/11"을 "4번째 정류장 전"으로 잘못 읽었음 (실제 Gemini, 2026-12-14)
    assert e["count"] == 1 and e["buses"][0]["next_stop"] == db.stations[trip["seq"][trip["b"] - 3]]["name"]
    assert "9001" not in json.dumps([d, e], ensure_ascii=False)
    api.data.clear()
    RT._cache.clear()
    assert "station_departures" in db.live_arrivals("제주시청(아라방면)", g["route"])["note"] and "note" in db.live_buses(g["route"])


# ---------- 화면 계산 (node) ----------
def test_card_says_when_the_bus_comes():
    """1-6, FR-27: 1-8: 타기 전 카드는 무엇이 몇 분 뒤 오는지, 몇 정류장 전인지. 타는 중에는 내릴 시각만."""
    js = "const LV_DROP = 300000, COLORS = ['c'], GO_BUS = '', esc = (x) => x, nmShort = (x) => x, t = (k, v) => k + (v ? JSON.stringify(v) : '');\n" \
        + _line("const goFresh") + _src("function goDir(b, L)") + _src("function nxNum(n, est, L)") + _src("function nextTopHtml(b, a, tk, say, sub, L)") + """
const b = {k: 0, route: "365", board: "시청", alight: "대학", boardT: "14:49", alightT: "15:10"}, go = null;
const tk = {k: 0, at: Date.now(), b: null, bus: {next: "삼성초", left: 3, in: 200}};
const h = (phase, k, sub) => nextTopHtml(b, {phase, main: {n: 21}}, k, "", sub, "ko");
console.log(JSON.stringify([h("wait", tk, ""), h("walk", tk, "걷기"), h("ride", {...tk, b: 889}, "x"), h("wait", null, "")]));"""
    wait, walk, ride, off = _node(js)
    assert 'lv_coming{"route":"365","n":3}' in wait and "lv_where" not in wait and '"min":3' in wait and "14:49" in wait
    assert walk.index("걷기") < walk.index("lv_coming")
    assert '<div class="nx-sub">x</div>' in ride and "삼성초" not in ride and "lv_coming" not in ride and "15:10" in ride
    assert "lv_coming" not in off and "go_pill" in off


CLOCK_JS = "const pad2 = (n) => String(n).padStart(2, '0');\n" + _line("const hhmm = ") + _line("const toMin = ") + _line("const minsTo = ")


def test_live_clock():
    """FR-29: 시간표 시각 위에 실시간을 얹는다. 나선 뒤에는 나설 때가 늦춰지지 않는다."""
    js = CLOCK_JS + _src("function liveClock(c, T, left = null)") + _src("function clockOff(c, s)") + """
const c = {source: "timetable", leave: "14:38", arrive: "15:10", segs: [
  {kind: "walk", n: 0, walkMin: 5}, {kind: "bus", n: 1, k: 0, boardT: "14:43", alightT: "15:06", boardEst: true, alightEst: true},
  {kind: "walk", n: 2, walkMin: 4, last: true}, {kind: "end"}]};
const pick = (x) => [x.source, x.leave, x.segs[1].boardT, x.segs[1].alightT, x.arrive, x.segs[1].boardEst];
console.log(JSON.stringify([pick(liveClock(c, {})), pick(liveClock(c, {0: {b: 890, a: 913}})), pick(liveClock(c, {0: {b: 890, a: 913}}, 878)),
  pick(liveClock(c, {0: {b: 881, a: 904}})), c.leave, liveClock(null, {0: {b: 1, a: 2}})]));"""
    same, late, left, early, orig, none = _node(js)
    assert same == ["timetable", "14:38", "14:43", "15:06", "15:10", True]
    assert late == ["live", "14:43", "14:50", "15:13", "15:17", False]
    assert left[1] == "14:38" and left[2] == "14:50"
    assert early[1:3] == ["14:36", "14:41"] and orig == "14:38" and none is None


def test_card_times_and_rows():
    js = CLOCK_JS + "const t = (k, v) => k + (v ? JSON.stringify(v) : '');\n" + _src("function liveTimes(o, x)") + _src("function liveRows(o, x, L, ago = 0)") \
        + _src("function liveXferRow(f, L)") + _src("function stopLive(rows, lv)") + """
const o = {leave_at: "14:20", arrive_at: "15:05", total_min: 45, _legs: [{kind: "bus", route: "365"}, {kind: "bus", route: "510"}]};
const x = {live: true, changed: true, leave: "14:31", arrive: "15:25", gone: null, earlier: {in: 240}, legs: [{in: 900, left: 4, late: 12}, null],
  xfers: [{v: "miss", slack: -2, next: {route: "510", time: "15:15"}}]};
console.log(JSON.stringify({
  t: [liveTimes(o, null), liveTimes(o, x), liveTimes(o, {...x, changed: false, arrive: "15:06"})],
  r: [liveRows(o, "wait", "ko"), liveRows(o, null, "ko"), liveRows(o, x, "ko"), liveRows(o, {...x, xfers: []}, "ko", 870),
      liveRows(o, {...x, gone: {next: null}, legs: [null, null], xfers: []}, "ko")],
  s: stopLive([{route: "365", dest: "대학"}, {route: "365", dest: "공항"}, {route: "1", dest: "가"}],
     [{route: "365", dest: "공항", min: 2}, {route: "1", dest: "나", min: 3}, {route: "9", dest: "다", min: 4}, {route: "365", dest: "기타", min: 5}])}));"""
    d = _node(js)
    assert [(x["leave"], x["arrive"], x["min"], x["old"]) for x in d["t"]] == [
        ("14:20", "15:05", 45, None), ("14:31", "15:25", 54, "15:05"), ("14:31", "15:05", 34, None)]
    wait, none, miss, soon, gone = d["r"]
    assert wait[0]["txt"] == "lv_wait" and none[0]["txt"] == "lv_none" and len(miss) == 2
    assert '"n":15' in miss[0]["txt"] and miss[0]["warn"] and "lv_miss" in miss[1]["txt"] and miss[1]["cls"] == "miss"
    assert soon[0]["txt"].startswith("lv_bus_soon") and "lv_earlier" in soon[1]["txt"]
    assert "lv_gone_none" in gone[0]["txt"]
    assert [(r["route"], r["dest"], (r.get("live") or {}).get("min")) for r in d["s"]] == [
        ("9", "다", 4), ("365", "기타", 5), ("365", "대학", None), ("365", "공항", 2), ("1", "가", 3)]


def test_page_never_sends_location_or_plates():
    """실시간 요청 몸통에는 정류장 번호·노선·시각만. 내 위치(geo·ME)를 쓰지 않는다."""
    for f in ("async function goPoll(force = false)", "function liveReq(rec)", "async function postLive("):
        s = _src(f)
        assert not re.search(r"\b(lat|lon|coords|ME|geo)\b", s), f
    assert "localStorage" not in _src("function goGot(d)") and "sessionStorage" not in _src("function goGot(d)")


def test_page_wiring():
    assert "goPoll(true);" in _src("function goOpen(")
    assert '$("goTopBack").onclick = goClose' in PAGE and 'id="goPill"' in PAGE
    assert "document.hidden" in _src("async function goPoll(force = false)")   # 가려지면 부르지 않음


def test_bus_on_the_map_only_while_waiting():
    """1-8, FR-40: 기다리는 단계에서만 탈 버스 한 대. 자리는 막 지난 정류장과 다음 정류장의 가운데."""
    js = "const LV_DROP = 300000;\n" + _line("const goFresh") + _src("function nowBus(c, a)") + _src("function busSpot(g)") + """
const bus = (k) => ({kind: "bus", k, route: "365"}), segs = [{kind: "walk"}, bus(0), {kind: "xfer"}, bus(1), {kind: "end"}];
const at = {before: -1, walk: 0, wait: 1, ride: 1, xfer: 2, walk_last: 4};
const tk = (o = {}) => ({k: 0, at: Date.now(), b: null, path: [[0, 0], [2, 4], [6, 8]], ...o, bus: {i: 5, next: "삼성초", left: 2, passed: false, ...o.bus}});
const g = (phase, t) => ({state: {mode: "count", c: {segs}, act: {phase, cur: at[phase]}}, tk: t});
const S = (phase, t) => busSpot(g(phase, t));
console.log(JSON.stringify({
  wait: S("wait", tk()), before: !!S("before", tk()), walk: !!S("walk", tk()), xfer: !!S("xfer", tk({k: 1})), first: S("wait", tk({bus: {i: 0}})),
  none: [S("ride", tk()), S("xfer", tk()), S("walk_last", tk()), S("wait", null), S("wait", tk({b: 889})), S("wait", tk({bus: {passed: true}})),
         S("wait", tk({path: []})), S("wait", tk({at: Date.now() - 301000})), busSpot(null), busSpot({state: {mode: "plan"}, tk: tk()})]}));"""
    d = _node(js)
    assert d["wait"] == {"k": 0, "route": "365", "at": [1, 2], "way": [[1, 2], [2, 4], [6, 8]], "stop": "삼성초", "left": 2}
    assert d["before"] and d["walk"] and d["xfer"]
    assert d["first"]["at"] == [0, 0] and d["first"]["way"] == [[0, 0], [2, 4], [6, 8]]   # 기점에서 아직 안 떠남
    assert d["none"] == [None] * 10


def test_map_follows_the_waiting_bus_unless_the_user_moved_it():
    """FR-42: 걸어가는 중, 지도를 옮김·확대, 다른 단계를 고름 → 다시 맞추지 않는다."""
    js = "let go, userPanned, fitLv = 5, lv; const map = {getLevel: () => lv}, stepOf = (r) => r.step;\n" + _src("function busHold()") + """
const h = (o = {}) => { userPanned = !!o.pan; lv = o.lv || 5; go = {n: 1, rec: {step: o.step ?? 1}, state: {mode: o.mode || "count", act: {phase: o.phase || "wait"}}}; return busHold(); };
console.log(JSON.stringify([h(), h({phase: "before"}), h({phase: "xfer"}), h({phase: "walk"}), h({pan: 1}), h({lv: 4}), h({step: -1}), h({step: 2}), h({mode: "plan"})]));"""
    assert _node(js) == [False, False, False] + [True] * 6


def test_no_old_map_bus_code():
    """1-7: 탄 뒤 따라가기, 정류장 사이 움직임, 어림 안내는 되살리지 않는다."""
    for gone in ("busTrack", "busFit", "busStep(", "goTrack", "lv_est_note", "busEstNote", "go_track", "lv_next_stop", "lv_left_alight"):
        assert gone not in PAGE, gone
    assert "removeBus();" in _src("function goEnd()") and "drawBus();" in _src("function paintGo()") and "drawBus(true);" in _src("function goFollow(force)")
    assert 's.kind !== "bus" ? [...go.pts, ...x.way]' in _src("function drawBus(refit = false)")   # 나서기 전·환승 걷기는 걷는 길도 함께 (_legs의 걷기는 walk_access 등)
    d = _src("function drawBus(refit = false)") + _src("function busSpot(g)") + _src("function removeBus()")
    assert "localStorage" not in d and "sessionStorage" not in d and "fetch(" not in d and "requestAnimationFrame" not in d
    assert all(k not in I18N[L] for L in LANGS for k in ("go_track", "lv_est_note", "lv_next_stop", "lv_left_alight"))


# ---------- 이름 그대로 부른 정류장 (2026-12-14 실제 Gemini 질문에서 발견: '제주시청(아라방면)' → 남국원) ----------
def test_exact_stop_name_wins(db):
    ids = lambda n: set(db._resolve_station(n)[0])  # noqa: E731
    own = lambda n: {s for s, st in db.stations.items() if st["name"] == n and db.station_routes.get(s)}  # noqa: E731
    assert ids("제주시청(아라방면)") == {HALL} == ids("제주시청 (아라방면)") and db._resolve_station("제주시청(아라방면)")[1] == "제주시청(아라방면)"
    assert ids("제주시청") == own("제주시청(아라방면)") | own("제주시청(광양방면)")        # 방향 없이 부르면 전처럼 길 양쪽
    assert ids("고산동산(아라방면)") == own("고산동산(아라방면) / 국립제주트라우마치유센터")   # ' / ' 이름은 한쪽만 불러도
    assert own("제주국제공항(600번)") <= ids("제주국제공항(600번)") and len(ids("제주국제공항(600번)")) > 1 and not ids("제주국제공항(600번)") & own("왕대왓(600번)")
    assert own("제주버스터미널") <= ids("제주버스터미널(종점)")                              # 내리기만 하는 곳은 바탕 이름이 같은 곳과 함께
    assert db.find_stations("제주시청(아라방면)")["stations"][0]["name"] == "제주시청(아라방면)"
    assert db._resolve_for_route("제주시청(아라방면)", "365")[0] == [HALL]
    names = {st["name"] for s, st in db.stations.items() if db.station_routes.get(s) and "(" in st["name"]}
    assert len(names) > 100 and not [n for n in names if not own(n) & ids(n)]              # 괄호가 있는 이름은 모두 자기 정류장이 들어감


def test_next_bus_question_uses_live_first():
    """'When is the next bus coming?'에 시간표로만 답했음 (실제 Gemini, 2026-12-14)."""
    assert "When is the next bus coming?" in A.RT_RULE and "다음 버스 언제 와?" in A.RT_RULE and "live_arrivals를 먼저" in A.RT_RULE
    assert "When is the next bus" not in A.SYSTEM
