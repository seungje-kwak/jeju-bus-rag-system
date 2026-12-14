"""v2.5.2 시험: '이 경로로 가기' → '다음 할 일' 화면(카드·진행 막대·줄 그림 '지금') · 내릴 곳 알림 (휴대폰 GPS)
(tasks/prd-next-card-alight-alert-v2.5.2.md 7-8).

Gemini·카카오를 부르지 않는다. 화면 동작(시트·지도·진동·소리)은 미리보기 브라우저에서 확인한다 (PRD 10장).
"""

import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent as A  # noqa: E402
import busdb  # noqa: E402
import server as S  # noqa: E402
import webapi as WA  # noqa: E402
from test_server import client, rows  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = ["go_btn", "go_back", "go_back_aria",
            "nx_label", "nx_basis", "nx_bus_in", "nx_bus_in_h", "nx_bus_soon", "nx_walk_by", "nx_walk_now", "nx_ride", "nx_ride_soon",
            "nx_ride_sub", "nx_xfer_walk", "nx_to_dest", "nx_arrived", "nx_dest", "nx_plan", "nx_plan_nodate", "nx_plan_note", "nx_over",
            "nx_seg_walk", "nx_seg_xfer", "nx_seg_end", "nx_now_aria", "nx_now_badge",
            "al_btn", "al_on", "al_off", "al_status", "al_keep", "al_nowake", "al_novib", "al_wait_gps", "al_rough",
            "al_prev_title", "al_at_title", "al_ko_name", "al_sub", "al_bell", "al_ok", "al_done", "al_off_route", "al_long", "al_chip",
            "al_intro_title", "al_intro_body", "al_intro_gps", "al_intro_limit", "al_intro_yes", "al_intro_no"]
NOW = datetime(2026, 12, 11, 9, 53)  # 금요일 (PRD 7-7)


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def _node(js):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    return json.loads(subprocess.run([node], input=js, capture_output=True, text=True, check=True, timeout=30,
                                     encoding="utf-8").stdout)


# ---------- 1·2. 버전 · 화면 글 ----------
def test_version():
    assert A.VERSION.startswith("v2.")  # v2.6.1부터 정확한 값은 test_v261.py


def test_i18n_new_keys_in_all_languages():
    assert len(NEW_KEYS) == len(set(NEW_KEYS)) == 51
    for L in LANGS:
        for k in NEW_KEYS:
            assert (I18N[L].get(k) or "").strip(), (L, k)
    for k in NEW_KEYS:  # {…} 자리 이름이 네 언어에서 같다
        holes = {L: sorted(re.findall(r"\{(\w+)\}", I18N[L][k])) for L in LANGS}
        assert len({tuple(v) for v in holes.values()}) == 1, (k, holes)


def test_save_notice_mentions_alert():
    """FR-49: 저장 안내에 알림 기록(위치 없이)과 '위치는 휴대폰 안에서만'."""
    words = {"ko": ("내릴 곳 알림", "이 휴대폰 안에서만"), "en": ("stop alert", "stays on this phone"), "zh": ("下车提醒", "不会发送到任何地方"),
             "ja": ("降車通知", "どこにも送りません")}
    for L, (p1, p2) in words.items():
        assert p1 in I18N[L]["save_p1"], L
        assert p2 in I18N[L]["save_p2"], L


# ---------- 3. 서버: 1정거장 전 정류장 좌표 prev (FR-40) ----------
@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=NOW)


def _all_options(r: dict) -> list[dict]:
    return (list(r.get("options") or []) + ([r["late_option"]] if r.get("late_option") else [])
            + list(((r.get("no_route") or {}).get("next_day") or {}).get("options") or []))


@pytest.mark.parametrize("o, d, kw", [
    ("제주대학교병원", "중문관광단지", {"depart_at": "10:00"}),   # PRD 7-7 예시 (181 → 510)
    ("제주시청", "함덕해수욕장", {"depart_at": "10:00"}),          # 처음 걷기
    ("제주시청", "남녕고등학교", {"depart_at": "13:55"}),          # 환승 걷기
    ("제주국제공항", "성산일출봉", {"depart_at": "09:00"}),
])
def test_geo_has_prev(db, o, d, kw):
    r = db.plan_trip(o, d, date="2026-12-11", **kw)
    opts = _all_options(r)
    assert opts, (o, d)
    for x in opts:
        buses = [g for g in x["_geo"] if g["kind"] == "bus"]
        assert buses
        for g in buses:
            p = g["prev"]
            assert len(p) == 3 and all(isinstance(v, float) for v in p[:2]) and isinstance(p[2], str)
            assert 33.1 < p[0] < 33.6 and 126.1 < p[1] < 127.0
            if len(g["path"]) >= 2:
                assert p[:2] == g["path"][-2], (g["route"], p, g["path"][-2:])
        # 다른 칸은 그대로: 걷기에는 prev 없음
        assert all("prev" not in g for g in x["_geo"] if g["kind"] != "bus")


def test_prev_is_board_for_one_stop(db):
    """한 정거장만 타는 구간: 1정거장 전 = 탄 곳."""
    seen = 0
    for o, d in (("제주시청", "광양"), ("제주버스터미널", "제주시청"), ("한라병원", "제주도청"), ("제주대학교", "제주대학교병원")):
        try:
            r = db.plan_trip(o, d, depart_at="10:00", date="2026-12-11")
        except Exception:  # noqa: BLE001 — 이름을 못 찾으면 다음 쌍
            continue
        for x in _all_options(r):
            for g, l in zip([g for g in x["_geo"] if g["kind"] == "bus"], [l for l in x["_legs"] if l["kind"] == "bus"]):
                if l["stops"] == 1:
                    seen += 1
                    assert g["prev"] == g["board"][:3] or g["prev"][:2] == g["board"][:2]
    if not seen:
        pytest.skip("한 정거장만 타는 구간이 나온 예가 없음 (판단 함수 시험이 그 경우를 본다)")


# ---------- 4. webapi.alert_event (FR-46) ----------
def test_alert_event_whitelist():
    on = WA.alert_event({"act": "on", "n": 2, "vib": True, "wake": False, "lang": "en", "lat": 33.5, "lon": 126.5, "acc": 5,
                         "name": "제주시청", "route": "181"})
    assert on == {"act": "on", "lang": "en", "n": 2, "vib": True, "wake": False}
    fire = WA.alert_event({"act": "fire", "k": 2, "n": 2, "stage": "at", "lang": "xx", "coords": [33.5, 126.5]})
    assert fire == {"act": "fire", "lang": None, "n": 2, "k": 2, "stage": "at", "late": False}
    assert WA.alert_event({"act": "fire", "k": 1, "n": 1, "stage": "prev", "late": True, "lang": "ko"})["late"] is True
    off = WA.alert_event({"act": "off", "why": "done", "fired": 4, "lang": "ja"})
    assert off == {"act": "off", "lang": "ja", "why": "done", "fired": 4}
    assert WA.alert_event({"act": "off", "why": "user"})["fired"] == 0
    for d in (on, fire, off):
        assert not set(d) & {"lat", "lon", "acc", "coords", "name", "route"}


@pytest.mark.parametrize("bad", [
    {"act": "go"}, {}, None, [], "on",
    {"act": "on", "n": 0, "vib": True, "wake": True},
    {"act": "on", "n": "2", "vib": True, "wake": True},
    {"act": "on", "n": 2, "vib": "yes", "wake": True},
    {"act": "fire", "k": 3, "n": 2, "stage": "prev"},
    {"act": "fire", "k": 1, "n": 2, "stage": "near"},
    {"act": "fire", "k": True, "n": 2, "stage": "at"},
    {"act": "off", "why": "bored"},
    {"act": "off", "why": "user", "fired": 100},
])
def test_alert_event_rejects(bad):
    with pytest.raises(WA.BadRequest):
        WA.alert_event(bad)


# ---------- 5. /api/alert (FR-46) ----------
def test_alert_endpoint_saves_without_coords(client):  # noqa: F811
    for h in S.RATE_HITS.values():
        h.clear()
    r = client.post("/api/alert", json={"act": "on", "n": 2, "vib": True, "wake": True, "lang": "ko", "lat": 33.49962, "lon": 126.53119},
                    headers={"X-Bus-Session": "abc"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    ev = [x for x in rows(client) if x["kind"] == "event"]
    assert len(ev) == 1 and ev[0]["event"] == "alert" and ev[0]["data"] == {"act": "on", "lang": "ko", "n": 2, "vib": True, "wake": True}
    s = json.dumps(ev[0], ensure_ascii=False)
    assert not re.search(r"\b3[23]\.\d{3}", s) and not re.search(r"\b12[67]\.\d{3}", s)
    assert client.post("/api/alert", json={"act": "fire", "k": 5, "n": 2, "stage": "at"}).status_code == 400
    assert client.post("/api/alert", content=b"not json", headers={"Content-Type": "application/json"}).status_code in (400, 422)
    assert len([x for x in rows(client) if x["kind"] == "event"]) == 1  # 틀린 요청은 저장하지 않음


def test_alert_endpoint_rate_limit(client):  # noqa: F811
    for h in S.RATE_HITS.values():
        h.clear()
    body = {"act": "off", "why": "user", "fired": 0}
    codes = [client.post("/api/alert", json=body).status_code for _ in range(S.RATE_PER_MIN["alert"] + 1)]
    assert codes[:-1] == [200] * S.RATE_PER_MIN["alert"] and codes[-1] == 429


def test_local_server_accepts_alert():
    """FR-48: 로컬 web.py도 /api/alert를 검사만 하고 저장하지 않는다 (글 검사)."""
    src = (ROOT / "scripts" / "web.py").read_text(encoding="utf-8")
    i = src.index('if self.path == "/api/alert"')
    block = src[i:i + 400]
    assert "WA.alert_event(body)" in block and "save" not in block.lower()


# ---------- 6. 표 ----------
def test_schema_allows_alert():
    sql = (ROOT / "supabase" / "schema.sql").read_text(encoding="utf-8")
    assert "check (kind in ('route', 'stop', 'address', 'alert', 'live'))" in sql  # v2.6.1: live


# ---------- 7. 페이지 글 ----------
def test_page_has_parts():
    for w in ("function goOpen(", "function goClose(", "function renderGo(", "function goFollow(", 'id="rvGo"', 'data-i18n="go_btn"',
              "function tripClock(", "function nextAction(", "function alertPlan(", "function alertCheck(", "watchPosition(",
              "navigator.wakeLock", "navigator.vibrate", "AudioContext", '"busAlertIntro"', 'id="goView"', 'id="nextCard"',
              'id="alertBox"', 'id="alertIntro"', 'id="alChip"', 'id="alRv"', 'role="alertdialog"', 'id="nextLive"'):
        assert w in PAGE, w
    # 시각은 tripClock 한 곳에서만 꺼낸다 (FR-13, 실시간 자리)
    assert "board_time" not in _src("function nextAction(c, x)") and "board_time" not in _src("function goState(v, o, now)")
    assert 'source: "timetable"' in _src("function tripClock(o)")
    # 30초 타이머 하나 (새 타이머 없음, FR-25)
    assert PAGE.count("30000)") == 1 and "paintGo();" in PAGE[PAGE.index("setInterval(() => { if (!document.hidden)"):][:120]
    # PC 버튼 (FR-2) · 휴대폰 접힘 높이 (FR-1, FR-8)
    assert 'class="gobtn"' in _src("function optCards(") and "goOpen(rec, i)" in _src("function optCards(")
    sh = _src("function sheetHeights()")
    assert 'hh("rvGo")' in sh and 'hh("nextCard")' in sh  # v2.6.1: 접힘에는 '다음 할 일' 카드만 (제목·요약은 반·전체에서)
    # 그대로 지키는 것: ✕ 동작, 줄 그림 고른 단계
    assert '$("mapClose").onclick = () => backToChat(true);' in PAGE
    assert "goEnd();" in _src("function backToChat(") and "goEnd();" in _src("function openRouteView(")


def test_location_never_leaves_the_phone():
    """FR-44, FR-45: 위치는 판단에만. 기록 몸통·저장소·출발 칸에 넣지 않음."""
    log = _src("function alertLog(act, extra = {})")
    assert not re.search(r"lat|lon|coords|acc", log)
    assert '"/api/alert"' in log and "keepalive: true" in log
    fx = _src("function onFix(p)")
    for w in ("localStorage", "sessionStorage", "fetch", "sendBeacon", "console.", "ep.", "setEp", "MSGS"):
        assert w not in fx, w
    # 알림 자료·판단 결과에 내 위치가 남지 않음
    assert "p.coords" not in _src("function alertCheck(plan, fix)") and "coords" not in _src("function alertPlan(o)")
    # alertOn·alertFire 기록은 허용 칸만
    assert 'alertLog("on", { n: plan.length, vib, wake: a.wakeOk })' in _src("function alertOn(rec, sel)")
    assert 'alertLog("fire", { k: ev.k + 1, n: a.plan.length, stage: ev.stage, late: !!ev.late })' in _src("function alertFire(ev)")
    assert 'alertLog("off", { why, fired: Math.min(99, a.fired) })' in _src("function alertOff(why, hint = true)")
    assert not re.search(r"setItem\([^)]*(lat|lon|coords)", PAGE)


def test_alert_wiring():
    on = _src("function alertOn(rec, sel)")
    assert on.index("new AC()") < on.index("watchPosition(")          # 소리는 누른 동작 안에서 먼저 연다 (FR-30)
    assert "enableHighAccuracy: true, maximumAge: 3000, timeout: 30000" in on
    assert "geoUsable()" in on and "busGeo" not in on                    # 위치 설정과 상관없이 켤 수 있음
    off = _src("function alertOff(why, hint = true)")
    for w in ("clearWatch", "release()", "clearInterval(a.repeat)", "ctx.close()"):
        assert w in off, w
    dr = _src("function draw(items")
    assert "if (go && items !== go.rec.items) goEnd();" in dr
    assert 'if (stopAl && (items !== stopAl.rec.items || idx !== stopAl.sel)) alertOff("route");' in dr
    assert "ring(); a.repeatN = 1;" in _src("function alertFire(ev)") and "vib([300])" in _src("function alertFire(ev)")
    assert "vib([400, 200, 400, 200, 400]); beep(3);" in PAGE
    gc = _src("function goClose()")
    assert "alertOff" not in gc                                           # '‹ 경로 목록'은 알림을 끄지 않음 (FR-41)
    assert "alertOff" not in _src("function backToChat(")


# ---------- 8. node 시험 (순수 함수) ----------
CLOCK_JS = ("const toMin = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m; };\n"
            "const LEAVE_MAX = 180, LEAVE_PAST = 10;\n"
            + _src("function tripClock(o)") + _src("function clockOff(c, s)") + _src("function nextAction(c, x)")
            + _src("function goState(v, o, now)"))

# PRD 7-7 예시 1번 경로 (실제 _legs 모양): 181 10:05(추정) → 11:06 같은 정류장 환승 510 11:13 → 11:34(추정)
OPT1 = {"leave_at": "10:05", "arrive_at": "11:34", "_legs": [
    {"kind": "bus", "route": "181", "board": "제주대학교병원", "board_time": "10:05", "board_est": 1,
     "alight": "제주월드컵경기장 서귀포버스터미널", "alight_time": "11:06", "stops": 12, "g": 0},
    {"kind": "bus", "route": "510", "board": "제주월드컵경기장 서귀포버스터미널", "board_time": "11:13",
     "alight": "중문관광단지입구", "alight_time": "11:34", "alight_est": 1, "stops": 18, "g": 1}]}
# 처음 걷기 · 환승 걷기 · 끝 걷기가 있는 경로 (예시 3번 모양)
OPT3 = {"leave_at": "10:05", "arrive_at": "11:37", "_legs": [
    {"kind": "walk_access", "min": 3, "to": "제주대학교병원", "g": 0},
    {"kind": "bus", "route": "355", "board": "제주대학교병원", "board_time": "10:10", "alight": "한라병원", "alight_time": "10:50", "stops": 20, "g": 0},
    {"kind": "walk_transfer", "min": 3, "from": "한라병원", "to": "한라병원(서)", "g": 1},
    {"kind": "bus", "route": "282", "board": "한라병원(서)", "board_time": "11:00", "alight": "중문", "alight_time": "11:30", "stops": 15, "g": 2},
    {"kind": "walk_egress", "min": 7, "g": 3}]}


def test_next_action_in_node():
    js = CLOCK_JS + "const O1 = " + json.dumps(OPT1, ensure_ascii=False) + ", O3 = " + json.dumps(OPT3, ensure_ascii=False) + """;
const V = (date, extra = {}) => ({ kind: "main", opts: [], r: { mode: "depart", day: { date } }, ...extra });
const at = (hm, date = "2026-12-11") => ({ date, min: toMin(hm) });
const st = (o, hm, v = V("2026-12-11")) => { const s = goState(v, o, at(hm)); delete s.c; return s; };
const out = { c1: tripClock(O1), c3: tripClock(O3), none: tripClock({ leave_at: "10:00", arrive_at: "10:30", steps: ["x"] }) };
out.t1 = ["07:04", "09:53", "10:05", "11:08", "11:30", "11:40", "11:45"].map((h) => st(O1, h));
out.t3 = ["09:58", "10:05", "10:09", "10:20", "10:52", "11:32"].map((h) => st(O3, h));
out.tomorrow = st(O1, "09:53", { kind: "next", opts: [], day: { date: "2026-12-12" }, r: { day: { date: "2026-12-11" } } });
out.arrive = st(O1, "09:53", V("2026-12-11", { r: { mode: "arrive", day: { date: "2026-12-11" } } }));
out.nodate = st(O1, "09:53", { kind: "main", opts: [], r: {} });
const M = { leave_at: "00:10", arrive_at: "00:40", _legs: [{ kind: "bus", route: "101", board: "A", board_time: "00:10", alight: "B", alight_time: "00:40", stops: 5, g: 0 }] };
out.midnight = st(M, "23:50");
out.late = st({ leave_at: "23:40", arrive_at: "00:20", _legs: [{ kind: "bus", route: "101", board: "A", board_time: "23:40", alight: "B", alight_time: "00:20", stops: 5, g: 0 }] }, "00:05");
console.log(JSON.stringify(out));"""
    out = _node(js)
    c1 = out["c1"]
    assert c1["source"] == "timetable" and [s["kind"] for s in c1["segs"]] == ["bus", "xfer", "bus", "end"]
    assert c1["segs"][1] == {"kind": "xfer", "n": None, "pn": 0, "walkMin": 0, "walkTo": None}
    assert [s["kind"] for s in out["c3"]["segs"]] == ["walk", "bus", "xfer", "bus", "walk", "end"]
    assert out["c3"]["segs"][2]["n"] == 2 and out["c3"]["segs"][4]["last"] is True
    assert out["none"] is None                                       # 옛 답 (_legs 없음)

    p0, before, ride, xfer, ride2, arrived, over = out["t1"]
    assert p0["mode"] == "plan" and p0["note"] == "nx_plan_note" and p0["act"] is None          # 07:04: 3시간 넘게 전
    assert before["mode"] == "count" and before["act"]["phase"] == "before" and before["act"]["cur"] == -1
    assert before["act"]["main"] == {"key": "nx_bus_in", "route": "181", "stop": "제주대학교병원", "n": 12, "h": 0, "m": 12, "est": True}
    assert before["act"]["n"] == 0 and before["act"]["sub"] is None                              # 지도 = 181 단계
    assert ride["act"]["phase"] == "ride" and ride["act"]["main"]["key"] == "nx_ride" and ride["act"]["main"]["n"] == 61
    assert ride["act"]["sub"] == {"key": "nx_ride_sub", "route": "181", "t": "11:06", "est": False} and ride["act"]["cur"] == 0
    assert xfer["act"]["phase"] == "xfer" and xfer["act"]["cur"] == 1 and xfer["act"]["n"] == 1  # 같은 정류장 환승 → 510 단계
    assert xfer["act"]["main"]["route"] == "510" and xfer["act"]["main"]["n"] == 5 and xfer["act"]["sub"] is None
    assert ride2["act"]["main"]["n"] == 4 and ride2["act"]["main"]["est"] is True and ride2["act"]["cur"] == 2
    assert arrived["act"]["phase"] == "arrived" and arrived["act"]["cur"] == 3 and arrived["act"]["n"] == -1
    assert over["mode"] == "plan" and over["note"] == "nx_over"                                  # 도착 10분 지남

    b3, walk, wait, ride3, x3, last = out["t3"]
    assert b3["act"]["phase"] == "before" and b3["act"]["sub"] == {"key": "nx_walk_by", "w": 3, "n": 7}
    assert b3["act"]["main"]["n"] == 12 and b3["act"]["n"] == 0                                  # 지도 = 처음 걷기
    assert walk["act"]["phase"] == "walk" and walk["act"]["cur"] == 0 and walk["act"]["sub"] == {"key": "nx_walk_now", "w": 3}
    assert wait["act"]["phase"] == "wait" and wait["act"]["wait"] is True and wait["act"]["cur"] == 1 and wait["act"]["main"]["n"] == 1
    assert ride3["act"]["phase"] == "ride" and ride3["act"]["n"] == 1
    assert x3["act"]["phase"] == "xfer" and x3["act"]["n"] == 2 and x3["act"]["sub"] == {"key": "nx_xfer_walk", "w": 3, "to": "한라병원(서)"}
    assert x3["act"]["main"]["route"] == "282" and x3["act"]["main"]["n"] == 8
    assert last["act"]["phase"] == "walk_last" and last["act"]["main"] == {"key": "nx_to_dest", "n": 5} and last["act"]["n"] == 4

    assert out["tomorrow"]["mode"] == "plan" and out["tomorrow"]["date"] == "2026-12-12" and out["tomorrow"]["note"] is None
    assert out["arrive"]["mode"] == "count"                                                      # 도착 기준도 남은 시간
    assert out["nodate"]["mode"] == "plan" and out["nodate"]["date"] is None
    assert out["midnight"]["act"]["main"]["n"] == 20                                             # 23:50에 본 00:10
    assert out["late"]["mode"] == "plan"  # 날짜가 바뀐 뒤(00:05)에는 어제 날짜 경로라 계획 모양 (날짜 = 서버가 준 날)


def test_next_bar_in_node():
    js = ("const I18N = " + json.dumps({"ko": I18N["ko"]}, ensure_ascii=False) + ";\n"
          "const t = (k, v, L = 'ko') => { let s = I18N.ko[k] ?? k; for (const [a, b] of Object.entries(v || {})) s = s.split('{' + a + '}').join(b); return s; };\n"
          "const esc = (s) => String(s).replace(/[&<>\"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;' })[c]);\n"
          "const COLORS = ['#1d5bd8', '#d6336c', '#0f8a5f'];\n"
          + CLOCK_JS + _src("function nxBar(c, st, L)") + "const O1 = " + json.dumps(OPT1, ensure_ascii=False) + """;
const v = { kind: "main", opts: [], r: { day: { date: "2026-12-11" } } };
const b = (hm) => { const s = goState(v, O1, { date: "2026-12-11", min: toMin(hm) }); return nxBar(s.c, s, "ko"); };
console.log(JSON.stringify({ before: b("09:53"), xfer: b("11:08"), wait: nxBar(tripClock(O1), { mode: "count", act: { cur: 0, wait: true } }, "ko") }));""")
    out = _node(js)
    assert 'aria-label="181번, 환승, 510번, 도착"' in out["before"] and " now" not in out["before"]
    assert 'aria-label="지금 2/4단계: 환승"' in out["xfer"]
    assert out["xfer"].count("nx-seg bus past") == 1 and "nx-seg xfer now" in out["xfer"]
    assert "--c:#1d5bd8" in out["xfer"] and "--c:#d6336c" in out["xfer"]                        # 버스마다 지도 선 색
    assert "nx-seg bus now wait" in out["wait"]                                                  # 아직 안 탄 첫 버스 (점선)


ALERT_JS = ("const ACC_MAX = 100, R_PREV = 150, R_AT = 100, R_LATE = 400, LEFT_BOARD = 100;\n"
            + _src("function distM(a, b)") + _src("function alertPlan(o)") + _src("function alertCheck(plan, fix)") + """
// 북쪽으로 곧게 놓인 정류장 (약 497m 간격). i번 정류장 = [33.5 + i*0.0045, 126.5]
const S = (i) => [33.5 + i * 0.0045, 126.5];
const bus = (b, a, k = 0) => ({ k, route: "R" + k, alight: "S" + a, alightT: "10:00", alightEst: false,
                                 B: S(b), P: S(Math.max(b, a - 1)), A: S(a), nStops: a - b, stage: 0 });
function run(plan, fixes) {
  const ev = [];
  for (const f of fixes) { const r = alertCheck(plan, f); plan = r.plan; ev.push(...r.events); }
  return { ev, stages: plan.map((p) => p.stage), keys: Object.keys(plan[0]).sort() };
}
const walk = (from, to, step = 0.00045) => { const out = []; for (let la = S(from)[0]; la <= S(to)[0] + 1e-9; la += step) out.push({ lat: la, lon: 126.5, acc: 10 }); return out; };
const at = (i, dlat = 0, acc = 10) => ({ lat: S(i)[0] + dlat, lon: 126.5, acc });
""")


def test_alert_check_in_node():
    js = ALERT_JS + """
const out = {};
out.ride = run([bus(0, 4)], walk(0, 4));                                   // 50m 간격으로 탐
out.stand = run([bus(0, 4)], Array.from({ length: 100 }, () => at(0, 0.0002)));  // 탄 곳에 서 있음
out.skipPrev = run([bus(0, 4)], [at(0), at(1), at(4, -0.0027), at(4)]);     // 1정거장 전을 못 잡음 → 내릴 곳 300m 전 late
out.one = run([bus(0, 1)], [at(0), at(0, 0.0011), at(1)]);                  // 한 정거장만 (120m 떠남 → prev)
out.two = run([bus(0, 4, 0), bus(4, 8, 1)], walk(0, 8));                   // 같은 정류장 환승
out.rough = run([bus(0, 4)], [at(3, 0, 150), at(4, 0, 150), { lat: 0, lon: 0 }]);
out.jump = run([bus(0, 4, 0), bus(6, 9, 1)], [at(0), at(6)]);              // 다음 버스 탈 곳에 먼저 옴
out.direct = run([bus(0, 4)], [at(0), at(4)]);                               // 잡자마자 내릴 곳 → prev와 at 차례로
out.prevNear = (() => { const p = [bus(0, 4)]; const r = alertCheck(p, at(3, -0.0012)); return { ev: r.events, same: p[0].stage === 0 }; })();
out.ap = alertPlan({ _legs: [{ kind: "walk_access" }, { kind: "bus", alight: "내릴곳", alight_time: "11:06", alight_est: 1, stops: 3 }],
  _geo: [{ kind: "walk" }, { kind: "bus", route: "181", path: [S(0), S(1), S(2), S(3)], board: [...S(0), "탄곳", "10:05"], alight: [...S(3), "내릴곳", "11:06"] },
         { kind: "bus", route: "x", path: [], board: [null, null, "?"], alight: [...S(5), "?"] }] });
out.apPrev = alertPlan({ _legs: [{ kind: "bus", stops: 4 }], _geo: [{ kind: "bus", route: "1", path: [S(0), S(9)], prev: [...S(3), "P"],
  board: [...S(0), "B"], alight: [...S(4), "A"] }] });
console.log(JSON.stringify(out));"""
    out = _node(js)
    r = out["ride"]
    assert r["ev"] == [{"k": 0, "stage": "prev", "late": False}, {"k": 0, "stage": "at", "late": False}] and r["stages"] == [2]
    assert r["keys"] == ["A", "B", "P", "alight", "alightEst", "alightT", "k", "nStops", "route", "stage"]  # 내 위치는 남지 않음
    assert out["stand"]["ev"] == [] and out["stand"]["stages"] == [0]
    assert out["skipPrev"]["ev"] == [{"k": 0, "stage": "prev", "late": True}, {"k": 0, "stage": "at", "late": False}]
    assert out["one"]["ev"] == [{"k": 0, "stage": "prev", "late": False}, {"k": 0, "stage": "at", "late": False}]
    assert [(e["k"], e["stage"]) for e in out["two"]["ev"]] == [(0, "prev"), (0, "at"), (1, "prev"), (1, "at")]
    assert out["rough"]["ev"] == [] and out["rough"]["stages"] == [0]
    assert out["jump"]["ev"] == [] and out["jump"]["stages"] == [2, 0]
    assert out["direct"]["ev"] == [{"k": 0, "stage": "prev", "late": True}, {"k": 0, "stage": "at", "late": False}]
    assert out["prevNear"]["ev"] == [{"k": 0, "stage": "prev", "late": False}] and out["prevNear"]["same"]  # 받은 자료는 바꾸지 않음
    ap = out["ap"]
    assert len(ap) == 1 and ap[0]["route"] == "181" and ap[0]["alight"] == "내릴곳" and ap[0]["alightEst"] is True
    assert ap[0]["P"] == [33.5 + 2 * 0.0045, 126.5] and ap[0]["nStops"] == 3                     # 옛 답: path 끝에서 둘째 점
    assert out["apPrev"][0]["P"] == [33.5 + 3 * 0.0045, 126.5]                                   # 서버 prev가 먼저


# ---------- 9. 기존 기능 그대로 ----------
def test_existing_contracts_kept():
    assert "function near(a, b, m = 250)" in PAGE                                                # 시험이 따로 떼어 씀
    assert "const top = panel !== \"closed\" ? panelBottom() + 12 : 60" in _src("function fit(points)")
    assert "stepList(o, L, i === sel ? stepOf(rec) : -1, i, v.r)" in _src("function optCards(")
    assert 'for (const el of [$("handle"), $("sheetHead"), $("rvHead")])' in PAGE
    keys = set(re.findall(r'localStorage\.setItem\("(\w+)"', PAGE))
    assert keys == {"busLang", "busSaveHide", "busTour", "busLpHint", "busSession", "busGeo", "busStepHint", "busRecent", "busAlertIntro"}
