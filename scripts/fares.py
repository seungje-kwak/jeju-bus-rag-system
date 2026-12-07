"""제주 버스 요금과 교통카드 환승 할인 (DESIGN_v2.1.md 3-3~3-5, 할 일 A2·A3).

숫자와 규칙은 제주버스정보시스템 '시간표/요금' 페이지의 표·글 그대로다 (SOURCE). 페이지에 시행일이 없어 확인일을 쓴다.
요금 안내 글이나 요금 파일(FILES)이 바뀌면 scripts/collect_info.py가 알린다 → 이 파일의 숫자를 다시 확인할 것.

- 노선 유형은 시간표 화면의 탭(공식 분류)을 따른다: 1xx 급행, 600·800 공항 리무진, 7xx 읍면지선, 810·820 관광지순환.
- 금액은 (최소, 최대) 범위로 계산한다: 리무진에서 탈·내릴 곳을 모르거나 요금표에 없는 정류장이면 범위가 된다.
- 급행 추가 거리 요금은 20km 뒤 5km마다 올림(21km = 추가 1구간 = 200원). 급행 요금체계 파일(12개 노선,
  2,171구간)의 요금과 모두 같음을 확인했다 (2026-12-04, tests/test_v21.py).
- 공항 리무진은 600번·800번·800-1번 구간 요금표 파일을 그대로 옮겼다 (LIMOUSINE_TABLES, 2026-12-04 받음).

확인:  python -I -X utf8 scripts/fares.py          (공식 예시와 맞는지 시험)
"""

from __future__ import annotations

import math
import re

SOURCE = {"title": "제주버스정보시스템 시간표/요금 안내",
          "url": "https://bus.jeju.go.kr/publicTrafficInformation/generalBusSchedule?viewtype=2",
          "checked": "2026-12-04"}
BASIS = f"{SOURCE['title']} ({SOURCE['checked']} 확인)"

AGES = ("일반", "청소년", "어린이")
AGE_ALIASES = {"성인": "일반", "어른": "일반", "adult": "일반", "일반": "일반",
               "청소년": "청소년", "중고생": "청소년", "youth": "청소년", "teen": "청소년",
               "어린이": "어린이", "초등학생": "어린이", "child": "어린이", "kid": "어린이"}
AGE_RANGE = {"일반": "19세 이상", "청소년": "13~18세", "어린이": "6~12세"}
CARD, CASH = "카드", "현금"

# (카드, 현금), 원
FLAT = {"일반": (1150, 1200), "청소년": (850, 900), "어린이": (350, 400)}          # 간·지선 (관광지순환 포함), 단일 요금
EXPRESS_BASE = {"일반": (2000, 3000), "청소년": (1600, 2400), "어린이": (1000, 1500)}  # 급행 기본(20km, 탈 때). 현금 = 최대 요금
EXPRESS_BASE_KM = 20
EXPRESS_STEP_KM = 5
EXPRESS_STEP = {"일반": 200, "청소년": 160, "어린이": 100}       # 추가 거리 5km마다 (내릴 때)
EXPRESS_EXTRA_MAX = {"일반": 1000, "청소년": 800, "어린이": 500}  # 추가 거리 20km 초과(전체 40km 초과) = 최대
VILLAGE = {"동복리": {"일반": (950, 1000), "청소년": (750, 800), "어린이": (350, 400)},
           "추자·우도": {"일반": (950, 1000), "청소년": (550, 600), "어린이": (350, 400)}}
PAIR_DISCOUNT = {"일반": 1150, "청소년": 850, "어린이": 350}     # 급행·리무진 ↔ 급행·리무진 환승 할인액
TRANSFER_MIN = 40      # 하차 태그 후 40분 이내
MAX_TRANSFERS = 2      # 최대 2회
PREMIUM = ("급행", "공항 리무진")

# 요금 페이지에서 받는 파일 (collect_info.py --files가 다시 받아 해시를 비교한다)
_DL = "https://bus.jeju.go.kr/publicTrafficInformation/download/{}/fee"
FILES = {
    "fast": {"title": "급행버스 요금체계", "url": _DL.format("fast"), "file": "fast-fee.xlsx",
             "sha256": "11b69de7cd13237efac07df0f8656047de41396153f4ce0298a919ca635c8025"},
    "600": {"title": "공항리무진 600번 구간 요금표", "url": _DL.format("600"), "file": "600-fee.xlsx",
            "sha256": "634c923b78da72ffd492fee652e7bc7f3a6f0a2962ccbfaf3b957df4613bee5b"},
    "800": {"title": "공항리무진 800번 구간 요금표 (800·800-1번)", "url": _DL.format("800"), "file": "800-fee.xlsx",
            "sha256": "9f3e0aaf31aadcd0e645feb6043b93680eb4e2386124e1a29abe955a6a3a935e"},
}
LIMOUSINE_BASIS = "제주버스정보시스템 공항리무진 600번·800번 구간 요금표 (2026-12-04 받음)"
# 요금표에는 현금 칸이 남아 있지만 2024-10-01부터 버스에서 현금을 받지 않음 (data/info/tips.json tip-cashless, 보도 기준)
CASH_NOTE = "제주 버스는 2024-10-01부터 현금을 받지 않음(현금 없는 버스). '현금' 요금은 공식 요금표에 남아 있는 값"

# 공항 리무진 구간 요금표 (일반, 원). rows[k][j] = 요금표 정류장 j ↔ k (j < k). 파일의 표를 스크립트로 옮김.
LIMOUSINE_TABLES = {
    "600": {"stops": ['공항', '썬호텔', '롯데시티호텔', '한라병원', '정존마을', '동광', '창천', '중문입구(우남동,예래동)', '여미지입구', '중문단지호텔', '플레이케이팝', '컨벤션센터', '대포항,배튼개', '약천사,월평', '강정,왕대왓', '켄싱턴리조트', '월드컵경기장,서건도', '샛기정호텔,뉴경남호텔', '서귀포항화인호텔', '파라다이스호텔,서복전시관', '서귀포칼호텔'],
        "rows": [[], [1300], [1300, 1300], [1300, 1300, 1300], [1300, 1300, 1300, 1300], [3500, 3500, 3500, 3000, 3000], [4000, 4000, 3500, 3500, 3000, 1300], [4500, 4500, 4500, 4500, 4500, 1300, 1300], [4500, 4500, 4500, 4500, 4500, 1500, 1500, 1300], [4500, 4500, 4500, 4500, 4500, 1500, 1500, 1300, 1300], [4500, 4500, 4500, 4500, 4500, 1500, 1500, 1300, 1300, 1300], [4500, 4500, 4500, 4500, 4500, 2000, 1500, 1300, 1300, 1300, 1300], [4500, 4500, 4500, 4500, 4500, 2500, 2000, 1300, 1300, 1300, 1300, 1300], [4500, 4500, 4500, 4500, 4500, 2500, 2000, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 5000, 3000, 2000, 1300, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 5000, 3000, 2500, 1500, 1500, 1500, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 5000, 3000, 2500, 1500, 1500, 1500, 1500, 1500, 1300, 1300, 1300, 1300], [5500, 5500, 5500, 5500, 5500, 3500, 3000, 2000, 2000, 2000, 2000, 2000, 1500, 1500, 1300, 1300, 1300], [5500, 5500, 5500, 5500, 5500, 3500, 3000, 2000, 2000, 2000, 2000, 2000, 1500, 1500, 1500, 1300, 1300, 1300], [5500, 5500, 5500, 5500, 5500, 3500, 3000, 2000, 2000, 2000, 2000, 2000, 1500, 1500, 1500, 1300, 1300, 1300, 1300], [5500, 5500, 5500, 5500, 5500, 3500, 3000, 2000, 2000, 2000, 2000, 2000, 1500, 1500, 1500, 1300, 1300, 1300, 1300, 1300]]},
    "800": {"stops": ['터미널', '공항', '신제주R', '건강협회', '롯데마트', '정존마을', '상창사거리', '회수사거리', '법화사', '농업기술원', '강창학종합경기장', '서귀포시청', '공무원연금공단', '삼다체육', '해양경찰서', '유승한내들', '신서귀터미널'],
        "rows": [[], [1300], [1300, 1300], [1300, 1300, 1300], [1300, 1300, 1300, 1300], [1300, 1300, 1300, 1300, 1300], [4000, 3500, 3000, 3000, 3000, 3000], [4500, 4000, 4000, 4000, 3500, 3500, 1300], [4500, 4500, 4000, 4000, 4000, 3500, 1300, 1300], [5000, 4500, 4500, 4000, 4000, 4000, 1300, 1300, 1300], [5000, 4500, 4500, 4500, 4500, 4000, 1500, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 4500, 4500, 2000, 1300, 1300, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 5000, 4500, 2000, 1500, 1300, 1300, 1300, 1300, 1300, 1300, 1300, 1300]]},
    "800-1": {"stops": ['터미널', '공항', '신제주R', '건강협회', '롯데마트', '정존마을', '상창사거리', '회수사거리', '법화사', '농업기술원', '강창학종합경기장', '서귀포시청', '공무원연금공단', 'LH1,2단지', '서귀포등기소'],
        "rows": [[], [1300], [1300, 1300], [1300, 1300, 1300], [1300, 1300, 1300, 1300], [1300, 1300, 1300, 1300, 1300], [4000, 3500, 3000, 3000, 3000, 3000], [4500, 4000, 4000, 4000, 3500, 3500, 1300], [4500, 4500, 4000, 4000, 4000, 3500, 1300, 1300], [5000, 4500, 4500, 4000, 4000, 4000, 1300, 1300, 1300], [5000, 4500, 4500, 4500, 4500, 4000, 1500, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300], [5000, 5000, 4500, 4500, 4500, 4500, 1500, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 4500, 4500, 4500, 2000, 1300, 1300, 1300, 1300, 1300, 1300], [5000, 5000, 5000, 5000, 5000, 5000, 2500, 1500, 1300, 1300, 1300, 1300, 1300, 1300]]},
}
# 일반 요금 → (어린이 50%, 청소년 20%). 세 표의 할인 조견표를 합친 것 (겹치는 금액은 세 표가 모두 같음)
LIMOUSINE_DISCOUNT = {1300: (600, 1000), 1500: (800, 1200), 2000: (1000, 1600), 2500: (1200, 2000), 3000: (1500, 2400), 3200: (1600, 2500), 3500: (1700, 2800), 3800: (1900, 3000), 4000: (2000, 3200), 4300: (2200, 3400), 4500: (2300, 3600), 5000: (2500, 4000), 5500: (2800, 4400)}
# 요금표의 정류장 이름 → DB 정류장 이름 패턴 (이름이 서로 달라 손으로 맞춤, 순서는 요금표 순서).
# None = DB에 그 이름의 정류장이 없음. 표에 없는 정류장은 운행 순서의 앞뒤 구간 사이로 본다 (limousine_sections).
_ROUTE_800_COMMON = [r"^제주버스터미널", r"^제주국제공항", r"신제주로터리", r"건강관리협회|건강협회", r"^롯데마트", r"정존마을",
                     r"^상창", r"^회수", r"^법화사", r"^농업기술원", r"강창학", r"서귀포시청", r"공무원연금공단"]
LIMOUSINE_STOPS = {
    "600": [r"^제주국제공항", r"썬호텔", r"롯데시티호텔", r"^한라병원", r"정존마을", r"^동광환승정류장", r"^창천",
            r"^예래입구$|^중문관광단지입구$",                       # 중문입구(우남동,예래동)
            r"여미지", r"그랜드 조선|파르나스|신라호텔|블룸호텔|롯데호텔|중문점입구",  # 중문단지호텔
            None,                                                     # 플레이케이팝 (DB에 없음)
            r"컨벤션센터", r"^대포항", r"약천사|^월평", r"^강정|왕대왓", r"악근천", r"^서건도|월드컵경기장",
            r"샛기정|뉴경남", r"^서귀포항|화인호텔", r"파라다이스|서복전시관", r"칼호텔"],
    "800": _ROUTE_800_COMMON + [r"^삼다체육", r"해양경찰서", r"유승한내들", r"서귀포버스터미널"],
    "800-1": _ROUTE_800_COMMON + [r"^LH", r"서귀포등기소"],
}

TIPS = [
    "환승 할인은 교통카드로 탈 때만, 내릴 때 카드를 태그한 뒤 40분 안에 다음 버스를 타야 적용됩니다 (최대 2회).",
    "같은 번호 버스끼리는 반대 방향이어도 환승 할인이 안 됩니다 (예: 111 ↔ 111 불가, 111 ↔ 112 가능).",
    "급행은 내릴 때 거리 요금이 더 나가므로 내릴 때도 꼭 카드를 태그하세요.",
    "제주 버스는 2024-10-01부터 현금을 받지 않습니다 (교통카드·QR 결제·해외 Visa 비접촉 카드).",
    "만 65세 이상 무료(교통복지카드)는 제주도 주민등록자만 해당합니다.",
    "청소년·어린이 할인은 선불교통카드를 카드사에 등록해야 적용됩니다.",
]


def norm_age(age: str | None) -> str:
    a = str(age or "일반").strip().lower()
    return AGE_ALIASES.get(a, AGE_ALIASES.get(a.replace(" ", ""), "일반"))


def norm_pay(pay: str | None) -> str:
    p = str(pay or CARD).strip().lower()
    return CASH if p in ("현금", "cash", "money", "coin") else CARD


def route_type(num: str) -> str:
    """'급행' · '공항 리무진' · '읍면지선' · '관광지순환' · '간선·지선' · '기타'."""
    n = re.sub(r"\s|번|\(.*?\)", "", str(num or ""))
    n = re.sub(r"^심야", "", n)
    if re.fullmatch(r"1\d\d(-\d+)?", n):
        return "급행"
    if re.fullmatch(r"(600|601|800|801)(-\d+)?", n):
        return "공항 리무진"
    if re.fullmatch(r"7\d\d(-\d+)?", n):
        return "읍면지선"
    if re.fullmatch(r"(810|820)(-\d+)?", n):
        return "관광지순환"
    if re.fullmatch(r"90[12](-\d+)?", n):
        return "기타"
    if re.fullmatch(r"\d{2,4}(-\d+)?", n):
        return "간선·지선"
    return "기타"


def main_number(num: str) -> str:
    return re.sub(r"\s|번", "", str(num)).split("-")[0]


def can_transfer(prev: str, cur: str) -> tuple[bool, str]:
    """노선 번호 조건만 (시간·횟수·결제 방법은 journey_fare에서)."""
    a, b = re.sub(r"\s|번", "", str(prev)), re.sub(r"\s|번", "", str(cur))
    if a == b:
        return False, f"같은 번호({a}번)끼리는 반대 방향이어도 환승 할인이 안 됨"
    if route_type(a) == route_type(b) and route_type(a) in ("읍면지선", "관광지순환") and main_number(a) == main_number(b):
        return False, f"{route_type(a)}은 주 번호가 같으면({main_number(a)}번) 환승 할인이 안 됨"
    return True, ""


def express_extra(km: float, age: str) -> int:
    over = max(0.0, km - EXPRESS_BASE_KM)
    steps = math.ceil(round(over, 3) / EXPRESS_STEP_KM)
    return min(steps * EXPRESS_STEP[age], EXPRESS_EXTRA_MAX[age])


def limousine_table(num: str) -> str | None:
    """노선 번호 → 쓸 구간 요금표. 601번은 600번 표, 801번은 800-1번 표로 계산한다
    (요금표에 번호가 따로 없고, DB에서 601번은 600번 길의 일부, 801번은 800-1번과 같은 정류장을 지난다)."""
    n = re.sub(r"\s|번", "", str(num or ""))
    m = main_number(n)
    if m in ("600", "601"):
        return "600"
    if n == "800-1" or m == "801":
        return "800-1"
    if m == "800":
        return "800"
    return None


def limousine_stop(table: str, name: str) -> int | None:
    """DB 정류장 이름 → 요금표 정류장 번호 (요금표에 없으면 None)."""
    for k, pat in enumerate(LIMOUSINE_STOPS[table]):
        if pat and re.search(pat, name or ""):
            return k
    return None


def limousine_sections(table: str, names: list[str]) -> list[tuple[int, int] | None]:
    """노선 한 방향의 정류장 이름(운행 순서) → 정류장마다 요금표 구간 (lo, hi).
    요금표의 정류장이면 (k, k), 표에 없는 정류장이면 운행 순서에서 앞뒤로 가장 가까운 표 정류장 사이."""
    idx = [limousine_stop(table, n) for n in names]
    out: list[tuple[int, int] | None] = []
    for p, k in enumerate(idx):
        if k is not None:
            out.append((k, k))
            continue
        near = [x for x in (next((idx[q] for q in range(p - 1, -1, -1) if idx[q] is not None), None),
                            next((idx[q] for q in range(p + 1, len(idx)) if idx[q] is not None), None)) if x is not None]
        out.append((min(near), max(near)) if near else None)
    return out


def _limo_adult(table: str, a: int, b: int) -> int:
    rows = LIMOUSINE_TABLES[table]["rows"]
    if a == b:  # 같은 요금표 정류장 안(예: 중문 호텔들 사이) = 표의 최저 요금
        return min(min(r) for r in rows if r)
    return rows[max(a, b)][min(a, b)]


def _limo_age(v: int, age: str) -> int:
    return v if age == "일반" else LIMOUSINE_DISCOUNT[v][0 if age == "어린이" else 1]


def limousine_fare(table: str, board: tuple[int, int] | None = None, alight: tuple[int, int] | None = None,
                   age: str = "일반") -> tuple[int, int]:
    """구간 요금 (최소, 최대). board·alight = 요금표 구간 (lo, hi). 모르면 표 전체의 범위."""
    n = len(LIMOUSINE_TABLES[table]["stops"])
    b, a = board or (0, n - 1), alight or (0, n - 1)
    if board is None or alight is None:
        vals = {v for r in LIMOUSINE_TABLES[table]["rows"] for v in r}
    else:
        vals = {_limo_adult(table, i, j) for i in range(b[0], b[1] + 1) for j in range(a[0], a[1] + 1)}
    vs = sorted(_limo_age(v, age) for v in vals)
    return vs[0], vs[-1]


def section_label(table: str, sec: tuple[int, int]) -> str:
    st = LIMOUSINE_TABLES[table]["stops"]
    return st[sec[0]] if sec[0] == sec[1] else f"{st[sec[0]]}~{st[sec[1]]} 사이"


def ride_fare(num: str, age: str = "일반", pay: str = CARD, km: float | None = None,
              sections: tuple | None = None) -> dict:
    """버스 한 번 탈 때의 요금. base = 탈 때 내는 기본(환승 할인 계산에 씀), extra = 급행이 내릴 때 내는 거리 요금.
    sections = 공항 리무진의 (탄 곳, 내린 곳) 요금표 구간. 금액은 (최소, 최대). 모르는 것은 None."""
    age, pay = norm_age(age), norm_pay(pay)
    i = 0 if pay == CARD else 1
    t = route_type(num)
    out: dict = {"route": str(num), "type": t, "age": age, "pay": pay, "notes": []}
    if t in ("간선·지선", "읍면지선", "관광지순환"):
        v = FLAT[age][i]
        out.update(base=(v, v), extra=(0, 0))
        if main_number(num) == "251" and "-" in str(num):
            out["notes"].append("251-1번은 일부 구간 급행 — 요금이 다를 수 있음(확인 필요)")
            out["uncertain"] = True
    elif t == "급행":
        b = EXPRESS_BASE[age][i]
        out["base"] = (b, b)
        if pay == CASH:
            out["extra"] = (0, 0)
            out["notes"].append("급행은 현금이면 최대 요금")
        elif km is None:
            out["extra"] = (0, EXPRESS_EXTRA_MAX[age])
            out["notes"].append("급행은 거리 비례(20km까지 기본, 5km마다 추가) — 거리를 몰라 범위로 계산")
        else:
            e = express_extra(km, age)
            out["extra"] = (e, e)
            out["km"] = round(km, 1)
    elif t == "공항 리무진":
        tb = limousine_table(num)
        known = bool(sections and sections[0] and sections[1])
        v = limousine_fare(tb, sections[0], sections[1], age) if known else limousine_fare(tb, age=age)
        out.update(base=v, extra=(0, 0), table=tb)
        if known:
            out["section"] = f"{section_label(tb, sections[0])} → {section_label(tb, sections[1])}"
            if v[0] != v[1]:
                out["notes"].append("공항 리무진: 요금표에 없는 정류장이라 앞뒤 구간 요금의 범위")
                out["uncertain"] = True
        else:
            out["notes"].append("공항 리무진은 구간 요금 — 탈·내릴 곳에 따라 다름")
            out["uncertain"] = True
        if main_number(num) in ("601", "801"):
            out["notes"].append(f"{main_number(num)}번은 요금표가 따로 없어 {tb}번 구간 요금표로 계산")
    else:
        out.update(base=None, extra=None)
        out["notes"].append("공식 요금표에 이 노선 유형이 없음 (확인 필요)")
        out["uncertain"] = True
    out["total"] = _add(out["base"], out["extra"])
    return out


def _add(a, b):
    if a is None or b is None:
        return None
    return (a[0] + b[0], a[1] + b[1])


def won(v) -> str:
    if v is None:
        return "자료에 없음"
    lo, hi = v
    return f"{lo:,}원" if lo == hi else f"{lo:,}~{hi:,}원"


def journey_fare(rides: list[dict], age: str = "일반", pay: str = CARD) -> dict:
    """rides: [{route, board_time(분), alight_time(분), km?, sections?}] 탄 차례대로.
    공식 환승 할인 규칙(DESIGN_v2.1.md 3-4)을 그대로 적용한다."""
    age, pay = norm_age(age), norm_pay(pay)
    total, lines, transfers, notes = (0, 0), [], [], []
    prev = None          # 앞 탑승 (ride_fare 결과 + 시각)
    chain = 0            # 지금 이어지는 환승 횟수
    for k, r in enumerate(rides):
        f = ride_fare(r["route"], age, pay, r.get("km"), r.get("sections"))
        notes += [n for n in f["notes"] if n not in notes]
        paid_base = f["base"]
        judged = None
        if prev is not None:
            wait = r["board_time"] - prev["alight_time"]
            ok, why = can_transfer(prev["route"], r["route"])
            # code: 화면이 언어마다 문장을 만드는 판정 값 (DESIGN_v2.1.1.md 3-5). 한국어 text는 LLM용으로 그대로
            same = re.sub(r"\s|번", "", str(prev["route"])) == re.sub(r"\s|번", "", str(r["route"]))
            code = "ok" if ok else ("same_route" if same else "same_main")
            if pay == CASH:
                ok, why, code = False, "현금은 환승 할인이 없음", "cash"
            elif chain >= MAX_TRANSFERS:
                ok, why, code = False, f"환승 할인은 최대 {MAX_TRANSFERS}회", "max_transfers"
            elif ok and wait > TRANSFER_MIN:
                ok, why, code = False, f"앞 버스에서 내린 뒤 {wait}분 뒤 탑승 — 40분이 넘어 할인 안 됨", "over_40"
            if ok and (f["base"] is None or prev["fare"]["base"] is None):
                ok, why, code = None, "요금을 몰라 할인액을 계산할 수 없음", "unknown_fare"
            if ok:
                cur, pre = f["base"], prev["fare"]["base"]
                if f["type"] in PREMIUM and prev["fare"]["type"] in PREMIUM:
                    disc = (min(cur[0], PAIR_DISCOUNT[age]), min(cur[1], PAIR_DISCOUNT[age]))
                    rule = f"급행·리무진끼리는 {PAIR_DISCOUNT[age]:,}원만 할인"
                    code = "pair"
                else:
                    disc = (cur[0] if cur[0] <= pre[0] else pre[0], cur[1] if cur[1] <= pre[1] else pre[1])
                    rule = "앞 버스 요금 이하면 무료, 더 비싸면 앞 버스 요금만큼 할인"
                paid_base = (cur[0] - disc[0], cur[1] - disc[1])
                chain += 1
                judged = {"from": prev["route"], "to": r["route"], "wait_min": wait, "discount": True, "rule": rule, "code": code,
                          "text": f"{prev['route']}번 → {r['route']}번: 할인됨 (내린 뒤 {wait}분 만에 탑승, 40분 이내)"}
            else:
                chain = 0
                judged = {"from": prev["route"], "to": r["route"], "wait_min": wait, "discount": ok, "code": code,
                          "text": f"{prev['route']}번 → {r['route']}번: {why}"}
            transfers.append(judged)
        paid = _add(paid_base, f["extra"])
        total = _add(total, paid) if total is not None else None
        line = {"route": r["route"], "type": f["type"], "fare": won(f["total"]), "paid": won(paid)}
        if f.get("km") is not None:
            line["km"] = f["km"]
        if f.get("section"):
            line["section"] = f["section"]
        lines.append(line)
        prev = {"route": r["route"], "alight_time": r["alight_time"], "fare": f}
    return {"age": age, "pay": pay, "total": won(total), "_total": total, "rides": lines,
            "transfers": transfers, "notes": notes, "basis": BASIS}


def summary_for_trip(rides: list[dict]) -> dict:
    """plan_trip 선택지에 붙이는 짧은 요금 요약: 카드(일반·청소년·어린이), 현금(일반), 환승 할인 판정."""
    card = {a: journey_fare(rides, a, CARD) for a in AGES}
    cash = journey_fare(rides, "일반", CASH)
    out = {"card": {a: card[a]["total"] for a in AGES}, "cash_일반": cash["total"]}
    if card["일반"]["transfers"]:
        out["transfer_discount"] = [t["text"] for t in card["일반"]["transfers"]]
    kms = [x.get("km") for x in card["일반"]["rides"] if x.get("km") is not None]
    if kms:
        out["express_km"] = kms
    secs = [f"{x['route']}번 {x['section']}" for x in card["일반"]["rides"] if x.get("section")]
    if secs:
        out["limousine_section"] = secs
    if card["일반"]["notes"]:
        out["notes"] = card["일반"]["notes"]
    # 화면용 숫자와 판정 코드 ('_'로 시작해 LLM에는 가지 않음, DESIGN_v2.1.1.md 3-5)
    out["_card_won"] = {a: _plain(card[a]["_total"]) for a in AGES}
    if card["일반"]["transfers"]:
        out["_transfers"] = [{"from": t["from"], "to": t["to"], "wait_min": t["wait_min"], "code": t["code"],
                              **({"pair_won": PAIR_DISCOUNT["일반"]} if t["code"] == "pair" else {})}
                             for t in card["일반"]["transfers"]]
    return out  # 출처(BASIS)는 plan_trip 결과 위쪽에 한 번만


def _plain(v):
    """(lo, hi) → 숫자 하나, 범위면 [lo, hi], 모르면 None."""
    if v is None:
        return None
    return v[0] if v[0] == v[1] else [v[0], v[1]]


def _selftest() -> int:
    """공식 페이지의 '노선유형별 환승할인 및 결제금액 (성인기준)' 예시와 규칙 문장으로 시험."""
    t = lambda a, b, wait=10: journey_fare([{"route": a, "board_time": 0, "alight_time": 30, "km": 15},  # noqa: E731
                                            {"route": b, "board_time": 30 + wait, "alight_time": 60, "km": 15}])["_total"]
    checks = [
        ("간·지선 → 급행 = 2,000", t("365", "101"), (2000, 2000)),
        ("간·지선 ↔ 간·지선 = 1,150", t("365", "360"), (1150, 1150)),
        ("급행 → 간·지선 = 2,000", t("101", "365"), (2000, 2000)),
        ("급행 → 급행 = 2,850", t("101", "121"), (2850, 2850)),
        ("같은 번호 반대 방향 = 2,300", t("365", "365"), (2300, 2300)),
        ("111 ↔ 112 환승 가능 = 2,850", t("111", "112"), (2850, 2850)),
        ("702-1 ↔ 702-2 불가 = 2,300", t("702-1", "702-2"), (2300, 2300)),
        ("810-1 ↔ 820-1 가능 = 1,150", t("810-1", "820-1"), (1150, 1150)),
        ("41분 대기 = 할인 없음 3,150", t("365", "101", 41), (3150, 3150)),
        ("40분 대기 = 할인 2,000", t("365", "101", 40), (2000, 2000)),
        ("급행 21km = 2,200", ride_fare("101", km=21)["total"], (2200, 2200)),
        ("급행 40km = 2,800", ride_fare("101", km=40)["total"], (2800, 2800)),
        ("급행 45km = 3,000(최대)", ride_fare("101", km=45)["total"], (3000, 3000)),
        ("급행 현금 = 3,000", ride_fare("101", pay="현금", km=10)["total"], (3000, 3000)),
        ("청소년 간·지선 카드 850", ride_fare("365", "청소년")["total"], (850, 850)),
        ("어린이 급행 25km 1,100", ride_fare("101", "어린이", km=25)["total"], (1100, 1100)),
        ("간·지선 → 리무진 600 = 1,300~5,500", t("365", "600"), (1300, 5500)),
        # 공항 리무진 구간 요금표 (파일의 칸 그대로)
        ("600 공항 → 중문단지호텔 4,500", ride_fare("600", sections=((0, 0), (9, 9)))["total"], (4500, 4500)),
        ("600 공항 → 서귀포칼호텔 5,500", ride_fare("600", sections=((0, 0), (20, 20)))["total"], (5500, 5500)),
        ("600 동광 → 컨벤션센터 2,000", ride_fare("600", sections=((5, 5), (11, 11)))["total"], (2000, 2000)),
        ("600 어린이 5,500 → 2,800", ride_fare("600", "어린이", sections=((0, 0), (20, 20)))["total"], (2800, 2800)),
        ("600 청소년 1,300 → 1,000", ride_fare("600", "청소년", sections=((0, 0), (1, 1)))["total"], (1000, 1000)),
        ("800 터미널 → 신서귀터미널 5,000", ride_fare("800", sections=((0, 0), (16, 16)))["total"], (5000, 5000)),
        ("800 상창 → 유승한내들 2,000", ride_fare("800", sections=((6, 6), (15, 15)))["total"], (2000, 2000)),
        ("800-1 상창 → 서귀포등기소 2,500", ride_fare("800-1", sections=((6, 6), (14, 14)))["total"], (2500, 2500)),
        ("801은 800-1 표", ride_fare("801", sections=((1, 1), (14, 14)))["total"], (5000, 5000)),
        ("세 번 환승(버스 4대) 셋째 환승은 할인 없음",
         journey_fare([{"route": x, "board_time": i * 20, "alight_time": i * 20 + 10} for i, x in
                       enumerate(["365", "360", "331", "332"])])["_total"], (2300, 2300)),
        ("현금 환승 = 2,400", journey_fare([{"route": "365", "board_time": 0, "alight_time": 10},
                                           {"route": "360", "board_time": 15, "alight_time": 30}], pay="현금")["_total"], (2400, 2400)),
    ]
    bad = 0
    for name, got, want in checks:
        ok = got == want
        bad += not ok
        print(f"{'OK ' if ok else 'BAD'} {name}: {got}")
    print("통과" if not bad else f"{bad}개 틀림")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_selftest())
