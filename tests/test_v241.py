"""v2.4.1 시험: 처음 들어올 때 내 위치 잡기 · 경로 단계를 누르면 지도에서 보기
(tasks/prd-location-steps-v2.4.1.md 7-5).

Gemini·Supabase를 부르지 않는다 (카카오는 test_v22의 가짜). 위치 묻기·단계 누르기의 실제 동작은 미리보기 브라우저에서,
휴대폰은 사용자가 https 주소에서 확인한다 (PRD 10장).
"""

import json
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
import busdb  # noqa: E402
import webapi as WA  # noqa: E402
from test_server import client  # noqa: E402,F401 — pytest 준비물
from test_v22 import AIRPORT, CITY_HALL, api, airport_stop  # noqa: E402,F401

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = {"geo_ask_title", "geo_ask_body", "geo_ask_note", "geo_ask_yes", "geo_ask_no", "geo_outside", "geo_rough",
            "geo_denied", "geo_insecure", "step_hint", "step_show"}
NOW = datetime(2026, 12, 10, 13, 55)  # 목요일
DAY = (NOW + timedelta(days=1)).strftime("%Y-%m-%d")


def test_version():
    assert A.VERSION.startswith("v2.")


# ---------- 1. 서버: 단계마다 지도 그림 번호 g (FR-19 ~ 21) ----------
@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=NOW)


def _all_options(r: dict) -> list[dict]:
    return (list(r.get("options") or []) + ([r["late_option"]] if r.get("late_option") else [])
            + list(((r.get("no_route") or {}).get("next_day") or {}).get("options") or []))


def _check_g(o: dict):
    """steps·_legs는 1:1, _legs[n].g는 _geo 번호(커지는 차례), 버스 ↔ bus, 걷기 ↔ walk."""
    assert len(o["steps"]) == len(o["_legs"])
    gs = [x["g"] for x in o["_legs"]]
    assert gs == sorted(set(gs)), gs
    for x in o["_legs"]:
        g = o["_geo"][x["g"]]
        assert (g["kind"] == "bus") == (x["kind"] == "bus"), (x, g["kind"])
        if x["kind"] == "bus":
            assert g["route"] == x["route"] and g["board"][2] == x["board"] and g["alight"][2] == x["alight"]
    # 화면이 쓰는 버스 차례(색)와 같은지: _legs의 k번째 버스 = _geo의 k번째 버스
    assert [x["route"] for x in o["_legs"] if x["kind"] == "bus"] == [g["route"] for g in o["_geo"] if g["kind"] == "bus"]


@pytest.mark.parametrize("o, d, kw", [
    ("제주시청", "남녕고등학교", {"depart_at": "13:55"}),           # 환승 걷기가 있는 경로 포함
    ("제주국제공항", "성산일출봉", {"depart_at": "09:00"}),
    ("한라병원", "서귀포버스터미널", {"depart_at": "13:55"}),
    ("제주시청", "제주국제공항", {"arrive_by": "15:00"}),           # 도착 기준
    ("제주버스터미널", "표선", {"depart_at": "23:50"}),             # 막차 뒤 → 다음 날 / 늦게 닿는 경로
])
def test_legs_have_geo_index(db, o, d, kw):
    r = db.plan_trip(o, d, date=DAY, **kw)
    opts = _all_options(r)
    assert opts, (o, d)
    for x in opts:
        _check_g(x)


def test_legs_have_geo_index_sample(db):
    """무작위 정류장 쌍 12개: 0분 걷기·같은 정류장 환승·내린 뒤 옆 정류장 걷기 합치기 등 여러 모양."""
    names = sorted({s["name"] for s in db.stations.values()})
    rnd, n = random.Random(241), 0
    while n < 12:
        a, b = rnd.sample(names, 2)
        r = db.plan_trip(a, b, depart_at="10:30", date=DAY)
        for x in _all_options(r):
            _check_g(x)
            n += 1


def test_g_stays_private(db):
    r = db.plan_trip("제주시청", "남녕고등학교", depart_at="13:55", date=DAY)
    assert "_legs" not in json.dumps(A.strip_private(r), ensure_ascii=False)  # Gemini에는 _로 시작하는 키가 가지 않음
    ev = WA.route_event({"how": "gps", "label": "", "stations": []}, {"how": "stop", "label": "남녕고등학교", "stations": [1]},
                        {"result": r, "sec": 0.1}, "ko")
    assert '"g"' not in json.dumps(ev) and "_legs" not in json.dumps(ev)  # 저장하는 길찾기 기록도 그대로


def test_route_api_has_geo_index(api, db):  # noqa: F811
    body = {"origin": {"lat": CITY_HALL[0], "lon": CITY_HALL[1], "label": "제주시 광양9길 10", "how": "map"},
            "destination": airport_stop(db), "lang": "en"}
    r = api.post("/api/route", json=body)
    assert r.status_code == 200
    for x in _all_options(r.json()["result"]):
        _check_g(x)


# ---------- 2. 화면 (정적 약속) ----------
def test_i18n_new_keys_and_geo_fail():
    for L in LANGS:
        assert NEW_KEYS <= set(I18N[L]), L
    for k in NEW_KEYS | {"geo_fail"}:
        holes = {L: sorted(re.findall(r"\{(\w+)\}", I18N[L][k])) for L in LANGS}
        assert len({tuple(v) for v in holes.values()}) == 1, k
    assert I18N["ko"]["geo_rough"].count("{km}") == 1
    # FR-17: 없앤 '지도에서 고르기'를 안내하지 않고, 브라우저 영어 오류 글({msg})을 보이지 않음
    for L, gone in {"ko": "지도에서 위치 고르기", "en": "Pick on map", "zh": "在地图上选择位置", "ja": "地図で位置を選ぶ"}.items():
        assert gone not in I18N[L]["geo_fail"] and "{msg}" not in I18N[L]["geo_fail"], L


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def test_geo_ask_dialog():
    box = PAGE[PAGE.index('id="geoAsk"'):PAGE.index("</div>\n</div>", PAGE.index('id="geoAsk"'))]
    assert 'role="dialog"' in box and 'aria-modal="true"' in box and 'aria-labelledby="geaTitle"' in box
    assert 'id="geaYes"' in box and 'id="geaNo"' in box
    assert box.index('id="geaYes"') < box.index('id="geaNo"')  # '위치 허용'이 먼저 (처음 초점)
    for f in ("function geoStart", "function geoLocate", "function geoVerdict", "function openGeoAsk", "function afterGeo"):
        assert f in PAGE, f
    # FR-4 ~ 5: '위치 허용'만 위치를 부르고, '나중에'는 부르지 않음
    assert '$("geaYes").onclick = () => { setGeoPref("on"); closeGeoAsk(); geoLocate({ start: true }); };' in PAGE
    no = PAGE[PAGE.index('$("geaNo").onclick'):].split("\n")[0]
    assert 'setGeoPref("off")' in no and "geoLocate" not in no
    # FR-2: 언어 고르기 → 위치 → 말풍선 안내
    assert "if (!LANG_SAVED) openLangPick(); else geoStart();" in PAGE
    assert "geoStart();" in _src("function chooseLang(l)")
    assert "geoAsking || !geoAfterDone" in PAGE[PAGE.index("function startTour(force)"):][:300]
    assert "geoAsking || !geoAfterDone" in _src("function maybeLpHint()")


def test_geo_flow_rules():
    start = _src("async function geoStart()")
    assert 'st === "denied"' in start and 'pref === "on" || st === "granted"' in start and "openGeoAsk()" in start
    assert start.index("geoUsable()") < start.index("geoPerm()")  # http·위치 API 없음이면 권한도 묻지 않음
    loc = _src("function geoLocate(")
    assert "enableHighAccuracy: true, timeout: 10000, maximumAge: auto ? 60000 : 0" in loc
    assert 'e.code === 1) setGeoPref("off")' in loc and "if (!auto) geoHint(" in loc  # 자동은 조용히
    assert 'ep.from.how !== "gps"' in loc  # FR-8 ③: 사용자가 먼저 정한 출발은 그대로
    assert "window.isSecureContext" in PAGE and '"geo_insecure"' in loc
    assert '$("btnGps").onclick = $("fabGps").onclick = () => geoLocate();' in PAGE
    assert "alert(" not in PAGE  # FR-11: 경고 창 대신 지도 위 한 줄
    assert 'id="geoHint"' in PAGE and '$("geoHint").hidden' in _src("function updateStopHint()")
    # FR-9: 위치가 지도보다 먼저 오면 지도가 준비될 때 그곳으로
    assert 'ep.from.how === "gps") { map.setCenter' in _src("function initMap()")


def test_storage_keys():
    """FR-38: 새로 쓰는 브라우저 저장 값은 busGeo·busStepHint뿐, 좌표는 저장하지 않음."""
    keys = set(re.findall(r'localStorage\.setItem\("(\w+)"', PAGE))
    assert keys - {"busRecent", "busAlertIntro"} == {"busLang", "busSaveHide", "busTour", "busLpHint", "busSession", "busGeo", "busStepHint"}  # v2.5.1: busRecent (최근 곳, 좌표는 고른 장소의 것), v2.5.2: busAlertIntro (알림 설명을 봤음), v2.6.1: busEstNote (버스 자리는 어림이라는 안내를 봤음)
    assert not re.search(r"setItem\([^)]*(lat|lon|coords)", PAGE)


def test_step_list_and_draw():
    assert "function stepList(o, L, cur = -1, i = 0, r = null)" in PAGE and "function pickStep(rec, i, n)" in PAGE  # v2.5.1: r = 출발·도착 이름
    assert "function draw(items, idx = 0, L = LANG, keepView = false, fitSel = false, step = -1)" in PAGE
    assert "lastItems = { items, idx, lang: L, step };" in PAGE
    # 휴대폰 자세히 칸·PC 카드가 같은 목록
    assert "stepList(o, L, stepOf(rec), sel, v.r)" in _src("function renderRvDetail(")
    assert "stepList(o, L, i === sel ? stepOf(rec) : -1, i, v.r)" in _src("function optCards(")
    # FR-33: 다른 카드를 고르면 풀고, 언어를 바꾸거나 ✕로 갔다 오면 그대로
    assert "rec.step = -1;" in _src("function rvSelect(i, scroll)")
    assert "draw(lastItems.items, lastItems.idx, LANG, true, false, lastItems.step)" in _src("function setLang(")
    assert "stepOf(rec)" in _src("function openRouteView(")
    # FR-30 ~ 31: 레벨 3보다 더 확대하지 않음, 시트 전체면 반으로
    assert "pts.minLv = 3" in PAGE and "points.minLv" in _src("function fit(points)")
    assert 'SHEET === "full") setSheet("half")' in _src("function pickStep(rec, i, n)")


def test_geo_and_step_helpers_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = (PAGE[PAGE.index("const JEJU_BOX"):].split("\n")[0] + "\n" + _src("function geoVerdict(")
          + _src("function stepParts(geo, sg)") + _src("function stepGeo(opt, step)")
          + """
const W = (n) => ({ kind: "walk", n }), B = (r) => ({ kind: "bus", route: r });
const g5 = [W(0), B("A"), W(2), B("B"), W(4)], g4 = [W(0), B("A"), B("B"), W(3)];
const P = (g, s) => { const p = stepParts(g, s); return [p.board, p.alight, p.start, p.end]; };
console.log(JSON.stringify({
  ok: geoVerdict(33.4996, 126.5312, 30), seoul: geoVerdict(37.5665, 126.978, 30), rough: geoVerdict(33.4996, 126.5312, 3000),
  edge: geoVerdict(33.9, 127.1, 1000), edgeOut: geoVerdict(34.01, 126.5, 10),
  all: P(g5, -1), s0: P(g5, 0), s1: P(g5, 1), s2: P(g5, 2), s3: P(g5, 3), s4: P(g5, 4),
  same1: P(g4, 1), same2: P(g4, 2), same3: P(g4, 3),
  sg: stepGeo({ _legs: [{ g: 1 }, { g: 4 }], _geo: g5 }, 1), sgOld: stepGeo({ _legs: [{}], _geo: g5 }, 0),
  sgNone: stepGeo({ _legs: [{ g: 1 }], _geo: g5 }, -1), sgBad: stepGeo({ _legs: [{ g: 9 }], _geo: g5 }, 0),
}));""")
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=30, encoding="utf-8").stdout)
    assert (out["ok"], out["seoul"], out["rough"], out["edge"], out["edgeOut"]) == ("ok", "outside", "rough", "ok", "outside")
    assert out["all"] == [[0, 1], [0, 1], True, True]
    assert out["s0"] == [[0], [], True, False]        # 출발 걷기: 출발 + 첫 탑승
    assert out["s1"] == [[0], [0], False, False]      # 버스 A: 그 탑승·하차
    assert out["s2"] == [[1], [0], False, False]      # 환승 걷기: A 하차 + B 탑승
    assert out["s3"] == [[1], [1], False, False]
    assert out["s4"] == [[], [1], False, True]        # 도착 걷기: 마지막 하차 + 도착
    assert out["same1"] == [[0], [0], False, False] and out["same2"] == [[1], [1], False, False]  # 같은 정류장 환승
    assert out["same3"] == [[], [1], False, True]
    assert out["sg"] == 4 and out["sgOld"] == -1 and out["sgNone"] == -1 and out["sgBad"] == -1
