"""v2.1 시험: 요금·환승 할인(fares), 공식 안내 검색(businfo), busdb 새 도구, 다국어 가드 (DESIGN_v2.1.md).

Gemini·카카오·인터넷을 부르지 않는다. data/bus.db와 data/info/docs.json이 있어야 한다.
실행: python -m pytest tests/test_v21.py -q
"""

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ.setdefault("KAKAO_REST_API_KEY", "")  # 장소 검색은 정류소 이름으로만

import agent as A  # noqa: E402
import businfo  # noqa: E402
import busdb  # noqa: E402
import fares as F  # noqa: E402


def two(a, b, wait=10, age="일반", pay="카드"):
    return F.journey_fare([{"route": a, "board_time": 0, "alight_time": 30, "km": 15},
                           {"route": b, "board_time": 30 + wait, "alight_time": 60, "km": 15}], age, pay)


# ---------- 요금표·환승 할인 (공식 페이지의 예시와 규칙 문장) ----------
@pytest.mark.parametrize("a,b,want", [
    ("365", "101", 2000),    # 간·지선 → 급행: 1,150 + 850
    ("365", "360", 1150),    # 간·지선 ↔ 간·지선: 무료
    ("101", "365", 2000),    # 급행 → 간·지선: 0
    ("101", "121", 2850),    # 급행 ↔ 급행: 1,150만 할인
    ("111", "112", 2850),    # LED 번호가 다르면 가능
    ("365", "365", 2300),    # 같은 번호(반대 방향 포함) 불가
    ("702-1", "702-2", 2300),  # 읍면지선 주 번호 같으면 불가
    ("810-1", "820-1", 1150),  # 관광지순환 주 번호 다르면 가능
])
def test_official_transfer_examples(a, b, want):
    assert two(a, b)["_total"] == (want, want)


def test_transfer_time_limit_and_count():
    assert two("365", "101", wait=40)["_total"] == (2000, 2000)
    r = two("365", "101", wait=41)
    assert r["_total"] == (3150, 3150) and "40분" in r["transfers"][0]["text"]
    four = [{"route": x, "board_time": i * 20, "alight_time": i * 20 + 10} for i, x in enumerate(["365", "360", "331", "332"])]
    r = F.journey_fare(four)
    assert r["_total"] == (2300, 2300) and "최대 2회" in r["transfers"][2]["text"]


def test_cash_has_no_transfer_discount():
    r = two("365", "360", pay="현금")
    assert r["_total"] == (2400, 2400) and "현금" in r["transfers"][0]["text"]


@pytest.mark.parametrize("km,age,want", [(10, "일반", 2000), (20, "일반", 2000), (21, "일반", 2200), (40, "일반", 2800),
                                         (40.1, "일반", 3000), (80, "일반", 3000), (25, "청소년", 1760), (25, "어린이", 1100),
                                         (60, "어린이", 1500)])
def test_express_distance_fare(km, age, want):
    assert F.ride_fare("101", age, "카드", km)["total"] == (want, want)


def test_express_cash_is_max_and_youth_child_flat():
    assert F.ride_fare("182", "일반", "현금", 5)["total"] == (3000, 3000)
    assert F.ride_fare("365", "청소년")["total"] == (850, 850) and F.ride_fare("365", "어린이", "현금")["total"] == (400, 400)


@pytest.mark.parametrize("route,a,b,dist_m,want", [
    # 급행 요금체계 파일(fast-fee.xlsx)의 칸 그대로: 20·25·30·35·40km 경계 바로 아래·위 (올림 해석의 근거)
    ("181", "새별오름(들불축제)", "신제주로터리", 19969, 2000), ("101", "김녕환승정류장", "성산고입구삼거리", 20091, 2200),
    ("102", "제주민속오일장", "한림고", 24831, 2200), ("101", "천수동", "월정리", 25001, 2400),
    ("181", "법원", "하례환승정류장", 29946, 2400), ("181", "중앙여고", "서귀산업과학고", 30112, 2600),
    ("122", "제주버스터미널", "성읍환승정류장", 34993, 2600), ("182", "제주버스터미널", "상창보건진료소", 35034, 2800),
    ("131", "제주국제공항", "남원환승정류장", 39988, 2800), ("102", "제주버스터미널", "신창환승정류장", 40011, 3000),
])
def test_express_official_boundary_cases(route, a, b, dist_m, want):
    assert F.ride_fare(route, km=dist_m / 1000)["total"] == (want, want)


FILES_DIR = ROOT / "data" / "info" / "files"


def _fast_sections():
    """급행 요금체계 파일의 모든 구간 [(노선, 정류장, 정류장, 거리 m, 요금)]."""
    openpyxl = pytest.importorskip("openpyxl")
    path = FILES_DIR / "fast" / F.FILES["fast"]["file"]
    if not path.exists():
        pytest.skip("급행 요금체계 파일 없음 (scripts/collect_info.py --files)")
    out = []
    for ws in openpyxl.load_workbook(path, data_only=True).worksheets:
        stops = []
        rows = [[c for c in r if c is not None and str(c).strip() != ""] for r in ws.iter_rows(values_only=True)]
        for i, cells in enumerate(rows):
            if len(cells) == 1 and isinstance(cells[0], str) and not stops and "번" not in cells[0]:
                stops.append(cells[0])
            elif stops and cells and isinstance(cells[-1], str) and len(cells) - 1 == len(stops) \
                    and all(isinstance(c, (int, float)) for c in cells[:-1]):
                fares = rows[i + 1]
                out += [(ws.title, stops[j], cells[-1], int(cells[j]), int(fares[j])) for j in range(len(stops))]
                stops.append(cells[-1])
    return out


def test_express_formula_matches_every_official_section():
    """2026-12-04: 12개 노선 2,171구간 모두 같음."""
    secs = _fast_sections()
    assert len(secs) > 2000
    bad = [s for s in secs if F.ride_fare(s[0], km=s[3] / 1000)["total"] != (s[4], s[4])]
    assert bad == []


def test_downloaded_fare_files_are_the_ones_encoded():
    """요금 파일이 바뀌었으면 fares.py의 숫자를 다시 옮겨야 함 (collect_info.py --files 뒤)."""
    import hashlib
    for key, meta in F.FILES.items():
        p = FILES_DIR / key / meta["file"]
        if not p.exists():
            pytest.skip(f"{meta['file']} 없음")
        assert hashlib.sha256(p.read_bytes()).hexdigest() == meta["sha256"], meta["file"]


def test_limousine_without_stops_is_range():
    assert F.ride_fare("600")["total"] == (1300, 5500) and F.ride_fare("801")["total"] == (1300, 5000)
    assert F.ride_fare("600", "청소년")["total"] == (1000, 4400) and F.ride_fare("800", "어린이")["total"] == (600, 2500)
    assert two("365", "600")["_total"] == (1300, 5500)  # 1,150 + (리무진 − 1,150)


@pytest.mark.parametrize("route,b,a,age,want", [
    # 공항리무진 구간 요금표 파일의 칸과 할인 조견표 그대로
    ("600", "공항", "중문단지호텔", "일반", 4500), ("600", "공항", "서귀포칼호텔", "일반", 5500),
    ("600", "동광", "컨벤션센터", "일반", 2000), ("600", "창천", "켄싱턴리조트", "일반", 2500),
    ("600", "공항", "서귀포칼호텔", "어린이", 2800), ("600", "공항", "썬호텔", "청소년", 1000),
    ("800", "터미널", "신서귀터미널", "일반", 5000), ("800", "상창사거리", "유승한내들", "일반", 2000),
    ("800", "공항", "상창사거리", "청소년", 2800), ("800-1", "상창사거리", "서귀포등기소", "일반", 2500),
    ("800-1", "터미널", "LH1,2단지", "일반", 5000),
])
def test_limousine_official_table_cells(route, b, a, age, want):
    st = F.LIMOUSINE_TABLES[route]["stops"]
    i, j = st.index(b), st.index(a)
    assert F.ride_fare(route, age, sections=((i, i), (j, j)))["total"] == (want, want)
    assert F.ride_fare(route, age, sections=((j, j), (i, i)))["total"] == (want, want)  # 반대 방향도 같은 요금


def test_limousine_transfer_with_express_is_pair_discount():
    r = F.journey_fare([{"route": "600", "board_time": 0, "alight_time": 60, "sections": ((0, 0), (9, 9))},
                        {"route": "182", "board_time": 70, "alight_time": 90, "km": 10}])
    assert r["_total"] == (4500 + 2000 - 1150, 4500 + 2000 - 1150) and "1,150원만" in r["transfers"][0]["rule"]


@pytest.mark.parametrize("num,typ", [("101", "급행"), ("182-1", "급행"), ("심야101", "급행"), ("600", "공항 리무진"),
                                     ("800-1", "공항 리무진"), ("702-1", "읍면지선"), ("810-2", "관광지순환"),
                                     ("365", "간선·지선"), ("43-1", "간선·지선"), ("1100", "간선·지선"), ("901", "기타")])
def test_route_type(num, typ):
    assert F.route_type(num) == typ


def test_age_and_payment_words():
    assert F.norm_age("adult") == "일반" and F.norm_age("중고생") == "청소년" and F.norm_age("child") == "어린이"
    assert F.norm_pay("cash") == "현금" and F.norm_pay(None) == "카드"


# ---------- 공식 안내 검색 ----------
@pytest.fixture(scope="module")
def ix():
    i = businfo.InfoIndex()
    if not i.ok:
        pytest.skip("data/info/docs.json 없음 (scripts/collect_info.py)")
    return i


@pytest.mark.parametrize("q,title_part", [
    ("환승 할인 시간", "환승할인"), ("65세 무료", "교통복지카드"), ("교통카드 구입 편의점", "교통카드 종류"),
    ("공항 리무진 600번 중문", "600번"), ("심야 급행 공항", "심야"), ("다인승 여러 명 카드 하나", "환승할인"),
])
def test_info_search_finds_official_text(ix, q, title_part):
    r = ix.search(q, today=date(2026, 12, 4))
    assert any(title_part in x["title"] for x in r["results"]), [x["title"] for x in r["results"]]
    assert all(x["date"] and (x["sources"] if x["kind"] == "이용 팁" else x["url"].startswith("https://bus.jeju.go.kr/"))
               for x in r["results"])


def test_finished_temporary_notices_are_marked_past(ix):
    r = ix.search("행사 노선 임시 변경", k=10, today=date(2026, 12, 4))
    past = [x for x in r["results"] if x.get("past")]
    assert past and all(x["effective"].split("~")[1] < "2026-12-04" for x in past)


def test_info_search_without_match(ix):
    assert ix.search("ㅁㄴㅇㄹ", today=date(2026, 12, 4))["results"] == []


# ---------- 외국인 이용 팁 (data/info/tips.json → docs.json, A9) ----------
TIPS = json.loads((ROOT / "data" / "info" / "tips.json").read_text(encoding="utf-8"))


def test_every_tip_has_dated_sources():
    ids = [t["id"] for t in TIPS["tips"]]
    assert len(ids) == len(set(ids)) >= 9 and TIPS["excluded"]
    for t in TIPS["tips"]:
        assert t["title"] and t["keywords"] and len(t["text"]) <= 700, t["id"]  # 700자 넘으면 검색 조각이 둘로 나뉨
        assert isinstance(t["official"], bool) and t["sources"], t["id"]
        for src in t["sources"]:
            assert src["name"] and date.fromisoformat(src["date"]), (t["id"], src)
            if src.get("kind") == "경험":  # 운영자가 제주에서 직접 겪은 일: 주소 없음, 공식 아님
                assert "url" not in src and not src["official"] and not t["official"], t["id"]
            else:
                assert src["url"].startswith("http"), (t["id"], src)
        if t["official"]:
            assert all(src["official"] for src in t["sources"]), t["id"]


def test_docs_json_carries_current_tips():
    """tips.json을 고친 뒤 collect_info.py --offline으로 docs.json을 다시 만들었는지."""
    docs = {d["id"]: d for d in json.loads((ROOT / "data" / "info" / "docs.json").read_text(encoding="utf-8"))["docs"]}
    for t in TIPS["tips"]:
        d = docs.get(t["id"])
        assert d and d["kind"] == "이용 팁" and d["text"] == t["text"] and d["sources"] == t["sources"], t["id"]


@pytest.mark.parametrize("q,tip", [
    ("현금 결제", "tip-cashless"), ("현금 내도 되나요", "tip-cashless"), ("해외 카드 비자", "tip-overseas-card"),
    ("마스터카드 결제", "tip-overseas-card"), ("하차 태그", "tip-tag-off"), ("반대편 정류장 방향", "tip-opposite-stops"),
    ("막차 몇 시까지", "tip-headway"), ("배차 간격", "tip-headway"), ("섬식정류장 양문형 버스", "tip-island-stops"),
    ("구글 지도", "tip-map-apps"), ("커피 들고 타도 돼요", "tip-drinks"), ("음료 컵 탑승", "tip-drinks"),
    ("일행 여러 명 카드 한 장", "tip-group-payment"), ("다인승 결제 방법", "tip-group-payment"),
])
def test_tip_is_first_result(ix, q, tip):
    title = next(t["title"] for t in TIPS["tips"] if t["id"] == tip)
    r = ix.search(q, today=date(2026, 12, 4))
    assert r["results"][0]["title"] == title, [x["title"] for x in r["results"]]
    assert r["results"][0]["sources"] and "official" in r["results"][0]


@pytest.mark.parametrize("q", ["캐리어 짐칸", "짐칸 수하물"])
def test_unverified_claims_have_no_answer(ix, q):
    """출처를 찾지 못해 넣지 않은 주장(tips.json excluded)은 검색해도 나오지 않는다 → 자료에 없다고 답함."""
    r = ix.search(q, today=date(2026, 12, 4))
    assert r["results"] == [] and "자료에 없다" in r["note"]


def test_experience_tips_say_so(ix):
    """운영자 경험이 출처인 팁은 결과에 kind=경험으로 나오고, 글에도 공식 안내가 아니라고 적혀 있다."""
    for q in ("음료 컵", "다인승 인원 기사"):
        top = ix.search(q, today=date(2026, 12, 4))["results"][0]
        assert top["official"] is False and any(x.get("kind") == "경험" for x in top["sources"])
        assert "운영자가 직접 겪은" in top["text"]
    assert "kind가 '경험'" in A.SYSTEM


def test_tip_numbers_match_our_data():
    """tip-opposite-stops·tip-headway의 숫자를 bus.db로 다시 셈 (시간표·정류장을 다시 받으면 팁 글도 고칠 것)."""
    import math
    import sqlite3
    import statistics
    from collections import defaultdict
    c = sqlite3.connect(ROOT / "data" / "bus.db")
    names = defaultdict(list)
    for nm, la, lo in c.execute("select name, lat, lon from stations where use_yn='Y' "
                                "and station_id in (select station_id from route_stops)"):
        names[nm].append((la, lo))

    def near(a, b):
        return math.hypot((a[0] - b[0]) * 111000, (a[1] - b[1]) * 111000 * math.cos(math.radians(a[0]))) < 150
    twin = sum(any(near(v[i], v[j]) for i in range(len(v)) for j in range(i + 1, len(v))) for v in names.values())
    tabs = defaultdict(set)
    for tid, fm in c.execute("select t.table_id, tr.first_min from tt_tables t join tt_trips tr using(table_id) "
                             "where t.service_type='일반' and t.day_type in ('매일','평일') and tr.winter=0 "
                             "and tr.first_min is not null"):
        tabs[tid].add(fm)
    med = [statistics.median(b - a for a, b in zip(ts, ts[1:])) for ts in map(sorted, tabs.values()) if len(ts) >= 2]
    text = {t["id"]: t["text"] for t in TIPS["tips"]}
    assert f"{len(names):,}개 중 {twin:,}개({twin / len(names):.0%})" in text["tip-opposite-stops"]
    assert f"방향별 시간표 {len(med)}개" in text["tip-headway"]
    assert f"30분 이상인 것이 {sum(m >= 30 for m in med) / len(med):.0%}" in text["tip-headway"]
    assert f"60분 이상인 것이 {sum(m >= 60 for m in med) / len(med):.0%}" in text["tip-headway"]


# ---------- busdb 새 도구 ----------
@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=datetime(2026, 12, 1, 14, 0))


def test_plan_trip_has_fare(db):
    r = db.plan_trip("제주대학교병원", "제주국제공항")
    assert r["options"] and "fare_basis" in r and "40분" in r["fare_basis"]
    for o in r["options"]:
        f = o["fare"]
        assert set(f["card"]) == {"일반", "청소년", "어린이"} and f["cash_일반"].endswith("원")
        if any(F.route_type(x) == "급행" for x in o["routes"]):
            assert f.get("express_km")


def test_plan_trip_transfer_discount_is_judged(db):
    r = db.plan_trip("함덕해수욕장", "중문")
    tr = [o for o in r["options"] if o["transfers"]]
    assert tr and all(len(o["fare"]["transfer_discount"]) == o["transfers"] for o in tr)


def test_plan_trip_result_stays_small_for_llm(db):
    r = db.plan_trip("함덕해수욕장", "중문")
    assert len(json.dumps(A.strip_private(r), ensure_ascii=False, default=str)) < A.RESULT_CHARS


def test_bus_fare_express_by_distance(db):
    r = db.bus_fare("101", board="제주국제공항", alight="성산일출봉입구")
    assert r["type"] == "급행" and r["km"] > 40 and r["fare"] == "3,000원"
    short = db.bus_fare("111", board="제주국제공항", alight="제주대학교병원")
    assert short["km"] < 20 and short["fare"] == "2,000원"
    assert db.bus_fare("101")["fare"] == "2,000~3,000원"  # 구간을 모르면 범위


def test_bus_fare_flat_and_cash(db):
    r = db.bus_fare("365", payment="현금", age="청소년")
    assert r["fare"] == "900원" and r["all_ages"]["일반"]["카드"] == "1,150원" and "basis" in r


@pytest.mark.parametrize("rnum", ["600", "601", "800", "800-1", "801"])
def test_every_limousine_stop_in_db_gets_a_fare_section(db, rnum):
    tb = F.limousine_table(rnum)
    found = set()
    for rid, m in db.route_meta.items():
        if m["num"] != rnum:
            continue
        names = [db.stations[s]["name"] for s, _ in db._route_dists(rid)]
        assert all(F.limousine_sections(tb, names)), names
        found |= {F.limousine_stop(tb, n) for n in names}
    assert found


def test_limousine_table_stops_are_found_in_db(db):
    """요금표의 정류장마다 DB 정류장 이름 패턴이 실제로 맞는지 (600번의 '플레이케이팝'만 DB에 없음)."""
    for tb, routes in (("600", ["600", "601"]), ("800", ["800"]), ("800-1", ["800-1", "801"])):
        names = {db.stations[s]["name"] for rid, m in db.route_meta.items() if m["num"] in routes
                 for s, _ in db._route_dists(rid)}
        hit = {F.limousine_stop(tb, n) for n in names} - {None}
        missing = [F.LIMOUSINE_TABLES[tb]["stops"][k] for k in range(len(F.LIMOUSINE_STOPS[tb])) if k not in hit]
        assert missing == (["플레이케이팝"] if tb == "600" else []), (tb, missing)


def test_bus_fare_limousine_by_section(db):
    r = db.bus_fare("600", board="제주국제공항", alight="서귀포칼호텔", age="어린이")
    assert r["fare"] == "2,800원" and r["section"] == "공항 → 서귀포칼호텔" and "구간 요금표" in r["basis"]
    assert db.bus_fare("601", board="공항", alight="컨벤션센터")["fare"] == "4,500원"  # 가는 쪽 정류소가 따로 있음
    between = db.bus_fare("800", board="제주국제공항", alight="색달동")       # 요금표에 없는 정류장
    assert between["fare"] == "3,500~4,000원" and "사이" in between["section"]


def test_plan_trip_limousine_fare_uses_table(db):
    r = db.plan_trip("제주국제공항", "서귀포칼호텔", depart_at="10:00")
    limo = [o for o in r["options"] if o["routes"] == ["600"]]
    assert limo and limo[0]["fare"]["card"] == {"일반": "5,500원", "청소년": "4,400원", "어린이": "2,800원"}
    assert "구간 요금표" in r["fare_basis"]


def test_bus_info_tool_uses_today(db):
    r = db.bus_info("심야 급행")
    assert r["results"] and r["source"].startswith("제주버스정보시스템")


def test_cash_fares_say_buses_take_no_cash(db):
    """요금표의 현금 칸은 남아 있지만 2024-10-01부터 버스에서 현금을 받지 않음 (tip-cashless)."""
    assert "현금을 받지 않음" in db.bus_fare("365")["cash_note"]
    r = db.plan_trip("제주대학교병원", "제주국제공항")
    assert r["options"] and "현금을 받지 않음" in r["fare_basis"]
    assert not any("현금이면 최대 요금" in t for t in F.TIPS)


# ---------- 에이전트: 도구 선언과 다국어 ----------
def test_every_declared_tool_exists():
    names = [t["name"] for t in A.TOOLS]
    assert {"bus_fare", "bus_info"} <= set(names) and all(callable(getattr(busdb.BusDB, n, None)) for n in names)


@pytest.mark.parametrize("text,fact", [
    ("14:02에 111번", True), ("Take bus 365 at the stop", True), ("요금은 1,150원입니다", True), ("It costs 1,150 won", True),
    ("坐365路", True), ("365番のバス", True), ("자료에 없습니다", False), ("40분 안에 타세요", False), ("Where are you now?", False),
])
def test_guard_sees_facts_in_any_language(text, fact):
    assert bool(A.FACT_RE.search(text)) is fact


@pytest.mark.parametrize("text,here", [
    ("여기서 공항", True), ("How do I get to the airport from here?", True), ("我的位置到机场怎么走", True),
    ("ここから空港まで", True), ("공항 가는 법", False), ("Where is the bus terminal?", False),
])
def test_here_words_in_any_language(text, here):
    assert bool(A.HERE_RE.search(text)) is here


def test_prompt_rules():
    assert "사용자가 쓴 언어로" in A.SYSTEM and "한국어 원문" in A.SYSTEM and "bus_info" in A.SYSTEM
    assert "요금, 택시" not in A.SYSTEM  # v2의 '요금은 자료에 없다' 규칙은 없어짐
    rule7 = next(line for line in A.SYSTEM.splitlines() if line.startswith("7. "))
    assert "출발지를 아예 말하지 않았을 때" in rule7 and "앞의 출발지를 그대로" in rule7 and "어디서 출발하는지 되묻는다" in rule7
    assert A.VERSION.startswith("v2.1")  # 정확한 값은 마지막 버전의 시험(test_v212)이 본다
