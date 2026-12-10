"""v2.2.3 시험: 지도 이름표·노선 선 겹침, 휴대폰 키보드 (tasks/prd-map-overlap-keyboard-v2.2.3.md US-012).

노선 선에 더한 값(from, n), 예시 답 모드의 노선 정보, 화면 글 사전, index.html의 정적인 약속을 본다.
키보드 판정 함수(kbStep)는 node가 있으면 index.html에서 꺼내 실제로 돌려 본다.
이름표 자리·칩·범례·초점 빼기의 동작은 미리보기 브라우저에서, 진짜 화면 키보드는 휴대폰에서 확인한다 (PRD 10장).
Gemini·카카오·Supabase를 부르지 않는다.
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

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = {"map_transfer", "map_transfer_walk", "map_transfer_stops", "map_line_from", "map_line_chip", "line_stops",
            "legend_more", "legend_label"}


@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=datetime(2026, 12, 8, 13, 0))  # 화요일(평일)


def test_version():
    assert A.VERSION.startswith("v2.")  # 정확한 값은 마지막 버전의 시험(test_v231)이 본다


# ---------- 사전 글 (FR-21) ----------
def test_new_keys_in_every_language():
    for lang in LANGS:
        missing = NEW_KEYS - set(I18N[lang])
        assert not missing, (lang, missing)


def test_new_keys_same_placeholders():
    for k in NEW_KEYS:
        want = set(re.findall(r"\{(\w+)\}", I18N["ko"][k]))
        for lang in LANGS:
            assert set(re.findall(r"\{(\w+)\}", I18N[lang][k])) == want, (lang, k)


# ---------- 노선 선의 출발 정류장 이름·정류장 수 (US-004, FR-12) ----------
def test_route_lines_have_from_and_n(db):
    lines = db.route_info("202")["_geo"]["lines"]
    assert 2 <= len(lines) <= 4
    for ln in lines:
        assert {"route", "to", "from", "n", "path"} <= set(ln)
        assert ln["from"] and isinstance(ln["from"], str)
        assert ln["n"] == len(ln["path"]) >= 2
    assert len({(ln["from"], ln["to"]) for ln in lines}) == len(lines), "칩 글이 모두 달라야 고를 수 있다"


def test_route_lines_stay_out_of_llm(db):
    res = db.route_info("281")
    assert "_geo" in res  # 지도용 좌표·이름은 '_geo' 안에만 → agent.strip_private가 LLM에 보내기 전에 뺀다
    sent = json.dumps(A.strip_private(res), ensure_ascii=False)
    assert "_geo" not in sent and '"path"' not in sent


# ---------- 예시 답 모드의 노선 정보 (FR-13) ----------
def test_demo_route_reply():
    if not (ROOT / "scripts" / "web.py").exists():
        pytest.skip("로컬 서버 scripts/web.py 없음 (저장소에는 올리지 않는 파일)")
    import web
    d = web.demo_reply("t", "202번 노선 알려줘", "ko")
    assert [x["tool"] for x in d["map"]] == ["route_info"]
    lines = d["map"][0]["result"]["_geo"]["lines"]
    assert len(lines) >= 2 and all(ln["from"] and ln["n"] for ln in lines)
    assert "202번" in d["answer"] and d["usage"]["llm_calls"] == 0
    assert web.demo_reply("t", "711-1번 첫차", "ko")["map"][0]["args"]["route"] == "711-1"
    assert web.demo_reply("t", "제주대 가는 법", "ko")["map"][0]["tool"] == "plan_trip"  # 노선 번호가 없으면 경로


# ---------- 화면: 환승·이름표 (US-002, US-003) ----------
def test_transfer_join_and_placement_rules():
    assert re.search(r"const XFER_JOIN_M = 200;", PAGE)
    assert "function placeLabels()" in PAGE and "function xferLabel(" in PAGE
    assert re.search(r'kakao\.maps\.event\.addListener\(map, "idle", schedulePlace\)', PAGE)
    for k in ("n", "e", "w", "s", "ne", "nw", "se", "sw"):
        assert f".pin.at-{k} .lbl" in PAGE, k
    assert re.search(r"\.pin\.mini \.lbl \{ display: none; \}", PAGE)
    # 첫 줄만(short) 규칙은 환승 둘째 줄 규칙보다 뒤에 있어야 이긴다
    assert PAGE.index(".pin.short .lbl br") > PAGE.index(".pin.xfer .lbl small")


# ---------- 화면: 노선 선 (US-005 ~ US-007) ----------
def test_route_line_rules():
    m = re.search(r"const LINE_COLORS = (\[[^\]]+\]);", PAGE)
    assert m and len(json.loads(m.group(1))) == 4
    assert "function infoLines(" in PAGE and PAGE.count("function routeLines(") == 1  # 경로 카드의 routeLines와 이름이 겹치지 않게
    assert "lineChips(rec, ax, L)" in PAGE
    # 범례는 하단 카드(#stopSheet) 뒤에 있어야 '하단 카드가 열리면 숨김' CSS가 듣는다
    assert PAGE.index('id="stopSheet"') < PAGE.index('id="lineLegend"')
    assert ".stopsheet:not([hidden]) ~ .linelegend { display: none; }" in PAGE


# ---------- 화면: 키보드 (US-008 ~ US-011) ----------
def test_keyboard_rules():
    # 지도 영역은 잡기 단계에서 듣고, 마우스는 그대로
    # v2.4.2: PC 길찾기 칸은 지도 영역 안이라 칸을 만지는 것은 빼고 (tasks/prd-pc-route-save-transfer-v2.4.2.md 4-2)
    assert re.search(r'\$\("mapwrap"\)\.addEventListener\("pointerdown", \(e\) => \{ if \(e\.pointerType !== "mouse" && !e\.target\.closest\("#routePanel"\)\) blurField\("map"\); \}, true\);', PAGE)
    assert 'if (r.closed) blurField("kb")' in PAGE
    assert 'blurField("drag")' in PAGE
    assert re.search(r"lift = null;\s+// 질문을 보내면 시트는 반", PAGE)
    # 진단 표시는 주소에 kbdebug=1이 있을 때만 만든다
    assert 'id="kbDebug"' not in PAGE and "/[?&]kbdebug=1(?:&|$)/.test(location.search)" in PAGE
    assert re.search(r"\.kbdebug \{[^}]*pointer-events: none;", PAGE)


def test_touch_devices_never_focus_input():
    # 프로그램이 질문칸에 초점을 주는 곳은 모두 '터치가 아닐 때만' (v2.1.2 약속, v2.2.3 FR 7-5)
    calls = re.findall(r"[^\n]*\$\(\"q\"\)\.focus\(\)[^\n]*", PAGE)
    assert calls
    for c in calls:
        assert "!TOUCH.matches" in c, c


def _kbstep_src():
    m = re.search(r"function kbStep\(st, width, height\) \{.*?\n\}", PAGE, re.S)
    assert m, "kbStep 없음"
    return m.group(0)


def test_kbstep_logic():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = _kbstep_src() + """
const run = (seq) => { let st = null; return seq.map(([w, h]) => { const r = kbStep(st, w, h); st = r.st; return r.closed ? "C" : st.open ? "o" : "-"; }).join(""); };
console.log(JSON.stringify({
  open_close: run([[390, 844], [390, 500], [390, 844]]),
  toolbar: run([[390, 844], [390, 790], [390, 844]]),
  rotate_open: run([[390, 844], [390, 500], [844, 390], [844, 390]]),
  small_screen: run([[360, 640], [360, 420], [360, 640]]),
  twice: run([[390, 844], [390, 480], [390, 844], [390, 470], [390, 844]]),
}));"""
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=30).stdout)
    assert out["open_close"] == "-oC"   # 키보드가 내려가는 순간에만 '닫힘'
    assert out["toolbar"] == "---"      # 도구 막대(54px)는 키보드가 아님
    assert out["rotate_open"] == "-o--"  # 돌리면 새로 잼: 초점을 빼지 않음
    assert out["small_screen"] == "-oC"
    assert out["twice"] == "-oC" + "oC"
