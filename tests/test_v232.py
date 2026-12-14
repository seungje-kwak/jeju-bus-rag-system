"""v2.3.2 시험: 가까운 정류장에서 기다려 타기 · 경로 카드 자세히 · ✕ · 처음 언어 고르기 · 외국어 길찾기 검색
(tasks/prd-nearest-stop-lang-v2.3.2.md 7-6).

Gemini·Supabase를 부르지 않는다. 카카오는 가짜로 바꾸고, 중·일 검색어에서 부르면 시험이 실패한다.
카드 누르기·✕·언어 고르기의 실제 동작은 미리보기 브라우저에서, 휴대폰은 사용자가 확인한다 (PRD 10장).
"""

import json
import random
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
import busdb  # noqa: E402
import kakao  # noqa: E402
import names as N  # noqa: E402
import planner as P  # noqa: E402
import webapi as WA  # noqa: E402
from test_server import client  # noqa: E402,F401 — pytest 준비물

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LANGS = ("ko", "en", "zh", "ja")
NEW_KEYS = {"map_close", "rv_more", "rv_less", "lang_pick_title", "lang_pick_label", "ep_none_foreign"}
GONE_KEYS = {"pick", "pick_title", "pick_hint", "pick2", "pick_hint2", "rv_back", "rv_back_title"}
HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
NOW = datetime(2026, 12, 9, 13, 55)  # 수요일


def test_version():
    assert A.VERSION.startswith("v2.")  # v2.4.1부터 버전마다 바꾸지 않게 (지금 버전은 test_v241.py)


# ---------- 1. 같은 회차를 덜 걸어 타고 내리기 (FR-1 ~ 6, 가짜 노선망) ----------
def _net(stops: dict[str, tuple[float, float]], trips: list[tuple[str, str, list[tuple[str, int]]]]) -> P.Network:
    """stops: {id: (lat, lon)}. trips: [(trip_id, 노선 번호, [(정류장, 분)])]. 300m 안의 정류장끼리만 환승 걷기 (직선 방식)."""
    stations = {s: {"lat": la, "lon": lo, "name": s} for s, (la, lo) in stops.items()}
    rows = [(tid, "R" + num, n, s, m, 0) for tid, num, seq in trips for n, (s, m) in enumerate(seq)]
    meta = {tid: {"route_num": num} for tid, num, _ in trips}
    return P.Network(stations, rows, meta)


def _both(net, access, egress, t0):
    return net.plan(dict(access), dict(egress), t0, tidy=False), net.plan(dict(access), dict(egress), t0, tidy=True)


def _bus(j, n=0):
    return [l for l in j["legs"] if l["type"] == "bus"][n]


FAR = {"A": (33.50, 126.50), "B": (33.51, 126.50), "C": (33.52, 126.50), "D1": (33.53, 126.50), "D2": (33.54, 126.50)}


def test_tidy_board_at_nearest_stop():
    # ① 앞 정류장 A까지 7분 500m, 뒤 정류장 B는 0분 0m — 같은 회차가 B에도 서므로 B에서 기다려 탄다
    net = _net(FAR, [("t1", "1", [("A", 600), ("B", 605), ("C", 615)])])
    raw, tidy = _both(net, {"A": (7, 500), "B": (0, 0)}, {"C": (0, 0)}, 590)
    assert _bus(raw[0])["board_stop"] == "A" and raw[0]["legs"][0]["meters"] == 500  # 고치기 전: 헛걸음
    b = _bus(tidy[0])
    assert b["board_stop"] == "B" and b["board_time"] == 605 and b["n_stops"] == 1 and b["next_stop"] == "C"
    assert tidy[0]["legs"][0] == {"type": "walk_access", "to": "B", "minutes": 0, "meters": 0}
    assert [j["arrive"] for j in tidy] == [j["arrive"] for j in raw]


def test_tidy_keeps_board_when_nearest_is_too_late():
    # ② 가까운 정류장 B까지 20분이면 605분 버스를 못 탄다 → 그대로 A
    net = _net(FAR, [("t1", "1", [("A", 600), ("B", 605), ("C", 615)])])
    raw, tidy = _both(net, {"A": (7, 500), "B": (20, 100)}, {"C": (0, 0)}, 590)
    assert _bus(tidy[0])["board_stop"] == "A" and tidy[0]["legs"][0]["meters"] == 500
    assert [j["arrive"] for j in tidy] == [j["arrive"] for j in raw]


TRANSFER_STOPS = {"S0": (33.40, 126.40), "X1": (33.45, 126.50), "W": (33.4515, 126.50), "R0": (33.60, 126.70),
                  "X2": (33.47, 126.50), "Z": (33.50, 126.60)}


def _transfer_net(x2_time: int) -> P.Network:
    # 1번: S0 600 → X1 610 → X2 x2_time. 2번: R0 600 → W 625 → X2 630 → Z 640. X1 ↔ W는 약 167m (걸어서 갈아탐)
    return _net(TRANSFER_STOPS, [("a", "1", [("S0", 600), ("X1", 610), ("X2", x2_time)]),
                                 ("b", "2", [("R0", 600), ("W", 625), ("X2", 630), ("Z", 640)])])


def test_tidy_transfer_without_walking():
    # ③ 1번을 X2까지 타고 같은 정류장에서 2번(630)으로: 614 + 5 ≤ 630 → 걷지 않는 환승
    raw, tidy = _both(_transfer_net(614), {"S0": (0, 0)}, {"Z": (0, 0)}, 595)
    two = [j for j in raw if j["rides"] == 2][0]
    assert any(l["type"] == "walk_transfer" for l in two["legs"])  # 고치기 전: X1 → W 걷기
    t2 = [j for j in tidy if j["rides"] == 2][0]
    assert not any(l["type"] == "walk_transfer" for l in t2["legs"])
    assert _bus(t2, 0)["alight_stop"] == "X2" and _bus(t2, 1)["board_stop"] == "X2" and _bus(t2, 1)["board_time"] == 630
    assert [j["arrive"] for j in tidy] == [j["arrive"] for j in raw]


def test_tidy_transfer_keeps_slack():
    # ③' 1번이 X2에 627에 오면 627 + 5 > 630 → 환승 여유를 못 지키므로 걷는 환승 그대로
    raw, tidy = _both(_transfer_net(627), {"S0": (0, 0)}, {"Z": (0, 0)}, 595)
    t2 = [j for j in tidy if j["rides"] == 2][0]
    w = [l for l in t2["legs"] if l["type"] == "walk_transfer"]
    assert w and w[0]["from"] == "X1" and w[0]["to"] == "W" and _bus(t2, 1)["board_stop"] == "W"
    assert [j["arrive"] for j in tidy] == [j["arrive"] for j in raw]


def test_tidy_alight_only_if_not_later():
    net = _net(FAR, [("t1", "1", [("A", 600), ("D1", 610), ("D2", 620)])])
    # ④ D1에서 내려 10분 700m = 620, D2에서 내려 0분 = 620 → 같은 시각이면 덜 걷는 D2
    raw, tidy = _both(net, {"A": (0, 0)}, {"D1": (10, 700), "D2": (0, 0)}, 595)
    assert _bus(raw[0])["alight_stop"] == "D1"
    assert _bus(tidy[0])["alight_stop"] == "D2" and tidy[0]["legs"][-1]["meters"] == 0
    assert [j["arrive"] for j in tidy] == [j["arrive"] for j in raw] == [620]
    # ④' D2에서 내려 5분 300m면 625 — 늦어지므로 D1 그대로
    raw, tidy = _both(net, {"A": (0, 0)}, {"D1": (10, 700), "D2": (5, 300)}, 595)
    assert _bus(tidy[0])["alight_stop"] == "D1" and tidy[0]["arrive"] == raw[0]["arrive"] == 620


# ---------- 2. 실제 DB: 1-1 예시와 표본 ----------
@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=NOW)


def _plain(db, *a, **k):
    orig = P.Network.plan
    P.Network.plan = lambda self, *x, **y: orig(self, *x, **{**y, "tidy": False})
    try:
        return db.plan_trip(*a, **k)
    finally:
        P.Network.plan = orig


def test_example_city_hall_to_namnyeong(db):
    """12/9 13:55 제주시청 → 남녕고등학교: 360번은 고산동산이 아니라 제주시청(광양방면)에서 기다려 탄다."""
    r = db.plan_trip("제주시청", "남녕고등학교", depart_at="13:55", date="2026-12-09")
    raw = _plain(db, "제주시청", "남녕고등학교", depart_at="13:55", date="2026-12-09")
    o360 = [o for o in r["options"] if any("360번 탑승" in s for s in o["steps"])][0]
    assert o360["steps"][0].startswith("360번 탑승 제주시청(광양방면) 14:06")
    assert not o360["steps"][0].startswith("걷기") and "월랑마을 남녕고등학교" in o360["steps"][0]
    assert o360["steps"][-1] == "걷기 2분(113m) → 목적지" and o360["arrive_at"] == "14:38"
    o355 = [o for o in r["options"] if any("355번 탑승" in s for s in o["steps"])][0]
    assert o355["steps"][0].startswith("355번 탑승 제주시청(광양방면)")
    assert not any("고산동산" in s for o in r["options"] for s in o["steps"])
    assert [o["arrive_at"] for o in r["options"]] == [o["arrive_at"] for o in raw["options"]]
    assert any("고산동산" in s for o in raw["options"] for s in o["steps"])  # 고치기 전에는 걸어가서 탔다


def _wasted(net, j, access, egress, t0):
    """경로 j에서 같은 회차로 줄일 수 있는 걷기 m (첫 버스·환승·마지막 하차 합, scripts/check_walks.py와 같은 셈)."""
    legs = j["legs"]
    bi = [n for n, l in enumerate(legs) if l["type"] == "bus"]
    if not bi:
        return 0
    f = legs[bi[0]]
    p, tr = net.patterns[f["_pi"]], f["trip"]
    cur = legs[0]["meters"]
    out = cur - min([access[p.stops[i]][1] for i in range(f["_a"]) if p.stops[i] in access
                     and t0 + access[p.stops[i]][0] <= tr.times[i]] + [cur])
    for x, y in zip(bi, bi[1:]):
        a, b = legs[x], legs[y]
        pa, pb = net.patterns[a["_pi"]], net.patterns[b["_pi"]]
        cur = best = sum(l["meters"] for l in legs[x + 1:y])
        ks = {}
        for k in range(b["_a"]):
            ks.setdefault(pb.stops[k], []).append(k)
        for i in range(a["_b"] + 1, len(pa.stops)):
            for sb, w, m in [(pa.stops[i], 0, 0)] + [(s2, w, m) for s2, w, m, _ in net.foot.get(pa.stops[i], [])]:
                if any(a["trip"].times[i] + w + P.TRANSFER_SLACK <= b["trip"].times[k] for k in ks.get(sb, ())):
                    best = min(best, m)
        out += cur - best
    last = legs[bi[-1]]
    p, tr = net.patterns[last["_pi"]], last["trip"]
    cur = best = sum(l["meters"] for l in legs[bi[-1] + 1:])
    for i in range(last["_b"] + 1, len(p.stops)):
        s = p.stops[i]
        ways = [egress[s]] if s in egress else []
        ways += [(w + egress[s2][0], m + egress[s2][1]) for s2, w, m, _ in net.foot.get(s, []) if s2 in egress]
        best = min([best] + [m for w, m in ways if tr.times[i] + w <= j["arrive"]])
    return out + cur - best


def test_sample_no_wasted_walking(db):
    """표본 30쌍 (seed 7, check_walks.py와 같은 뽑기): 고친 경로에 헛걸음 0, 도착 시각은 tidy=False와 같음."""
    net = db._day(db.day_info("2026-12-09"))["net"]
    rnd = random.Random(7)
    used = [s for s in net.stop_patterns if s in db.stations]
    n = changed = wasted = 0
    for qi in range(60):
        a, b = rnd.sample(used, 2)
        place = qi % 2 == 1
        t0 = rnd.choice([7 * 60 + 30, 13 * 60 + 55, 18 * 60])

        def ep(s):
            st = db.stations[s]
            if place:
                return {"lat": st["lat"] + rnd.uniform(-0.002, 0.002), "lon": st["lon"] + rnd.uniform(-0.002, 0.002), "label": "p"}
            return st["name"]
        o, d = db._endpoint(ep(a)), db._endpoint(ep(b))
        if "error" in o or "error" in d or P.haversine(o["lat"], o["lon"], d["lat"], d["lon"]) < 1500:
            continue
        acc, egr = db._access(o), db._access(d)
        raw, tidy = net.plan(acc, egr, t0, tidy=False), net.plan(acc, egr, t0, tidy=True)
        changed += abs(len(raw) - len(tidy)) + sum(x["arrive"] != y["arrive"] for x, y in zip(raw, tidy))
        wasted += sum(_wasted(net, j, acc, egr, t0) > 0 for j in tidy)
        n += 1
        if n == 30:
            break
    assert n == 30 and changed == 0 and wasted == 0, (n, changed, wasted)


# ---------- 3. 이름 번역 (FR-25 ~ 30, PRD 7-2) ----------
TRANSLATE = {
    "제주시청(광양방면)": [("Jeju City Hall", "toward Gwangyang"), ("济州市厅", "光阳方向"), ("済州市庁", "光陽方面")],
    "한라병원": [("Halla Hospital", None), ("汉拿医院", None), ("漢拏病院", None)],
    "제주버스터미널(종점)": [("Jeju Bus Terminal (Terminus)", None), ("济州巴士客运站(终点)", None), ("済州バスターミナル(終点)", None)],
    "동광양": [("Donggwangyang", None), ("Donggwangyang", None), ("トングァンヤン", None)],
    "남녕고등학교": [("Namnyeong High School", None), ("Namnyeong 高中", None), ("ナムニョン高校", None)],
    "고산동산(광양방면)": [("Gosandongsan", "toward Gwangyang"), ("Gosandongsan", "光阳方向"), ("コサンドンサン", "光陽方面")],
    "서귀포시청": [("Seogwipo City Hall", None), ("西归浦市厅", None), ("西帰浦市庁", None)],
    "제주국제공항": [("Jeju International Airport", None), ("济州国际机场", None), ("済州国際空港", None)],
    "성산일출봉": [("Seongsan Ilchulbong", None), ("城山日出峰", None), ("城山日出峰", None)],
}


@pytest.mark.parametrize("ko", list(TRANSLATE))
def test_translate_table(ko):
    for lang, (t, d) in zip(("en", "zh", "ja"), TRANSLATE[ko]):
        r = N.translate(ko, lang)
        assert (r["t"], r["d"]) == (t, d), (ko, lang, r)
        assert r["k"] == re.sub(r"\([^()]*(방면|방향)\)$", "", ko)


def test_romanize_and_kana():
    ro = "제주 Jeju 서귀포 Seogwipo 월랑 Wollang 남녕 Namnyeong 한라 Halla 신라 Silla 광양 Gwangyang 고산동산 Gosandongsan " \
         "독립 Dongnip 종로 Jongno 노형 Nohyeong 애월 Aewol"
    xs = ro.split()
    for ko, want in zip(xs[::2], xs[1::2]):
        assert N.romanize(ko) == want, ko
    ka = "제주 チェジュ 광양 クァンヤン 고산동산 コサンドンサン 노형 ノヒョン 남녕 ナムニョン 동광양 トングァンヤン".split()
    for ko, want in zip(ka[::2], ka[1::2]):
        assert N.kana(ko) == want, ko


def test_no_hangul_in_any_stop_name(db):
    nm = db.names()
    assert len(nm.stop_names) >= 2000
    for lang in ("en", "zh", "ja"):
        tb = nm.export(lang)
        assert set(tb) == set(nm.stop_names)
        bad = [(k, v) for k, v in tb.items() if HANGUL.search(v[0]) or HANGUL.search(v[2] or "")]
        assert not bad, (lang, bad[:5])
        assert all(HANGUL.search(v[1]) for v in tb.values())  # k는 한국어 이름 (방향 뺀 것)


def test_han_variants_find_same_place(db):
    nm = db.names()
    for q, script in (("済州国際空港", "ja"), ("濟州國際機場", "zh"), ("济州国际机场", "zh")):
        hits = nm.search(q, script)
        assert hits["places"] and hits["places"][0][1]["ko"] == "제주국제공항", q


def test_dictionary_and_tour_files():
    d = json.loads((ROOT / "data" / "names_dict.json").read_text(encoding="utf-8"))
    assert {"words", "roots", "stops", "places", "han"} <= set(d)
    assert all(p.get("lat") and p.get("lon") for p in d["places"].values()) if isinstance(d["places"], dict) \
        else all(p.get("lat") and p.get("lon") for p in d["places"])
    tour = json.loads((ROOT / "data" / "names_tour.json").read_text(encoding="utf-8"))
    places = tour["places"] if isinstance(tour, dict) else tour
    assert len(places) >= 300 and all(p.get("ko") and 33 <= p["lat"] <= 34 and 126 <= p["lon"] <= 127.2 for p in places)
    assert sum(1 for p in places if p.get("en")) >= 200 and sum(1 for p in places if p.get("zh") or p.get("ja")) >= 150


# ---------- 4. 외국어 검색 (FR-31 ~ 38, PRD 7-7) ----------
SEARCH = [  # (en, zh, ja, 맞는 곳의 한국어 이름에 들어 있는 말)
    ("jeju international airport", "济州国际机场", "済州国際空港", "제주국제공항"),
    ("jeju airport", "济州机场", "済州空港", "제주국제공항"),
    ("jeju city hall", "济州市厅", "済州市庁", "제주시청"),
    ("seogwipo city hall", "西归浦市厅", "西帰浦市庁", "서귀포시청"),
    ("seongsan ilchulbong", "城山日出峰", "城山日出峰", "성산일출봉"),
    ("dongmun market", "东门市场", "東門市場", "동문"),
    ("jeju national university hospital", "济州大学医院", "済州大学病院", "제주대학교병원"),
    ("hamdeok beach", "咸德海水浴场", "咸徳海水浴場", "함덕"),
    ("jeju bus terminal", "济州巴士客运站", "済州バスターミナル", "제주버스터미널"),
    ("halla hospital", "汉拿医院", "漢拏病院", "한라병원"),
]


@pytest.fixture()
def no_kakao(monkeypatch):
    """카카오: 영어는 빈 결과(호출 수만 셈), 중·일은 부르면 실패."""
    calls = []

    def search(q, size=5, near=None, by_distance=True):
        calls.append(q)
        if N.script_of(q, None) in ("zh", "ja"):
            raise AssertionError("중·일 검색어를 카카오로 보냄: " + q)
        return []
    monkeypatch.setattr(kakao, "available", lambda: True)
    monkeypatch.setattr(kakao, "search", search)
    return calls


def _top3(d):
    """화면 순서 (renderSug): 정류장 첫 점수가 0.9 이상이고 첫 장소 점수보다 낮지 않으면 정류장 먼저, 아니면 장소 먼저."""
    stops, places = d["stops"], d["places"]
    ps = places[0].get("score", 0) if places else 0
    items = stops + places if stops and stops[0]["score"] >= 0.9 and not ps > stops[0]["score"] else places + stops
    return [x["name"] for x in items[:3]]


@pytest.mark.parametrize("col,lang", [(0, "en"), (1, "zh"), (2, "ja")])
def test_foreign_search_top3(db, no_kakao, col, lang):
    hit = 0
    for row in SEARCH:
        d = WA.places(db, row[col], lang=lang)
        top = _top3(d)
        hit += any(row[3] in n for n in top)
        if row[3] in ("제주국제공항", "제주시청", "성산일출봉", "한라병원"):  # 정확히 그 이름이 3위 안 (입구·3번 정류장만이 아니라)
            assert any(n == row[3] or n.startswith(row[3] + "(") for n in top), (row[col], top)
        for x in d["stops"] + d["places"]:
            assert set(x["names"]) == {"en", "zh", "ja"} and all(x["names"][L]["t"] for L in ("en", "zh", "ja")), x["name"]
    assert hit >= (10 if lang == "en" else 9), (lang, hit)
    assert (len(no_kakao) == 10) if lang == "en" else not no_kakao  # 영어는 카카오도, 중·일은 부르지 않음


def test_foreign_none_hint(db, no_kakao):
    d = WA.places(db, "某某餐厅", lang="zh")
    assert d["stops"] == [] and d["places"] == [] and d["hint"] == "foreign_none" and not no_kakao
    assert "hint" not in WA.places(db, "济州国际机场", lang="zh")
    assert "hint" not in WA.places(db, "zzqqxx", lang="en")  # 영어·한국어는 안내 글 없음 (카카오 결과를 기다림)


def test_hanja_query_on_japanese_screen_is_japanese(db, no_kakao):
    assert N.script_of("城山日出峰", "ja") == "ja" and N.script_of("城山日出峰", "en") == "zh"
    assert N.script_of("ジェジュ", "en") == "ja" and N.script_of("jeju", "ko") == "en" and N.script_of("제주", "en") == "ko"


def test_korean_search_unchanged(db, monkeypatch):
    monkeypatch.setattr(kakao, "available", lambda: False)
    d = WA.places(db, "제주시청", lang="en")
    assert d["stops"] and d["stops"][0]["name"].startswith("제주시청") and d["kakao_ok"] is False
    assert d["stops"][0]["names"]["en"]["t"] == "Jeju City Hall"


def test_names_api(client):  # noqa: F811
    r = client.get("/api/names?lang=en&v=x")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    d = r.json()
    assert d["lang"] == "en" and d["v"] and len(d["names"]) >= 2000
    assert d["names"]["제주시청(광양방면)"] == ["Jeju City Hall", "제주시청", "toward Gwangyang"]
    for bad in ("ko", "xx", ""):
        assert client.get("/api/names?lang=" + bad).status_code == 400
    page = client.get("/").text
    assert "{{NAMES_V}}" not in page and f'const NAMES_V = "{d["v"]}"' in page


def test_names_for_kakao_endpoints(db):
    """FR-42: 정류장 표에 없는 출발·도착 이름(카카오 장소 등)은 결과의 _names로."""
    r = db.plan_trip({"lat": 33.4996, "lon": 126.5312, "label": "제주시청 민원실"}, "한라병원", depart_at="13:55", date="2026-12-09")
    assert "제주시청 민원실" in r["_names"] and r["_names"]["제주시청 민원실"]["en"]["t"]
    assert "한라병원" not in r["_names"]  # 정류장 이름은 이름 표(/api/names)에 있으므로 _names에 넣지 않음


# ---------- 5. 화면 (정적 약속) ----------
def test_i18n_new_and_removed_keys():
    for L in LANGS:
        assert NEW_KEYS <= set(I18N[L]), L
        assert not GONE_KEYS & set(I18N[L]), L
    for k in NEW_KEYS:
        holes = {L: sorted(re.findall(r"\{(\w+)\}", I18N[L][k])) for L in LANGS}
        assert len({tuple(v) for v in holes.values()}) == 1, k


def test_page_without_pick_mode_and_back_button():
    for gone in ("fabPick", "btnPick", "pickHint", "rvBack", "pickMode", "setPick", ".picking", "pick2", "rv_back"):
        assert gone not in PAGE, gone
    for need in ('id="mapClose"', 'id="langPick"', 'id="lgpBtns"', "const NAMES_V = \"{{NAMES_V}}\""):
        assert need in PAGE, need
    gps = PAGE[PAGE.index('id="fabGps"'):PAGE.index("</button>", PAGE.index('id="fabGps"'))]
    assert "fab-t" not in gps and 'data-i18n-aria="fab_gps"' in gps
    # ✕는 지도 영역 밖·길찾기 칸 뒤(칸보다 위에 그림), 지도를 만지면 초점 빼기에서 제외
    assert PAGE.index('id="routePanel"') < PAGE.index('id="mapClose"')
    assert "#routePanel, #mapClose, #goTop\")" in PAGE  # v2.6.1: #goTop
    assert '$("mapClose").onclick = () => backToChat(true);' in PAGE


def test_card_tap_and_language_rules():
    assert "c.onclick = () => rvCardTap(i);" in PAGE and "rvSelect(i, true)" in PAGE
    tap = PAGE[PAGE.index("function rvCardTap(i)"):PAGE.index("function paintRvMore")]
    assert 'setSheet("half")' in tap and 'SHEET === "peek" ? "half" : "peek"' in tap and 'scrollTop = 0' in tap
    assert 'aria-expanded' in PAGE[PAGE.index("function paintRvMore"):PAGE.index("function renderRvDetail")]
    assert "if (!LANG_SAVED) openLangPick();" in PAGE
    assert "langPicking ||" in PAGE[PAGE.index("function startTour(force)"):][:200]
    assert "body = { q, lang: LANG }" in PAGE and '"ep_none_foreign"' in PAGE
    # FR-44: 길찾기 요청의 출발·도착 이름은 한국어 (화면 언어 이름이 아니라)
    assert 'label: (e.how !== "gps" && e.label ? e.label : epPlain(e)).slice(0, 60)' in PAGE


def _src(start, end_marker="\n}\n"):
    i = PAGE.index(start)
    return PAGE[i:PAGE.index(end_marker, i) + len(end_marker)]


def test_name_helpers_in_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node 없음")
    js = ("let LANG = 'en';\n"
          + PAGE[PAGE.index("const NAMES = {}, XNAMES"):PAGE.index("async function loadNames")]
          + _src("function keepNames(obj)") + _src("function keepItemNames(items)") + _src("function nmRec(ko, L)")
          + _src("function nmShort(ko, L = LANG)").split("\n")[0] + "\n" + _src("function nmFull(ko, L = LANG)")
          + """
NAMES.en = { "제주시청(광양방면)": ["Jeju City Hall", "제주시청", "toward Gwangyang"], "한라병원": ["Halla Hospital", "한라병원", null] };
keepItemNames([{ result: { _names: { "제주시청 민원실": { en: { t: "Jeju City Hall Civil Office", k: "제주시청 민원실", d: null } } } } }]);
console.log(JSON.stringify({
  full: nmFull("제주시청(광양방면)"), short: nmShort("제주시청(광양방면)"), full2: nmFull("한라병원"),
  extra: nmShort("제주시청 민원실"), none: nmShort("없는 정류장"), noneFull: nmFull("없는 정류장"),
  ko: nmShort("제주시청(광양방면)", "ko"), zh: nmShort("한라병원", "zh"), empty: nmShort(""),
}));""")
    out = json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True, timeout=30, encoding="utf-8").stdout)
    assert out["full"] == "Jeju City Hall (toward Gwangyang · 제주시청)" and out["short"] == "Jeju City Hall"
    assert out["full2"] == "Halla Hospital (한라병원)" and out["extra"] == "Jeju City Hall Civil Office"
    assert out["none"] == out["noneFull"] == "없는 정류장" and out["ko"] == "제주시청(광양방면)"
    assert out["zh"] == "한라병원" and out["empty"] == ""  # 중국어 표를 아직 못 받았으면 한국어 그대로
