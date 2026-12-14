"""v2.4.2 시험: 답 지도에 길찾기 핀 안 남기기 · PC 길찾기 버튼 · PC 저장 안내 닫기 · 고른 단계의 정류장만 · 환승 단계는 탈 곳만
(tasks/prd-pc-route-save-transfer-v2.4.2.md 7-6).

서버·Gemini·카카오를 부르지 않는다 (서버는 바뀌지 않음). 화면 동작은 미리보기 브라우저에서 확인한다 (PRD 10장).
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

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def _css_block(start):
    """CSS의 @media 블록 하나 (중괄호 짝을 센다)."""
    i = PAGE.index(start)
    depth, j = 0, PAGE.index("{", i)
    for k in range(j, len(PAGE)):
        depth += {"{": 1, "}": -1}.get(PAGE[k], 0)
        if depth == 0:
            return PAGE[i:k + 1]
    raise AssertionError(start)


def test_version():
    assert A.VERSION.startswith("v2.")  # v2.5.1부터 판마다 바뀜 (test_v251.py가 정확한 값)


def test_title_is_bus_rag_system():
    """사용자 요청 (2026-12-10): 제목 '제주 버스 길찾기' → '버스 RAG 시스템' (네 언어)."""
    assert "<title>버스 RAG 시스템</title>" in PAGE and "제주 버스 길찾기" not in PAGE
    assert [I18N[L]["title"] for L in LANGS] == ["버스 RAG 시스템", "Bus RAG System", "公交 RAG 系统", "バス RAG システム"]


def test_i18n_rp_close():
    for L in LANGS:
        assert I18N[L].get("rp_close", "").strip(), L
    assert len({I18N[L]["rp_close"] for L in LANGS}) == 4  # 언어마다 다른 글 (복사해 두지 않음)


# ---------- A. 답 지도의 길찾기 핀 (FR-1 ~ 5) ----------
def test_answer_map_hides_route_pins():
    assert 'const epShown = (side) => { const e = ep[side]; return !!e && (panel !== "closed" || (side === "from" && e.how === "gps")); };' in PAGE
    eps = _src("function drawEps()")
    assert "if (!epShown(side) ||" in eps  # FR-1, FR-2
    assert 'if (epShown("from") && !pts.minLv) pts.push' in _src("function draw(items")  # FR-4
    assert "if (ep.from && !pts.minLv)" not in PAGE
    assert 'if (panel !== "closed") setPanel("closed");' in _src("async function ask(text")  # FR-3
    assert "drawEps();" in _src("function setPanel(st)")  # FR-5


# ---------- B. PC 길찾기 버튼과 칸 (FR-6 ~ 19) ----------
def test_pc_route_panel_code():
    place = _src("function placeEpBar()")
    assert 'insertBefore(bar, $("side")' not in place and "p.prepend(bar)" in place  # FR-6: 왼쪽 칸에 되돌리지 않음
    assert '$("mapwrap").appendChild(p)' in place and 'app.insertBefore(p, $("mapClose"))' in place  # FR-9
    sp = _src("function setPanel(st)")
    assert "if (!isMobile()) st = \"closed\";" not in sp and "app.dataset.panel = st" in sp  # FR-7, FR-8
    op = _src("function openRoutePanel()")
    assert "if (!isMobile()) return;" not in op and "panelFocus()" in op  # FR-8, FR-10
    assert 'panel === "closed" ? "0px"' in _src("function syncPanelH()")  # FR-17: PC도
    assert "function refreshSheet() { syncPanelH(); if (isMobile()) setSheet(SHEET); }" in PAGE
    assert '(isMobile() ? VIEW === "map" : panel !== "closed")' in _src("function autoRoute()")  # FR-13
    assert '$("epChip").onclick = () => openRoutePanel();' in PAGE  # FR-16
    fr = _src("async function findRoute()")
    assert "lastSearch = rec;" in fr and 'setPanel("mini")' in fr  # FR-12, FR-15
    assert 'const top = panel !== "closed" ? panelBottom() + 12 : 60' in _src("function fit(points)")  # FR-19
    assert 'setPanel("closed");' in _src("async function resetChat()")
    # FR-11: ✕·Esc. Esc는 캡처 단계에서, 후보 목록·시각 칸이 열려 있으면 그쪽 먼저
    assert '$("rpClose").onclick = closeRoutePanel;' in PAGE
    esc_ = PAGE[PAGE.index('$("routePanel").addEventListener("keydown"'):][:400]
    assert '!$("epSug").hidden || whenDraft) return;' in esc_ and "}, true);" in esc_
    # PC 칸을 만지는 것은 '지도를 만짐'이 아님 (터치 PC)
    assert '!e.target.closest("#routePanel")) blurField("map")' in PAGE


def test_pc_route_panel_markup_and_css():
    rp = PAGE[PAGE.index('<div class="rpanel" id="routePanel" hidden>'):][:500]
    assert 'id="rpMini"' in rp and 'id="rpClose"' in rp and 'data-i18n-aria="rp_close"' in rp
    pc = _css_block("@media (min-width: 821px)")
    for rule in (".fab-route {", '.app[data-panel="open"] .fab-route, .app[data-panel="mini"] .fab-route { display: none; }',
                 ".rpanel:not([hidden]) {", ".rp-close {", ".epchip:not([hidden]) {",
                 ".stophint { top: calc(12px + var(--panel-h, 0px)); }", ".linelegend { max-width: min(380px, calc(100% - 160px)); }"):
        assert rule in pc, rule
    # 휴대폰 규칙(최대 820px 블록)은 PC 블록과 따로: PC 블록이 휴대폰 블록보다 앞
    assert PAGE.index("@media (min-width: 821px)") < PAGE.index("@media (max-width: 820px)")


# ---------- C. PC 저장 안내 (FR-20 ~ 26) ----------
def test_pc_save_notice():
    pc = _css_block("@media (min-width: 821px)")
    for rule in (".consent.gone:not(.open) { display: none; }", ".save-x {", ".save-hide {", ".consent.hid .save-hide { display: none; }",
                 ".consent.short:not(.open) .saveshort-x {", ".savebtn {"):
        assert rule in pc, rule
    assert 'id="saveShortX"' in PAGE and 'id="btnSave"' in PAGE
    assert PAGE.index('id="btnSave"') < PAGE.index('id="epBar"')  # 머리글 안
    assert '$("btnSave").hidden = !PUBLIC;' in PAGE  # FR-24: 공개용 화면만
    assert '$("btnSave").setAttribute("aria-expanded", String(open));' in _src("function setSaveOpen(open)")
    assert 'classList.add("gone", "hid")' in PAGE.split('localStorage.getItem("busSaveHide") === "1"')[1][:80]  # FR-23
    hide = PAGE[PAGE.index('$("saveHide").onclick'):][:300]
    assert 'localStorage.setItem("busSaveHide", "1")' in hide and 'add("gone", "hid")' in hide and "setSaveOpen(false)" in hide
    assert '$("saveShortX").onclick' in PAGE
    # 휴대폰 규칙은 그대로 (FR-50, v2.3.1)
    mob = _css_block("@media (max-width: 820px)")
    assert ".consent.open .save-hide { display: none; }" in mob
    assert ".consent.short:not(.open), .consent.gone:not(.open) { display: none; }" in mob


def test_storage_keys_unchanged():
    keys = set(re.findall(r'localStorage\.setItem\("(\w+)"', PAGE))
    assert keys - {"busRecent", "busAlertIntro"} == {"busLang", "busSaveHide", "busTour", "busLpHint", "busSession", "busGeo", "busStepHint"}  # v2.5.1: busRecent (최근 곳), v2.5.2: busAlertIntro, v2.6.1: busEstNote


# ---------- D. 고른 단계의 정류장 · 환승 단계 (FR-27 ~ 34) ----------
def test_step_stops_code():
    assert "stepStops = null;" in _src("function clearMap()")  # FR-30
    dr = _src("function draw(items")
    assert "if (sg >= 0) stepStops = [...P.board.map((k) => buses[k].board), ...P.alight.map((k) => buses[k].alight)]" in dr
    assert "!P.xfer && i < buses.length - 1 && near(b.alight, buses[i + 1].board, XFER_JOIN_M)" in dr  # FR-32
    assert "refreshStops();" in dr
    rs = _src("function refreshStops()")
    assert "if (stepStops) shown = shown.filter((x) => stepStops.some((p) => p[2] === x[1] && near([x[2], x[3]], p, 15)));" in rs
    assert rs.index("if (stepStops)") < rs.index("STOP_MAX")


def test_step_parts_and_stop_filter_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = (_src("function near(a, b, m = 250)") + _src("function stepParts(geo, sg)") + """
const W = (n) => ({ kind: "walk", n }), B = (r) => ({ kind: "bus", route: r });
const g5 = [W(0), B("A"), W(2), B("B"), W(4)], g4 = [W(0), B("A"), B("B"), W(3)];
const P = (g, s) => { const p = stepParts(g, s); return [p.board, p.alight, p.start, p.end, p.xfer]; };
// refreshStops의 거르기 식 그대로: 이름이 같고 15m 안
const pick = (stops, list) => list.filter((x) => stops.some((p) => p[2] === x[1] && near([x[2], x[3]], p, 15))).map((x) => x[0]);
const list = [[1, "협재", 33.3940, 126.2397], [2, "협재", 33.3942, 126.2395], [3, "한림", 33.4105, 126.2690], [4, "협재", 33.3955, 126.2420]];
console.log(JSON.stringify({
  all: P(g5, -1), s0: P(g5, 0), s1: P(g5, 1), s2: P(g5, 2), s3: P(g5, 3), s4: P(g5, 4), same1: P(g4, 1), same3: P(g4, 3),
  exact: pick([[33.3942, 126.2395, "협재", "11:31"]], list), near10: pick([[33.39428, 126.2396, "협재", "11:31"]], list),
  otherName: pick([[33.4105, 126.2690, "한림환승정류장", "11:31"]], list), far: pick([[33.3960, 126.2440, "협재", "11:31"]], list),
}));""")
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=30, encoding="utf-8").stdout)
    assert out["all"] == [[0, 1], [0, 1], True, True, False]
    assert out["s0"] == [[0], [], True, False, False]     # 출발 걷기: 첫 탑승
    assert out["s1"] == [[0], [0], False, False, False]   # 버스 A: 탑승·하차
    assert out["s2"] == [[1], [0], False, False, True]    # 환승 걷기: 내린 곳 + 탈 곳 둘 다, 합친 이름표 없이 (FR-32)
    assert out["s3"] == [[1], [1], False, False, False]
    assert out["s4"] == [[], [1], False, True, False]     # 도착 걷기: 마지막 하차
    assert out["same1"] == [[0], [0], False, False, False]  # 같은 정류장 환승(걷기 단계 없음)은 그대로 (FR-34)
    assert out["same3"] == [[], [1], False, True, False]  # 도착 걷기는 환승 아님
    assert out["exact"] == [2] and out["near10"] == [2]   # 길 건너편(같은 이름, 25m)·옆 정류장은 빠짐
    assert out["otherName"] == [] and out["far"] == []
