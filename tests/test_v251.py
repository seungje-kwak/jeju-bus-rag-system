"""v2.5.1 시험: 기다림 말풍선·취소·다시 보내기 · 경로 카드 꼬리표·'N분 뒤 출발' · 단계 줄 그림 · 최근·자주 가는 곳 · 검색 후보 순서
(tasks/prd-ux-wait-cards-steps-places-v2.5.1.md 7-7).

Gemini·카카오를 부르지 않는다. 화면 동작은 미리보기 브라우저에서 확인한다 (PRD 10장).
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent as A  # noqa: E402
import webapi as WA  # noqa: E402

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = ["typing_slow", "typing_long", "typing_sec", "wait_cancel", "wait_cancelled", "wait_timeout", "retry",
            "tag_fast", "tag_late_leave", "tag_no_xfer", "tag_few_xfer", "tag_cheap",
            "leave_soon", "leave_in", "leave_in_h", "leave_past", "time_est", "est_note",
            "tl_board", "tl_alight", "tl_toward", "tl_next", "tl_stops", "tl_walk", "tl_to_stop", "tl_xfer_walk", "tl_to_dest",
            "tl_wait", "tl_wait_only", "recent_head", "recent_clear", "fav_head",
            "fav_airport", "fav_jeju_term", "fav_sgp_term", "fav_port", "stop_alight_only"]


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def _node(js):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    # v2.5.2: 글은 표준 입력으로 (페이지 함수가 늘어 Windows 명령 줄 길이를 넘음)
    return json.loads(subprocess.run([node], input=js, capture_output=True, text=True, check=True, timeout=30,
                                     encoding="utf-8").stdout)


def test_version():
    assert A.VERSION.startswith("v2.")  # v2.5.2부터 정확한 값은 test_v252.py


# ---------- 화면 글 (6-3) ----------
def test_i18n_new_keys_in_all_languages():
    for k in NEW_KEYS:
        ph = set(re.findall(r"\{(\w+)\}", I18N["ko"][k]))
        for L in LANGS:
            v = I18N[L].get(k, "")
            assert v.strip(), (L, k)
            assert set(re.findall(r"\{(\w+)\}", v)) == ph, (L, k)  # 자리표시자가 네 언어에서 같음
    # 화면이 끊은 것(취소·시간 초과)은 서버 오류 코드(err_*)와 섞지 않는다 (test_v22·test_v211의 err_ 검사)
    assert not any(k.startswith("err_") for k in NEW_KEYS)
    # 점이 움직이므로 '…'는 뺐다
    assert all(not I18N[L]["typing"].endswith("…") for L in LANGS)
    # 자주 가는 곳은 언어마다 다른 글 (한국어 복사가 아님)
    assert all(len({I18N[L][k] for L in LANGS}) >= 3 for k in ("fav_airport", "fav_jeju_term", "fav_sgp_term", "fav_port"))


def test_page_uses_only_known_keys():
    """화면 코드의 t("…") 키가 사전에 모두 있다."""
    keys = set(re.findall(r'\bt\("([a-z_0-9]+)"\s*[,)]', PAGE))  # "err_" + code 같은 앞부분은 빼고
    missing = sorted(k for k in keys if k not in I18N["ko"])
    assert not missing, missing


# ---------- A. 기다림 말풍선 (FR-1 ~ 8) ----------
def test_wait_bubble_code():
    w = _src("function waitBubble(ac)")
    assert 'role", "status"' in w and 'aria-live", "polite"' in w
    assert '"typing_long" : s >= WAIT_SLOW ? "typing_slow" : "typing"' in w
    assert 'class="wt-sec" aria-hidden="true"' in w and "ac.abort()" in w
    assert "const WAIT_SLOW = 10, WAIT_LONG = 25, WAIT_MAX = 90;" in PAGE
    a = _src("async function ask(text, { again = false } = {})")
    assert 'if (!again) addMsg("me", esc(text));' in a
    assert "signal: ac.signal" in a and "new AbortController()" in a
    assert 'wait.timedOut ? "timeout" : ac.signal.aborted ? "cancelled" : null' in a
    assert "turns.push" in a and a.index("turns.push") > a.index("wait.stop()")  # 취소한 질문은 대화(turns)에 넣지 않음
    # 다시 보내기: 서버 오류 중 busy·failed만 (한도·빈 질문·지난 시각 등은 다시 보내도 같음)
    assert 'const RETRY_CODES = new Set(["busy", "failed"]);' in PAGE
    r = _src("function renderError(el, rec, L = LANG)")
    assert "ask(rec.q, { again: true })" in r and "MSGS.delete(el); el.remove();" in r


# ---------- B. 꼬리표 · N분 뒤 출발 (FR-9 ~ 14) ----------
def test_tags_and_leave_in_node():
    js = ("let NOW = { date: '2026-12-11', min: 593 }; const seoulNow = () => NOW;\n"
          "const toMin = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m; };\n"
          + _src("function bestIdx(vals)") + _src("function optTags(v)")
          + "const LEAVE_MAX = 180, LEAVE_PAST = 10;\n" + _src("function leaveCalc(date, leave)") + _src("function leaveOf(o, v)") + """
const O = (leave, total, tr, won, extra = {}) => ({ leave_at: leave, total_min: total, transfers: tr, fare: { _card_won: { "일반": won } }, ...extra });
const main = (opts, mode = "depart") => ({ kind: "main", opts, r: { mode, day: { date: "2026-12-11" } } });
// 데모 질문 (PRD 7-7 S6): 10:05→89분 2800원, 10:08→88분 4500원, 10:10→102분 1150원, 모두 환승 1
const demo = main([O("10:05", 89, 1, 2800), O("10:08", 88, 1, 4500), O("10:10", 102, 1, 1150)]);
const out = {
  demo: optTags(demo),
  tie: optTags(main([O("10:00", 60, 0, 1150), O("10:05", 50, 1, 1150)])),
  noFare: optTags(main([O("10:00", 60, 1, 1150), O("10:05", 70, 0, null)])),
  arrive: optTags(main([O("09:00", 60, 1, 1150), O("09:20", 40, 1, 1150, { late_min: 5 }), O("09:10", 45, 2, 1150)], "arrive")),
  one: optTags(main([O("10:00", 60, 0, 1150)])),
  late: optTags({ ...demo, kind: "late" }),
  midnight: optTags(main([O("23:50", 30, 0, 1150), O("00:05", 10, 0, 1150)])),
  lv: [leaveCalc("2026-12-11", "10:05"), leaveCalc("2026-12-11", "09:53"), leaveCalc("2026-12-11", "12:00"),
       leaveCalc("2026-12-11", "13:30"), leaveCalc("2026-12-11", "09:45"), leaveCalc("2026-12-11", "09:30"), leaveCalc("2026-12-12", "10:05")],
  of: [!!leaveOf(demo.opts[0], demo), !!leaveOf(demo.opts[0], main(demo.opts, "arrive")), !!leaveOf(demo.opts[0], { ...demo, kind: "next" })],
};
NOW = { date: "2026-12-11", min: 1430 };
out.wrap = leaveCalc("2026-12-11", "00:10");
console.log(JSON.stringify(out));""")
    out = _node(js)
    assert out["demo"] == [["tag_fast"], [], ["tag_cheap"]]          # 환승이 모두 같으면 환승 꼬리표 없음
    assert out["tie"] == [["tag_no_xfer"], ["tag_fast"]]             # 요금이 모두 같으면 '가장 쌈' 없음
    assert out["noFare"] == [["tag_fast"], ["tag_no_xfer"]]          # 요금 모르는 카드가 있으면 '가장 쌈' 없음
    assert out["arrive"] == [["tag_few_xfer"], ["tag_few_xfer"], ["tag_late_leave"]]  # 늦는 경로(09:20)는 '가장 늦게 출발'이 아님
    assert out["one"] == [[]] and out["late"] == [[], [], []]
    assert out["midnight"] == [[], ["tag_fast"]]                      # 자정 넘김: 23:50+30분보다 00:05+10분이 먼저
    lv = out["lv"]
    assert lv[0] == {"key": "leave_in", "vars": {"n": 12}}            # 09:53 → 10:05
    assert lv[1] == {"key": "leave_soon"}
    assert lv[2] == {"key": "leave_in_h", "vars": {"h": 2, "m": 7}}
    assert lv[3] is None                                               # 3시간 넘음
    assert lv[4] == {"key": "leave_past", "warn": True} and lv[5] is None and lv[6] is None  # 8분 지남 / 23분 지남 / 내일
    assert out["of"] == [True, False, False]                         # 도착 기준·다음 날 경로는 'N분 뒤' 없음
    assert out["wrap"] == {"key": "leave_in", "vars": {"n": 20}}       # 23:50에 본 00:10


def test_tags_on_both_cards_and_aria():
    top = _src("function cardTop(rec, v, i, L)")                      # v2.6.1: 두 화면이 같은 함수로 카드 윗부분을 만든다
    assert "leaveOf(o, v)" in top and "tagRow(v.tags[i], lv, L)" in top and "v.tags[i].map((k) => t(k, null, L))" in top
    rv = _src("function renderRouteView(L = LANG)")
    assert "cardTop(rec, v, i, L)" in _src("function optCards(") and "cardTop(rec, v, i, L)" in rv
    assert 't("rv_card_label", { i: i + 1, n }, L) + ", " + h.text' in rv  # FR-11
    assert "tagRow" not in _src("function setPeekRoute(o, L)")       # 접힌 시트 한 줄에는 없음
    assert "setInterval(() => { if (!document.hidden) { paintLeaveIn(); paintGo(); liveTick(); } }, 30000);" in PAGE  # v2.5.2: '다음 할 일', v2.6.1: 실시간도 같은 타이머


# ---------- C. 단계 줄 그림 (FR-15 ~ 25) ----------
def test_timeline_in_node():
    js = ("const LANG = 'ko'; const I18N = " + json.dumps({"ko": I18N["ko"], "en": I18N["en"]}, ensure_ascii=False) + ";\n"
          "const t = (k, v, L = 'ko') => { let s = (I18N[L] || I18N.ko)[k] ?? k; for (const [a, b] of Object.entries(v || {})) s = s.split('{' + a + '}').join(b); return s; };\n"
          "const esc = (s) => String(s).replace(/[&<>\"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;' })[c]);\n"
          "const toMin = (s) => { const [h, m] = s.split(':').map(Number); return h * 60 + m; };\n"
          "const nmShort = (k) => k || '', nmDir = nmShort, nmFull = nmShort; const COLORS = ['#1d5bd8', '#d6336c', '#0f8a5f'], WALK = '#6b7486';\n"
          "const STEP_ICON = '<svg></svg>'; const stepHintOn = () => false; const stepsFor = (o) => o.steps;\n"
          "const stepGeo = (o, n) => (o._legs[n].g ? n : -1);\n"
          + _src("function stepList(o, L, cur = -1, i = 0, r = null)") + """
const o = { leave_at: "10:05", arrive_at: "11:34", steps: ["s0", "s1", "s2", "s3", "s4"], _legs: [
  { kind: "walk_access", min: 4, m: 280, to: "제주대학교병원", g: 1 },
  { kind: "bus", route: "360", board: "제주대학교병원", board_time: "10:09", alight: "한라병원", alight_time: "10:40", alight_est: 1,
    next: "아라초등학교", last: "제주국제공항", stops: 18, g: 1 },
  { kind: "walk_transfer", min: 3, m: 218, from: "한라병원", to: "한라병원(서)", g: 1 },
  { kind: "bus", route: "455", board: "한라병원(서)", board_time: "10:50", alight: "제주국제공항", alight_time: "11:25", next: "x", last: "y", stops: 9, g: 1 },
  { kind: "walk_egress", min: 9, m: 509, est: 1 },
] };
const r = { origin: { label: "제대병원" }, destination: { label: "제주국제공항" } };
const h = stepList(o, "ko", 1, 0, r);
const same = stepList({ ...o, _legs: [o._legs[1], { ...o._legs[3], board: "한라병원" }] }, "ko", -1, 2, r);
const old = stepList({ steps: ["옛 문장"], _legs: [] }, "ko");
console.log(JSON.stringify({ h, same, old }));""")
    js = js.replace("function stepList(o, L, cur = -1, i = 0, r = null)",
                    "function stepListText(o) { return '<ol class=\"steps\">' + o.steps.join('') + '</ol>'; }\nfunction stepList(o, L, cur = -1, i = 0, r = null)", 1)
    out = _node(js)
    h = out["h"]
    assert h.count('class="stp tl-row') == 4                       # g가 없는 도착 걷기는 버튼이 아님 (FR-21)
    assert 'data-n="1" aria-pressed="true"' in h and 'aria-label="s1 · ' in h  # 고른 단계, 읽는 글 = 단계 문장 (FR-23)
    assert "약 10:40" in h and "10:09" in h and "est_note" not in h and "시간표에 그 정류장 시각이 없어" in h  # FR-22
    assert "360번" in h and "제주국제공항 방면" in h and "다음 정류장 아라초등학교 · 18개 정류장 · 31분" in h
    assert "걷기 4분 (280m) → 제주대학교병원 정류장" in h
    assert "환승 · 한라병원 → 한라병원(서)" in h and "7분 기다림" in h  # 10:40 하차 → 3분 걷기 → 10:50 탑승
    assert "걷기 약 9분 (509m) → 목적지" in h
    assert h.index("출발</b> · 제대병원") < h.index("도착</b> · 제주국제공항")
    assert "--c:#1d5bd8" in h and "--c:#d6336c" in h                 # 버스마다 지도 선 색
    assert "환승 · 10분 기다림" in out["same"]                        # 같은 정류장 갈아타기: 두 버스 사이 기다림 줄 (FR-19)
    assert out["old"] == '<ol class="steps">옛 문장</ol>'              # _legs 없는 옛 답은 글 목록


def test_timeline_wiring():
    assert "stepList(o, L, stepOf(rec), sel, v.r)" in _src("function renderRvDetail(")
    assert "stepList(o, L, i === sel ? stepOf(rec) : -1, i, v.r)" in _src("function optCards(")
    assert 'querySelectorAll("ol.steps, ol.tl")' in _src("function paintSteps(rec)")
    assert "ol.tl" in PAGE and ".tl-m.walk::before" in PAGE


# ---------- D. 최근·자주 가는 곳 (FR-26 ~ 33) ----------
def test_storage_keys():
    keys = set(re.findall(r'localStorage\.setItem\("(\w+)"', PAGE))
    assert keys - {"busAlertIntro"} == {"busLang", "busSaveHide", "busTour", "busLpHint", "busSession", "busGeo", "busStepHint", "busRecent"}  # v2.5.2: busAlertIntro, v2.6.1: busEstNote
    assert not re.search(r"localStorage\.setItem\([^\"]", PAGE)  # 키는 모두 글 그대로 (위 목록에서 빠지지 않게)


def test_recent_in_node():
    js = ("const store = {}; const localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };\n"
          "const XNAMES = new Map();\n" + _src("function near(a, b, m = 250)")
          + PAGE[PAGE.index("const RECENT_MAX"):PAGE.index("let pickItems")] + """
const S = (label, lat, how = "stop", extra = {}) => ({ label, lat, lon: 126.5, how, ...extra });
saveRecent(S("A", 33.5, "stop", { stations: ["405000001"], pick: "recent", _addr: {} }));
saveRecent(S("내 위치", 33.5, "gps")); saveRecent(S("주소", 33.5, "map"));
saveRecent(S("B", 33.5, "search")); saveRecent(S("A", 33.5002)); // 같은 곳(이름 같고 22m) → 하나로 맨 앞
saveRecent(S("A", 33.51));          // 이름은 같지만 1km → 다른 곳
for (const n of ["C", "D", "E", "F"]) saveRecent(S(n, 33.4));
const after = loadRecent();
store.busRecent = "{bad json"; const bad = loadRecent();
store.busRecent = JSON.stringify([{ label: "X", lat: "33", lon: 126, how: "stop" }, { label: "Y", lat: 33, lon: 126, how: "map" }, { label: "Z", lat: 33, lon: 126, how: "search" }]);
const shape = loadRecent();
console.log(JSON.stringify({ after, bad, shape, raw: JSON.parse(JSON.stringify(after[0])) }));""")
    out = _node(js)
    assert [x["label"] for x in out["after"]] == ["F", "E", "D", "C", "A"]  # 5개까지, 새것이 앞
    assert all(x["how"] in ("stop", "search") for x in out["after"])          # gps·map은 저장하지 않음
    first_a = [x for x in out["after"] if x["label"] == "A"]
    assert len(first_a) == 1 and first_a[0]["lat"] == 33.51
    assert set(out["raw"]) <= {"label", "lat", "lon", "how", "stations", "at", "names"}  # pick·_addr는 저장하지 않음
    assert out["bad"] == [] and [x["label"] for x in out["shape"]] == ["Z"]


def test_recent_wiring():
    c = _src("function chooseSug(side, it)")
    assert 'pick: "recent"' in c and 'pick: "fav"' in c and "saveRecent(e);" in c and 'it.kind === "gps") { geoLocate(); return; }' in c
    assert PAGE.count("saveRecent(e); setEp(") == 2                     # 정류장 카드 '여기서 출발/도착'
    assert "saveRecent" not in _src("function geoLocate(")                # 내 위치는 저장하지 않음
    assert "if (q.length < 2) { renderPicks(side); return; }" in PAGE
    # PC: 길찾기 칸을 열며 옮긴 초점에는 목록을 띄우지 않음 (도착 칸을 가림). 칸을 누르면 뜸
    pf = _src("function panelFocus()")
    q0 = pf.index("epQuiet = true;")
    assert q0 < pf.index(".focus();", q0) < pf.index("epQuiet = false;")  # 칸 초점(줄임 칸 초점 rpMini 뒤)
    assert "if (!epQuiet && picksFit(side)) renderPicks(side);" in PAGE
    assert 'inp.addEventListener("click", () => {' in PAGE
    assert "...(e.pick ? { pick: e.pick } : {})" in PAGE                 # 길찾기 요청에만 (FR-32)
    assert "pick" not in _src("async function ask(text")
    kd = PAGE[PAGE.index('inp.addEventListener("keydown"'):][:300]
    assert "chooseSug(side, sugItems[0])" in kd                           # Enter는 검색 후보만 (목록 항목은 pickItems)
    favs = re.findall(r'\{ key: "(fav_\w+)", icon: "[^"]+", label: "([^"]+)", lat: ([\d.]+), lon: ([\d.]+) \}', PAGE)
    assert [f[0] for f in favs] == ["fav_airport", "fav_jeju_term", "fav_sgp_term", "fav_port"]
    assert all(33.1 < float(f[2]) < 33.6 and 126.1 < float(f[3]) < 127.0 for f in favs)


def test_endpoint_pick_whitelist():
    base = {"lat": 33.5, "lon": 126.5, "label": "제주국제공항", "how": "search", "stations": []}
    assert WA.endpoint(base)["pick"] is None
    assert WA.endpoint({**base, "pick": "recent"})["pick"] == "recent"
    assert WA.endpoint({**base, "pick": "fav"})["pick"] == "fav"
    assert WA.endpoint({**base, "pick": "evil<script>"})["pick"] is None
    assert WA.endpoint({**base, "pick": {"x": 1}})["pick"] is None
    o, d = WA.endpoint({**base, "pick": "fav"}), WA.endpoint({**base, "how": "gps", "label": ""})
    ev = WA.route_event(o, d, None, "ko")
    assert ev["from"] == {"how": "search", "name": "제주국제공항", "stations": 0, "pick": "fav"}
    assert ev["to"] == {"how": "gps", "name": None, "stations": 0}      # pick 없으면 지금 모양 그대로


def test_route_does_not_pass_pick_to_planner():
    seen = []

    class DB:
        import datetime as _dt
        now = _dt.datetime(2026, 12, 11, 9, 53)

        def plan_trip(self, o, d, **kw):
            seen.append((o, d))
            return {"options": []}

    body = {"origin": {"lat": 33.5, "lon": 126.5, "label": "A", "how": "stop", "stations": [], "pick": "recent"},
            "destination": {"lat": 33.25, "lon": 126.5, "label": "B", "how": "search", "pick": "fav"}}
    out, o, d = WA.route(DB(), body)
    assert o["pick"] == "recent" and d["pick"] == "fav"                   # 기록용으로는 남고
    assert all("pick" not in x for x in seen[0])                           # plan_trip에는 안 감


# ---------- E. 검색 후보 순서 (FR-34 ~ 36) ----------
def test_search_order_in_node():
    js = (PAGE[PAGE.index("const baseName = (s) =>"):PAGE.index("function renderSug(side, d, err)")] + """
const St = (name, score = 1) => ({ kind: "stop", x: { name, score } }), Pl = (name, score = 0.8) => ({ kind: "place", x: { name, score } });
const names = (a) => a.map((it) => it.kind[0] + ":" + it.x.name);
console.log(JSON.stringify({
  base: ["제주국제공항(600번)", "제주국제공항6(노형,연동)", "서귀포버스터미널(가상정류소)", "제주항 연안여객터미널", "한라병원"].map(baseName),
  airport: names(sugOrder("to", [St("제주국제공항(600번)"), St("제주국제공항1"), St("제주국제공항6(노형,연동)")], [Pl("제주국제공항"), Pl("제주국제공항 국내선")])),
  hall: names(sugOrder("to", [St("제주시청(광양방면)"), St("제주시청(아라방면)")], [Pl("제주시청 별관")])),
  placeFirst: names(sugOrder("to", [St("공항", 0.5)], [Pl("제주국제공항", 0.9)])),
  dropFrom: names(sugOrder("from", [St("서귀포버스터미널(하차전용)"), St("서귀포버스터미널")], [Pl("서귀포시외버스터미널")])),
  dropTo: names(sugOrder("to", [St("서귀포버스터미널(하차전용)"), St("서귀포버스터미널")], [Pl("서귀포시외버스터미널")])),
}));""")
    out = _node(js)
    assert out["base"] == ["제주국제공항", "제주국제공항", "서귀포버스터미널", "제주항연안여객터미널", "한라병원"]
    assert out["airport"] == ["p:제주국제공항", "s:제주국제공항(600번)", "s:제주국제공항1", "s:제주국제공항6(노형,연동)", "p:제주국제공항 국내선"]
    assert out["hall"] == ["s:제주시청(광양방면)", "s:제주시청(아라방면)", "p:제주시청 별관"]   # 같은 바탕 이름 장소 없음 → 그대로
    assert out["placeFirst"] == ["p:제주국제공항", "s:공항"]
    assert out["dropFrom"] == ["s:서귀포버스터미널", "p:서귀포시외버스터미널", "s:서귀포버스터미널(하차전용)"]
    assert out["dropTo"] == ["s:서귀포버스터미널(하차전용)", "s:서귀포버스터미널", "p:서귀포시외버스터미널"]
    assert "stop_alight_only" in _src("function renderSug(side, d, err)")
