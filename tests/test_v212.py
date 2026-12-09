"""v2.1.2 시험: 모바일 화면 (tasks/prd-mobile-ui-v2.1.2.md US-011).

화면 글 사전과 index.html의 정적인 약속만 확인한다. 시트 끌기·키보드 같은 동작은 브라우저에서 확인한다
(scripts/web.py --demo --public, 미리보기 bus-web-demo). Gemini·카카오·Supabase를 부르지 않는다.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
from test_server import client  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
NEW_KEYS = {"sheet_handle", "lang_label", "save_short", "save_short_more", "map_show", "card_route", "loc_using", "loc_clear"}
MOBILE_CSS = PAGE[PAGE.index("@media (max-width: 820px)"):]


def test_version():
    assert A.VERSION.startswith("v2.")  # 정확한 값은 마지막 버전의 시험(test_v22)이 본다


def test_new_keys_in_every_language():
    for lang in ("ko", "en", "zh", "ja"):
        assert NEW_KEYS <= set(I18N[lang]), lang
        assert "{route}" in I18N[lang]["card_route"] and "{how}" in I18N[lang]["loc_using"]
    assert I18N["ko"]["card_route"].format(route="365") == "365번"
    assert I18N["ko"]["save_short"] == "질문은 연구용으로 저장됩니다"


def test_aria_keys_exist():
    """data-i18n-aria는 test_v211의 키 검사 정규식에 없으므로 여기서 본다."""
    used = set(re.findall(r'data-i18n-aria="(\w+)"', PAGE))
    # v2.2: 위치 칩의 지우기(loc_clear) → 출발·도착 칸의 지우기(ep_clear)
    # v2.3.1: 휴대폰 머리 줄의 ↻(reset)와 언어 고르기는 ⋯ 메뉴(menu)로. 메뉴 안 언어 버튼 묶음이 lang_label
    # v2.3.2: 내 위치 버튼은 아이콘만(이름 fab_gps), 지도에서 고르기 없음, 지도 화면 ✕(map_close)
    assert {"sheet_handle", "lang_label", "ep_clear", "map_show", "menu", "fab_gps", "map_close"} <= used
    assert not used - set(I18N["ko"])


def test_viewport_meta():
    m = re.search(r'<meta name="viewport" content="([^"]+)"', PAGE)
    assert m and "viewport-fit=cover" in m.group(1) and "interactive-widget=resizes-content" in m.group(1)


def test_mobile_rules():
    # 아이폰은 16px보다 작은 입력칸을 누르면 화면을 확대한다
    assert re.search(r"form input, \.rate input \{ font-size: 16px; \}", MOBILE_CSS)
    assert "env(safe-area-inset-bottom)" in MOBILE_CSS
    assert "min-height: 44px" in MOBILE_CSS
    assert 'enterkeyhint="send"' in PAGE
    # 모바일에서도 실시간 아님 안내가 보이는 자리(시트 머리)에 있다
    assert re.search(r'class="sh-rt rtnote"', PAGE)


def test_touch_devices_do_not_refocus_input():
    """답이 온 뒤 입력칸에 다시 초점을 주면 휴대폰은 화면 키보드가 올라와 답을 가린다."""
    assert "if (!TOUCH.matches) $(\"q\").focus()" in PAGE
    assert '$("send").disabled = false; $("q").focus();' not in PAGE  # v2.1.1까지의 조건 없는 초점


def test_public_page_keeps_notice(client):  # noqa: F811
    html = client.get("/").text
    assert "저장됩니다" in html and 'id="saveShort"' in html and 'id="consent"' not in html
