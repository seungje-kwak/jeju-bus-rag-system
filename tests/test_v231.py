"""v2.3.1 시험: 휴대폰 첫 사용 경험 (tasks/prd-mobile-ux-v2.3.1.md US-013).

화면 글 사전과 index.html의 정적인 약속을 본다. 답 첫 줄·근거 줄 말 바꾸기·지도에 그릴 것 판정(firstLine,
basisFriendly, mapKind)은 node가 있으면 index.html에서 꺼내 실제로 돌려 본다.
모드 바꾸기·카드 넘기기·말풍선 안내·저장 안내 닫기의 동작은 미리보기 브라우저에서, 진짜 손가락 넘기기는 휴대폰에서 확인한다 (PRD 10장).
Gemini·카카오·Supabase를 부르지 않는다.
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
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
from test_server import client  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
MOBILE_CSS = PAGE[PAGE.index("@media (max-width: 820px)"):PAGE.index("</style>")]
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = {
    "fab_route", "fab_route_title", "fab_gps", "hello_head", "menu", "menu_lang", "menu_tour", "menu_save", "save_close", "save_hide",
    "rv_title", "rv_title_search",  # rv_back·rv_back_title은 v2.3.2에서 ✕(map_close)로 "rv_title_map", "rv_full", "rv_open", "rv_open_walk", "rv_open_map",
    "rv_card_label", "rv_empty", "tour_1", "tour_2", "tour_3", "tour_step", "tour_next", "tour_skip", "tour_done", "meta_pub",
    "meta_when_pub", "lp_hint",
}
TOOL_NAMES = {t["name"] for t in A.TOOLS + A.RT_TOOLS}  # v2.6.1: 실시간 도구도


def test_version():
    assert A.VERSION.startswith("v2.")  # v2.3.2부터 버전마다 바꾸지 않게


# ---------- 사전 글 (6-3) ----------
def test_new_keys_in_every_language():
    keys = NEW_KEYS | {"tool_" + n for n in TOOL_NAMES}
    for lang in LANGS:
        missing = keys - set(I18N[lang])
        assert not missing, (lang, missing)
        for k in keys:  # 자리표시자는 네 언어가 같다
            assert set(re.findall(r"\{(\w+)\}", I18N[lang][k])) == set(re.findall(r"\{(\w+)\}", I18N["ko"][k])), (lang, k)
            assert I18N[lang][k].strip(), (lang, k)
    assert I18N["ko"]["hello_head"] == "어디로 가세요?" and I18N["ko"]["save_hide"] == "다시 보지 않기"
    assert I18N["ko"]["tool_plan_trip"] == "시간표 길찾기"


def test_examples_first_three_differ():
    """FR-13: 휴대폰에 보이는 처음 3개가 ① 길 묻기 ② 노선 시각 ③ 요금·가까운 정류장."""
    for lang in LANGS:
        ex = I18N[lang]["examples"]
        assert len(ex) == 5 and len(set(ex)) == 5, lang
    ko = I18N["ko"]["examples"][:3]
    assert "공항" in ko[0] and "365" in ko[1] and "정류장" in ko[2]
    for lang in ("en", "zh", "ja"):
        assert "365" in I18N[lang]["examples"][1], lang
        assert "365" not in I18N[lang]["examples"][0] and "365" not in I18N[lang]["examples"][2], lang


def test_page_keys_exist():
    used = set(re.findall(r'data-i18n(?:-aria|-title|-ph)?="(\w+)"', PAGE))
    assert not used - set(I18N["ko"]), used - set(I18N["ko"])
    assert {"fab_route", "fab_route_title", "fab_gps", "hello_head", "menu", "menu_lang", "menu_tour", "menu_save", "save_close",
            "save_hide", "map_close", "lp_hint", "tour_skip"} <= used  # v2.3.2: '← 대화' → ✕
    for k in ("rv_open", "rv_open_walk", "rv_open_map", "rv_card_label", "rv_empty", "rv_full", "tour_done", "meta_pub", "meta_when_pub"):
        assert f'"{k}"' in PAGE, k  # 스크립트에서 쓰는 글


# ---------- 화면 틀 (US-001 ~ US-005, US-014, US-015) ----------
def test_page_structure():
    for i in ("btnMenu", "menu", "menuLangs", "menuReset", "menuTour", "menuSave", "routeView", "rvHead", "mapClose", "rvTitle", "rvSum",
              "rvCards", "rvDots", "rvDetail", "fabRoute", "routePanel", "rpMini", "tour", "tourRing", "tourBub", "tourNext", "tourSkip",
              "saveX", "saveHide", "lpHint"):
        assert f'id="{i}"' in PAGE, i
    for old in ('id="langSel"', 'id="btnReset2"', "$(\"langSel\")", "$(\"btnReset2\")"):  # 머리 줄의 언어·↻는 메뉴로 (FR-17)
        assert old not in PAGE, old
    # 길찾기 칸은 지도 영역 밖 (칸을 눌러도 '지도를 만지면 초점 빼기'가 일어나지 않게, FR-42)
    mw = PAGE.index('<section class="mapwrap" id="mapwrap">')
    mw_end = PAGE.index("</section>", mw)
    assert PAGE.index('id="routePanel"') > mw_end
    # 길찾기 버튼은 하단 카드 뒤 (CSS '~' 규칙으로 카드가 열리면 숨김, FR-4)
    assert mw < PAGE.index('id="stopSheet"') < PAGE.index('id="fabRoute"') < mw_end
    assert ".stopsheet:not([hidden]) ~ .fab-route" in MOBILE_CSS
    # 말풍선 안내는 대화상자 (FR-37)
    assert re.search(r'id="tourBub" role="dialog" aria-modal="true"', PAGE)
    # 지도 버튼에 글 (FR-47) → v2.3.2 FR-17·18: 내 위치는 아이콘만, 지도에서 고르기 없음, '← 대화' 없음
    assert 'data-i18n-aria="fab_gps"' in PAGE and "fab-t" not in PAGE and "pick2" not in PAGE and 'id="rvBack"' not in PAGE


def test_mobile_css():
    # 모드: 지도 모드에서는 대화·질문칸을 숨기고 지도 보기를 보인다
    assert '.app[data-view="map"] :is(.sheethead, .peekroute, .msgs, .consent, .epchip, #form) { display: none; }' in MOBILE_CSS
    # 카드 넘기기 (FR-26)
    assert "scroll-snap-type: x mandatory" in MOBILE_CSS and "scroll-snap-align: center" in MOBILE_CSS
    assert "flex: 0 0 calc(100% - 40px)" in MOBILE_CSS
    # 길찾기 칸 높이만큼 지도 위 버튼·안내를 내림 (FR-6)
    assert MOBILE_CSS.count("var(--panel-h, 0px)") >= 3
    assert "max-width: calc(100% - 140px)" in MOBILE_CSS[MOBILE_CSS.index(".linelegend {"):]  # FR-45
    # PC에서는 휴대폰 것들을 숨긴다
    base = PAGE[:PAGE.index("@media (max-width: 820px)")]
    # v2.4.2: 길찾기 버튼·칸·저장 안내 닫기는 PC 규칙(@media min-width: 821px)이 다시 보인다 (test_v242)
    assert ".routeview, .fab-route, .rpanel, .menu, .tour, .hello-head, .save-x, .save-hide, .rv-open, .mapclose, .rp-close, .saveshort-x { display: none; }" in base
    # 누르는 높이 44px (점 표시는 44×28)
    assert ".side button:not(.handle), .side select, .fab, .mapclose { min-height: 44px; }" in MOBILE_CSS
    assert re.search(r"\.rv-dots button \{ width: 44px; min-height: 28px", MOBILE_CSS)


# ---------- 동작 약속 (정적) ----------
def _fn(name, end):
    return PAGE[PAGE.index(name):PAGE.index(end, PAGE.index(name))]


def test_route_search_rules():
    fr = _fn("async function findRoute", "function routeLines")
    # 휴대폰 길찾기는 대화에 넣지 않고 지도 보기에만 (FR-35)
    assert "el = mob ? null : addRec(" in fr and "lastSearch = rec" in fr and 'openRouteView("search", rec)' in fr
    assert "/api/chat" not in fr
    # 내 위치(질문 모드)는 길찾기를 하지 않는다 (FR-15)
    ar = _fn("function autoRoute()", "\n}")
    assert '(isMobile() ? VIEW === "map" : panel !== "closed")' in ar  # v2.4.2 FR-13: PC는 길찾기 칸이 열려 있을 때만
    assert "autoRoute();" in _fn("function setEp(", "\n}") and "autoRoute();" in _fn("function applyWhen(", "\n}")
    # 같은 끝점·시각이면 다시 찾지 않고 지난 결과 (FR-10)
    orp = _fn("function openRoutePanel()", "\n}")
    assert "lastSearch.key === epKey()" in orp and "findRoute()" in orp
    # 출발·도착 칸에 초점이 가도 길찾기 칸 안이면 시트를 올리지 않는다 (FR-8)
    assert 'if (!$("routePanel").contains(inp)) liftSheet();' in PAGE
    # 정류장·주소 카드의 출발/도착은 지도 모드 + 길찾기 칸 (FR-15)
    assert PAGE.count("openRoutePanel(); };") >= 3
    # 새 대화는 마지막 길찾기 결과도 지운다
    assert "lastSearch = null" in _fn("async function resetChat", "\n}")


def test_answer_rules():
    ak = _fn("async function ask(text", '$("form").onsubmit')
    # 지도에 그릴 것이 있으면 지도 먼저 (FR-31)
    assert 'if (isMobile() && mapKind(rec.items)) openRouteView("answer", rec, el);' in ak
    assert 'text: d.answer || ""' in ak and "q: text" in ak
    # 서버로 이어 보내는 답 글은 원래 글 그대로 (근거 줄 말 바꾸기는 화면에서만, FR-40)
    assert "turns.push({ q: text.slice(0, 500), a: d.answer.slice(0, 4000) })" in ak
    ra = _fn("function renderAnswerExtras", "function answerMeta")
    # 공개 모드: 도구 칩 없음 (FR-39), 휴대폰: 카드·칩 대신 버튼 하나 (FR-32)
    assert "rec.tools.length && !PUBLIC" in ra and 'openRouteView("answer", rec, el)' in ra
    am = _fn("function answerMeta", "\n}")
    assert 'if (PUBLIC) return t("meta_pub", { now: rec.now }, L);' in am
    rm = _fn("function routeMeta", "\n}")
    assert '"meta_pub"' in rm and '"meta_when_pub"' in rm
    # 지도 보기 머리 줄도 끌 수 있다 (FR-22)
    assert 'for (const el of [$("handle"), $("sheetHead"), $("rvHead")])' in PAGE


def test_onboarding_and_notice_rules():
    # 말풍선 안내: 한 번만, 저장소 busTour, PC 없음 (FR-36 ~ 38)
    st = _fn("function startTour(force)", "\n}")
    assert "!isMobile()" in st and "tourDone()" in st and 'blurField("tour")' in st
    assert 'localStorage.setItem("busTour", "done")' in PAGE
    assert 'const TOUR = [["form", "tour_1"], ["fabRoute", "tour_2"], ["map", "tour_3"]];' in PAGE
    # 꾹 누르기 안내: 처음 끌 때, 저장소 busLpHint (FR-48)
    assert 'addListener(map, "dragstart", () => { userPanned = true; maybeLpHint(); })' in PAGE
    assert 'localStorage.setItem("busLpHint", "done")' in PAGE and "lpHintMark();" in _fn("function lpFire", "\n}")
    # 저장 안내 닫기·다시 보지 않기 (FR-50): 글은 그대로, 저장소 busSaveHide
    assert 'localStorage.setItem("busSaveHide", "1")' in PAGE and 'localStorage.getItem("busSaveHide") === "1"' in PAGE
    assert ".consent.short:not(.open), .consent.gone:not(.open) { display: none; }" in MOBILE_CSS
    # 서버에 아무것도 보내지 않음: 안내·메뉴 코드에 fetch 없음
    block = PAGE[PAGE.index("/* ⋯ 메뉴 (FR-17, FR-18)"):PAGE.index("let turns = [];")]
    assert "fetch(" not in block


# ---------- 함수 실제로 돌려 보기 (node) ----------
def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def test_answer_text_helpers():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    i18n = {L: {k: v for k, v in I18N[L].items() if k.startswith("tool_")} for L in LANGS}
    js = ("const I18N = " + json.dumps(i18n, ensure_ascii=False) + "; let LANG = 'ko';\n"
          + _src("function t(key, vars, lang)")
          + PAGE[PAGE.index("const BASIS_RE"):PAGE.index("function fmtAnswer")]
          + _src("function firstLine(text, n = 1)")
          + _src("const walkItem = ", ";\n") + _src("function mapKind(items)")
          + _src("function tripView(items)") + _src("function infoLines(items)")
          + """
const geo = { origin: [33.4, 126.5, "A"], destination: [33.3, 126.4, "B"] };
console.log(JSON.stringify({
  first: firstLine("**근거: plan_trip**\\n- 10:05에 181번을 타세요\\n두 번째 줄"),
  first2: firstLine("근거: x\\n\\n첫째\\n둘째\\n셋째", 2),
  basis_ko: basisFriendly("근거: plan_trip, bus_fare (시간표 기준)", "ko"),
  basis_en: basisFriendly("Sources: route_info", "en"),
  keep: basisFriendly("근거: plan_trips", "ko"),
  k_trip: mapKind([{ tool: "plan_trip", result: { _geo: geo, options: [{ leave_at: "10:05" }] } }]),
  k_walk: mapKind([{ tool: "plan_trip", result: { _geo: { ...geo, walk_path: [[1, 2], [3, 4]] }, options: [] } }]),
  k_lines: mapKind([{ tool: "route_info", result: { _geo: { lines: [{ path: [[1, 2], [3, 4]] }] } } }]),
  k_places: mapKind([{ tool: "search_place", result: { places: [{ lat: 1, lon: 2, name: "x" }] } }]),
  k_points: mapKind([{ tool: "station_departures", result: { _geo: { points: [[1, 2, "s"]] } } }]),
  k_none: mapKind([{ tool: "bus_fare", result: { fare: 1 } }, { tool: "search_place", result: { places: [] } }]),
  k_empty: mapKind([]),
}));""")
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=30, encoding="utf-8").stdout)
    assert out["first"] == "10:05에 181번을 타세요"   # 근거 줄·**·글머리 기호를 뺀 첫 글 줄
    assert out["first2"] == "첫째\n둘째"
    assert out["basis_ko"] == "근거: 시간표 길찾기, 요금표 (시간표 기준)"
    assert out["basis_en"] == "Sources: route info"
    assert out["keep"] == "근거: plan_trips"          # 단어 경계: 다른 낱말은 그대로
    assert (out["k_trip"], out["k_walk"], out["k_lines"], out["k_places"], out["k_points"]) == ("trip", "walk", "lines", "points", "points")
    assert out["k_none"] is None and out["k_empty"] is None


def test_tool_regex_covers_every_tool():
    m = re.search(r"const TOOL_RE = /\\b\(([^)]+)\)\\b/g;", PAGE)
    assert m and set(m.group(1).split("|")) == TOOL_NAMES


def test_public_page_serves_new_parts(client):  # noqa: F811
    html = client.get("/").text
    assert 'id="fabRoute"' in html and 'id="routePanel"' in html and 'id="tour"' in html
    assert "다시 보지 않기" in html
