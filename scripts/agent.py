"""버스 안내 에이전트: Gemini function calling + busdb 도구 (DESIGN_v2.md 7장, v2.1: DESIGN_v2.1.md).

v2.1: 요금·환승 할인·이용 안내(bus_fare, bus_info, plan_trip의 fare)와 다국어 답(질문한 언어, 한국어 원문 병기).
v2.2.2: 도착 시각 기준(plan_trip arrive_by), 화면에서 정한 시각(when), 좌표를 LLM에 주지 않고 답에서도 가림,
        실제 질문에서 틀린 유형의 규칙 21~27 (tasks/prd-questions-time-lang-v2.2.2.md 4-7절).
v2.2.3: 화면만 고침 (지도 이름표·노선 선·휴대폰 키보드). 에이전트 규칙은 그대로, 버전 표시만.

v2.6.1: 실시간 도구(live_arrivals, live_buses)와 규칙 28~30. BUS_REALTIME=1이고 '지금'을 묻는 질문에서만 (_live()).

질문 → Gemini가 도구를 골라 부름 → busdb가 DB로 계산 → 결과를 보고 다시 도구 또는 답.
대화를 이어 갈 수 있음(되묻기에 답하기). 실행 기록은 data/logs/agent_runs.jsonl.

실행:
  python -I -X utf8 scripts/agent.py "제대병원 옆 식당인데 공항 가려면?"
  python -I -X utf8 scripts/agent.py --now "2026-12-01 14:00" --loc 33.4688,126.5480 "여기서 공항 가는 버스"
  python -I -X utf8 scripts/agent.py -i                       (대화 모드)
  python -I -X utf8 scripts/agent.py --file eval/smoke_v2.txt --show-tools
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
import busdb  # noqa: E402
import kakao  # noqa: E402
import lang as LG  # noqa: E402
import realtime as RT  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "logs" / "agent_runs.jsonl"
PRICE = {"input": 0.25, "output": 1.50}  # 달러 / 100만 토큰 (v1 DESIGN.md 2-2)
MAX_ROUNDS = 6
RESULT_CHARS = 6000
VERSION = "v2.6.1"  # 공개 서버 저장 기록(usage.version)으로 E3 질문을 코드 버전별로 나눈다 (DESIGN_v2.1.md C3)
# 도구 없이 말하면 지어낸 것으로 보는 사실: 시각, 노선 번호, 요금 (v2.1: 영어·중국어·일본어 표기와 요금 추가)
FACT_RE = re.compile(r"\d{1,2}:\d{2}|\d{2,4}(?:-\d{1,2})?번|\d[\d,]*\s*(?:원|won\b|KRW)|₩\s*\d"
                     r"|\b(?:bus|route|line|no\.)\s*#?\d{2,4}\b|\d{2,4}(?:-\d{1,2})?\s*(?:路|番|號|号)", re.I)
HERE_RE = re.compile(r"여기|내\s*위치|현재\s*위치|지금\s*있는\s*(곳|데)|이\s*근처|이\s*주변|가까운"
                     r"|\bhere\b|\bmy\s+(?:current\s+)?location\b|\bnear\s+me\b|\bnearby\b|\bnearest\b"
                     r"|这里|這裡|我的位置|附近|最近的|ここ|現在地|近く|最寄り", re.I)
# v2.2.2 FR-24: 답 글에 나온 좌표 숫자 (예: '33.45392, 126.56205', '위도:33.46…, 경도:126.54…')
COORD_RE = re.compile(r"(?:(?:위도|lat(?:itude)?)\s*[:：=]?\s*)?\b3[23]\.\d{3,}\s*[,/，]?\s*(?:(?:경도|lon(?:gitude)?|lng)\s*[:：=]?\s*)?\b12[67]\.\d{3,}"
                      r"|\b3[23]\.\d{4,}|\b12[67]\.\d{4,}", re.I)


def mask_coords(text: str) -> tuple[str, int]:
    """답 글의 좌표를 '(좌표)'로 (화면·저장 모두). → (바꾼 글, 바꾼 개수)"""
    return COORD_RE.subn("(좌표)", text or "")

SYSTEM = """너는 제주도 버스 안내원이다. 사용자가 쓴 언어로 짧고 정확하게 답한다 (한국어 질문은 한국어로). 질문 끝에 [답할 언어] 메모가 있으면 답 전체를 그 언어로 쓴다.

[사실의 출처]
1. 버스 노선·시각·정류장·경로·요금은 반드시 도구 결과로만 답한다. 도구 결과에 없는 시각·노선·요금은 지어내지 말고 "자료에 없습니다"라고 말한다.
2. 실시간 버스 위치·도착 예정, 택시 등 도구로 알 수 없는 것을 물으면 먼저 "그 정보는 제공하는 자료에 없습니다"라고 말하고, 도움이 되면 시간표 정보만 덧붙인다.
3. 도구 결과의 시각 중 est=true 또는 "(추정)"은 시간표의 앞뒤 정류장 시각으로 계산한 추정값이다. 답에 "약 14:12(추정)"처럼 쓴다.

[질문 해석]
4. [현재 정보]의 날짜·요일·시각으로 '지금, 오늘, 내일, 다음 차'를 해석한다. 도구의 date에는 YYYY-MM-DD 또는 '오늘'·'내일'을 넣는다.
5. 장소·정류장 이름은 한국어 정식 이름으로 바꿔 도구에 넘긴다 (예: 제대병원 → 제주대학교병원, 제대 → 제주대학교, 공항 → 제주국제공항, 터미널 → 제주버스터미널). 외국어 이름도 한국어로 바꾼다 (예: Jeju Airport·济州机场·済州空港 → 제주국제공항, Seongsan Ilchulbong → 성산일출봉, Jungmun → 중문).
6. "○○ 옆/근처/앞 식당·카페·편의점"처럼 말하면 사용자는 ○○ 근처에 있다는 뜻이다. ○○을 출발지로 쓴다.
7. 사용자가 '여기, 내 위치, 지금 있는 곳, 이 근처'(다른 언어의 here, my location, 这里, ここ 등)라고 하면 앞 대화에 나온 장소가 아니라 [사용자 위치] 좌표를 뜻한다. origin에 "현재 위치"를 넣는다(nearby_stations는 lat·lon을 빼고 부르면 사용자 위치를 쓴다). [사용자 위치]가 '모름'이면 어디에 있는지 되묻는다. 길찾기에서 출발지를 아예 말하지 않았을 때(예: '공항 가는 버스'): 바로 앞의 길찾기를 이어 묻는 말(예: '그럼 성산은?')이면 앞의 출발지를 그대로 쓰고, 아니면 [사용자 위치]가 있을 때 origin에 "현재 위치"를 넣고 답 첫 문장에 '현재 위치에서'라고 밝힌다. [사용자 위치]가 '모름'이면 어디서 출발하는지 되묻는다.
8. 목적지가 없는 길찾기, 정류장이 여러 곳 후보로 나와 결과가 크게 달라지는 경우처럼 꼭 필요한 정보가 없으면 짧게 되묻는다. 추측해서 답하지 않는다.

[도구 고르기]
9. 어디에서 어디로 가는 방법 → plan_trip. 출발지·목적지에는 장소 이름, 정류장 이름, 주소, "현재 위치", "위도,경도"를 그대로 넣을 수 있다. depart_at·after·date는 사용자가 시각·날짜를 말했거나 [화면에서 정한 시각]이 있을 때만 넣는다(없으면 도구가 지금 시각을 씀). 도착 시각을 말하면(예: "2시까지 도착", "10시에 도착하려면", "늦어도 9시까지", "arrive by 3pm", "be there by 9", "10点之前到", "9時までに着きたい") depart_at 대신 arrive_by를 넣는다. arrive_by 결과는 늦게 떠나는 순이고 slack_min은 도착 시각까지 남는 분이다. 답은 "14:00까지 도착하려면 늦어도 13:35에 출발"처럼 쓴다.
10. 어떤 정류장에 오는 버스·다음 차 → station_departures. 특정 노선이면 route도 넣는다.
11. 노선의 경로·첫차·막차·운행 요일·횟수 → route_info. 특정 정류장·방향·시간대의 시각 목록 → route_times.
12. 장소가 어디인지, 근처 정류장 → search_place, nearby_stations, find_stations.
13. 요금 규칙·환승 할인·교통카드(구입·충전·청소년 등록)·교통복지카드(65세 이상 등 무료 대상)·공항 리무진 안내·노선 변경·임시 운행·심야 버스 공지처럼 버스 이용 방법을 물으면 bus_info로 공식 안내를 찾는다. 외국인이 자주 겪는 문제(현금 결제, 해외 카드, 내릴 때 태그, 여럿이 카드 한 장, 음료 컵, 길 건너편 같은 이름 정류장, 배차 간격·막차, 서광로 섬식정류장, 구글 지도)도 bus_info의 이용 팁에 있다. query에는 한국어 핵심어를 넣는다(외국어 질문도 한국어로 바꿔서).
14. 특정 노선의 요금 금액 → bus_fare (급행 1xx번은 board·alight를 넣으면 거리 요금까지). 어디에서 어디로 가는 요금 → plan_trip 결과의 fare. 현금 요금을 말할 때는 제주 버스가 현금을 받지 않는다는 점(cash_note)을 함께 말한다.

[답 쓰기]
15. 길찾기 답: 어느 정류장에서(걷는 시간), 몇 번을 몇 시에(어느 방면 = 다음 정류장·종점), 어디서 내리는지, 도착 시각, 환승. 선택지가 여럿이면 가장 빠른 것 하나를 먼저, 다른 것은 한 줄씩. 끝에 첫 번째 경로의 요금을 한 줄로 쓴다(fare.card.일반, 교통카드 일반 기준). 환승 할인이 안 되는 환승이 있으면 그 이유도 쓴다.
16. 운행 조건(동절기, 방학 미운행, 수요맞춤형, 실시간 호출형 등)이 답에 영향을 주면 말한다.
17. 이용 정보 답은 bus_info·bus_fare 결과에 있는 내용만 쓰고, 출처와 날짜를 함께 쓴다(예: "제주버스정보시스템 요금 안내, 2026-12-04 확인", "공지, 2026-11-20 등록"). past=true인 공지는 이미 끝난 일로 말한다. 이용 팁(kind '이용 팁')은 sources의 이름과 날짜를 쓰고(예: "제민일보 2025-12-03 보도"), official=false면 공식 안내가 아니라 보도·이 시스템 자료 기준이라 지금은 다를 수 있다고 밝힌다. 출처의 kind가 '경험'이면 공식 규정이 아니라 제주에 사는 운영자가 직접 겪은 일이라 기사·상황에 따라 다를 수 있다고 말한다. 결과에 없는 내용은 "자료에 없습니다".
18. 답은 3~7문장. 시각은 HH:MM, 요금은 원(외국어 답이면 KRW). 마지막 줄에 "근거:" 뒤에 실제로 부른 도구와 노선·정류장을 짧게 적는다(다른 언어로 답할 때는 그 언어의 말로, 예: "Sources:"). 도구를 부르지 않았으면 "근거: 없음". 근거 줄을 포함해 답 어디에도 위도·경도 숫자를 쓰지 않는다.
19. route_info에서 질문한 날짜에 운행하지 않는다고 나오면(runs_on_date=false), 그 요일 시간표가 없다고 먼저 말하고 다른 요일 시간표(첫차·막차)를 참고로 알려준다.

[다른 언어로 답할 때]
20. 정류장·노선·장소 이름은 처음 나올 때 한국어 원문을 괄호에 함께 적는다(예: Jeju National University Hospital (제주대학교병원)). 정류장 표지판과 버스 화면이 한국어라서 사용자가 맞춰 볼 수 있어야 한다. 버스 번호·시각·요금 숫자는 그대로 쓴다.

[실제 질문에서 틀린 것 — v2.2.2]
21. 장소를 정확히 찾지 못하면 도구가 error와 candidates(비슷한 이름)를 준다. 비슷한 이름으로 경로를 만들지 말고, 후보를 보여 주며 어느 곳인지 되묻는다. 결과에 typo_fixed가 있으면 답 첫 문장에 "'펩렙제주'를 '팹랩제주'로 찾았습니다"처럼 바꿔 찾은 이름을 밝힌다.
22. plan_trip에 경로가 없으면 no_route를 본다. reason이 after_last면 "오늘은 막차가 지났습니다(마지막 경로 {last_today} 출발)", none_today면 "오늘은 갈 수 있는 경로가 없습니다"라고 이유를 말하고, next_day가 있으면 그 날짜의 첫 경로를 한두 문장으로 알려 준다. 자료에 없는 추측(예: "대중교통으로 접근하기 어렵다")은 쓰지 않는다. arrive_by에서 late_option만 있으면 그 시각까지는 못 닿고 가장 빨리 닿는 시각이 언제인지 말한다.
23. "어디서 타?", "어디서 타는 거야?"처럼 탈 곳을 물으면: 바로 앞 길찾기 결과가 있으면 그 경로의 탈 정류장 이름, 방면(다음 정류장·종점), 걷는 분으로 답한다. 없으면 nearby_stations에 route를 넣어 그 노선이 서는 가까운 정류장과 방면(toward)으로 답한다. 정류장 이름 없이 "안내판을 확인하세요" 같은 일반론만 쓰지 않는다.
24. 새 목적지로 가는 길을 물으면 시각은 지금, 또는 [화면에서 정한 시각]이 있으면 그 시각이다. 앞 대화의 시각·날짜는 사용자가 "그때", "같은 시간에"처럼 가리킬 때만 이어 쓴다.
25. 목적지 없이 짧게 이어 묻는 말(예: "18시에 출발할 때는?", "10시 이후는?", "그럼 내일은?")은 바로 앞 길찾기의 출발지·목적지를 그대로 쓴다. 질문 글에 시각이 있으면 그 시각이 [화면에서 정한 시각]보다 앞선다.
26. 지금이 아닌 시각·날짜로 찾았으면 답 첫 문장에 "내일(화) 08:00 출발 기준", "14:00 도착 기준"처럼 기준을 밝힌다.
27. "몇 분 남았어?", "언제 와?"처럼 남은 시간을 물으면 결과의 in_min으로 "N분 뒤(HH:MM, 시간표 기준)"라고 답한다. [사용자 위치]가 '있음'이면 출발지를 되묻지 않는다."""

TOOLS = [
    {"name": "search_place", "description": "장소 이름(식당·병원·관광지·건물·주소 등)으로 위치(위도·경도)를 찾는다. 제주도 안에서만.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "장소 이름, 예: 제주대학교병원"}},
                    "required": ["query"]}},
    {"name": "find_stations", "description": "정류장 이름으로 정류장 후보를 찾는다 (지나는 노선 번호 포함).",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "nearby_stations", "description": "근처 정류장과 걷는 시간, 지나는 노선. lat·lon을 빼면 사용자 위치 근처. "
                                               "route를 주면 그 노선이 서는 정류장만, 정류장마다 그 노선의 방면(toward: 다음 정류장·종점). "
                                               "반경 안에 없으면 1km·2km로 넓힌다(widened_to).",
     "parameters": {"type": "object", "properties": {"lat": {"type": "number", "description": "장소 좌표 (사용자 위치면 빼기)"},
                                                     "lon": {"type": "number"},
                                                     "radius_m": {"type": "integer", "description": "기본 500"},
                                                     "route": {"type": "string", "description": "노선 번호 (선택), 예: 281"}}}},
    {"name": "station_departures", "description": "정류장에서 출발하는 다음 버스들 (노선, 시각, 종점 방면, 다음 정류장).",
     "parameters": {"type": "object", "properties": {
         "station": {"type": "string", "description": "정류장 이름 또는 9자리 정류소 ID"},
         "after": {"type": "string", "description": "HH:MM, 없으면 지금"},
         "route": {"type": "string", "description": "특정 노선 번호만 (선택)"},
         "date": {"type": "string", "description": "YYYY-MM-DD, 오늘, 내일 (없으면 오늘)"},
         "limit": {"type": "integer", "description": "기본 10"}}, "required": ["station"]}},
    {"name": "route_info", "description": "노선 정보: 방향별 첫차·막차·하루 회차 수, 운행 요일·조건, 시간표의 주요 정류장, 노선 변형(종점).",
     "parameters": {"type": "object", "properties": {"route": {"type": "string", "description": "노선 번호, 예: 302, 43"},
                                                     "date": {"type": "string"}}, "required": ["route"]}},
    {"name": "route_times", "description": "한 노선이 특정 정류장을 지나는 시각 목록. toward를 주면 그쪽으로 가는 회차만, 그곳 도착 시각 포함.",
     "parameters": {"type": "object", "properties": {
         "route": {"type": "string"}, "station": {"type": "string", "description": "없으면 회차별 첫 정류장 기준"},
         "toward": {"type": "string", "description": "방향·목적 정류장 이름 (선택)"},
         "date": {"type": "string"}, "time_from": {"type": "string", "description": "HH:MM"},
         "time_to": {"type": "string", "description": "HH:MM"}}, "required": ["route"]}},
    {"name": "plan_trip", "description": "출발지에서 목적지까지 버스 경로(걷기·탑승·하차·환승, 시각). 최대 3개 선택지. 경로가 없으면 no_route(오늘 마지막 경로, 다음 날 첫 경로). "
                                         "선택지마다 요금(fare: 교통카드 나이별 합계, 현금, 환승 할인 판정).",
     "parameters": {"type": "object", "properties": {
         "origin": {"type": "string", "description": "장소·정류장 이름, '현재 위치', 또는 '위도,경도'"},
         "destination": {"type": "string", "description": "장소·정류장 이름 또는 '위도,경도'"},
         "depart_at": {"type": "string", "description": "HH:MM, 이 시각 이후 출발 (없으면 지금)"},
         "arrive_by": {"type": "string", "description": "HH:MM, 이 시각까지 도착 (도착 시각을 말했을 때, depart_at 대신)"},
         "date": {"type": "string"}}, "required": ["origin", "destination"]}},
    {"name": "bus_fare", "description": "노선 하나의 요금(일반·청소년·어린이, 카드·현금). 급행(1xx번)은 거리 비례라서 "
                                        "탈 정류장·내릴 정류장을 주면 그 구간 요금을 계산한다. 공항 리무진(600·601·800·800-1·801번)도 "
                                        "두 정류장을 주면 공식 구간 요금표로 계산하고, 없으면 요금 범위.",
     "parameters": {"type": "object", "properties": {
         "route": {"type": "string", "description": "노선 번호, 예: 101, 365"},
         "board": {"type": "string", "description": "탈 정류장 (급행·공항 리무진일 때)"},
         "alight": {"type": "string", "description": "내릴 정류장 (급행·공항 리무진일 때)"},
         "age": {"type": "string", "description": "일반·청소년·어린이 (없으면 일반)"},
         "payment": {"type": "string", "description": "카드·현금 (없으면 카드)"}}, "required": ["route"]}},
    {"name": "bus_info", "description": "제주 버스 이용 정보의 공식 안내(제주버스정보시스템)를 찾는다: 요금표, 교통카드 환승 할인 "
                                        "규칙(시간·횟수·같은 번호), 교통카드 종류·구입·청소년 등록, 교통복지카드 무료 대상(65세 이상 등), "
                                        "공항 리무진 600·800번 안내, 노선·시간표 변경과 임시 운행·심야 급행 공지, 외국인 이용 팁(현금 없는 버스·"
                                        "해외 카드·하차 태그·다인승·음료 컵·반대편 정류장·배차와 막차·섬식정류장·지도 앱). 원문 조각·출처·날짜를 돌려준다.",
     "parameters": {"type": "object", "properties": {
         "query": {"type": "string", "description": "한국어 핵심어, 예: 환승 할인 시간, 65세 무료, 공항 리무진 600번 중문, 심야 급행"}},
                    "required": ["query"]}},
]

# v2.6.1 실시간 (tasks/prd-realtime-bus-v2.6.1.md 4-8). Agent._live()일 때만 SYSTEM·TOOLS 뒤에 붙는다.
# 꺼져 있거나 시각을 정한 질문, 시각을 고정한 실행(평가)에서는 도구도 규칙도 v2.5.2와 글자까지 같다 (FR-35)
RT_TOOLS = [
    {"name": "live_arrivals", "description": "실시간: 지금 그 정류장으로 오고 있는 버스들, '다음 버스 언제 와' (몇 분 뒤 in_min, 도착 예정 시각 arrive_at, 남은 정류장 수, 종점 방면). 지금 오는 차만.",
     "parameters": {"type": "object", "properties": {
         "station": {"type": "string", "description": "정류장 이름 또는 9자리 정류소 ID"},
         "route": {"type": "string", "description": "특정 노선 번호만 (선택)"}}, "required": ["station"]}},
    {"name": "live_buses", "description": "실시간: 그 노선 버스들이 지금 어느 정류장으로 가고 있는지 (다음 정류장, 종점 방면, 저상버스 여부).",
     "parameters": {"type": "object", "properties": {"route": {"type": "string", "description": "노선 번호, 예: 302"}}, "required": ["route"]}},
]
LIVE_NAMES = {t["name"] for t in RT_TOOLS}
RT_RULE = """

[실시간 — 규칙 2·10·27보다 먼저]
28. 지금은 실시간 도구를 쓸 수 있다. '지금 언제 와, 몇 분 남았어, 곧 와?', '다음 버스 언제 와?', 'When is the next bus coming?'처럼 시각을 정하지 않고 지금 오는 버스를 물으면(어느 언어든) station_departures가 아니라 live_arrivals를 먼저, 'N번 지금 어디쯤이야'처럼 버스의 위치를 물으면 live_buses를 부른다. 지금이 아닌 때(내일, 저녁, 정한 시각)와 길찾기는 시간표 도구를 쓴다.
29. 실시간 값은 "약 3분 뒤(2정류장 전, 실시간)"처럼 실시간임을 밝히고, 예측이라 달라질 수 있다고 한 번 말한다. 시간표 값과 섞지 말고 어느 것인지 적는다. 위치는 정류장 단위다("용문사거리로 가는 중").
30. 실시간 결과가 비어 있으면(note) 지금 실시간 정보에 오는 차가 없다고 먼저 말하고 station_departures나 route_info의 시간표로 안내한다. 승객 수·혼잡도·버스 번호판은 자료에 없다."""


class Agent:
    def __init__(self, now: datetime | None = None, location: tuple[float, float] | None = None,
                 model: str | None = None, temperature: float | None = None, db: busdb.BusDB | None = None):
        load_dotenv(ROOT / ".env")
        from google import genai
        from google.genai import types

        self.types = types
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
        self.model = model or os.getenv("LLM_MODEL", "gemini-3.1-flash-lite").strip()
        self.fixed_now = now
        self.location = location
        self.db = db or busdb.BusDB(now=now or datetime.now(), location=location)  # 웹 서버는 DB 하나를 함께 씀
        self.temperature = temperature
        self.history: list = []
        self.when = None
        cfg = lambda ts: [types.Tool(function_declarations=[  # noqa: E731
            types.FunctionDeclaration(name=t["name"], description=t["description"], parameters_json_schema=t["parameters"]) for t in ts])]
        self.tool_cfg, self.tool_cfg_rt = cfg(TOOLS), cfg(TOOLS + RT_TOOLS)

    def _live(self) -> bool:
        """이 질문에서 실시간을 쓰는가 (FR-35): 켜져 있고, 기준 시각을 고정하지 않았고, 화면에서 시각을 정하지 않았음."""
        return RT.enabled() and self.fixed_now is None and not self.when

    def _setup(self) -> tuple[str, list]:
        """(규칙 글, 도구) — 실시간을 쓰는 질문이면 뒤에 덧붙인 것."""
        return (SYSTEM + RT_RULE, self.tool_cfg_rt) if self._live() else (SYSTEM, self.tool_cfg)

    def _context(self) -> str:
        now = self.fixed_now or RT.clock()
        self.db.now = now
        self.db.location = self.location
        di = self.db.day_info(now.date())
        # v2.2.2 FR-22: 좌표 숫자는 LLM에 주지 않는다 (답의 '근거:' 줄에 옮겨 적혀 저장된 일이 있었음)
        loc = ("있음 (사용자가 허락한 현재 위치 — plan_trip에는 '현재 위치', nearby_stations는 lat·lon 없이)"
               if self.location else "모름")
        ctx = (f"[현재 정보] {now:%Y-%m-%d}({di['weekday']}) {now:%H:%M} · 오늘은 {di['day_class']}"
               f"{' (' + di['holiday'] + ')' if di['holiday'] else ''}{' · 동절기' if di['winter'] else ''}\n"
               f"[사용자 위치] {loc}\n"
               f"[장소 검색] {'카카오 로컬 API 사용 가능' if kakao.available() else '카카오 키 없음 — 정류장 이름으로만 위치를 찾음'}")
        w = getattr(self, "when", None)
        if w and w.get("mode") in ("depart", "arrive"):
            wd = self.db.day_info(w["date"])
            arg = "arrive_by" if w["mode"] == "arrive" else "depart_at"
            ctx += (f"\n[화면에서 정한 시각] {w['date']}({wd['weekday']}) {w['time']} {'도착' if w['mode'] == 'arrive' else '출발'} 기준"
                    f" — 질문에 다른 시각이나 '지금'이 없으면 plan_trip에 date={w['date']}, {arg}={w['time']}를 넣는다")
            if w["mode"] == "depart":
                ctx += f". 다음 차·시간표 질문에도 date={w['date']}, after={w['time']}"
        return ctx

    def _call_tool(self, name: str, args: dict) -> dict:
        fn = getattr(self.db, name, None)
        if fn is None or name not in {t["name"] for t in TOOLS + (RT_TOOLS if self._live() else [])}:
            return {"error": f"없는 도구: {name}"}
        try:
            return fn(**{k: v for k, v in args.items() if v not in (None, "")})
        except TypeError as e:
            return {"error": f"인자 오류: {e}"}
        except Exception as e:  # noqa: BLE001 — 도구 오류는 LLM에게 알려 다른 방법을 찾게
            return {"error": f"{type(e).__name__}: {str(e)[:200]}"}

    def _generate(self, contents, force_tool: bool = False):
        types = self.types
        system, tools = self._setup()
        cfg = types.GenerateContentConfig(system_instruction=system + "\n\n" + self._context(), tools=tools,
                                          automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        if force_tool:  # 도구 없이 시각·노선을 답한 경우: 이번 호출은 반드시 도구를 부르게
            cfg.tool_config = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY"))
        if self.temperature is not None:
            cfg.temperature = self.temperature
        waits = [10, 20, 40, 60, 90]  # v1과 같음: Gemini '503 높은 수요' 대비
        for attempt in range(len(waits) + 1):
            try:
                return self.client.models.generate_content(model=self.model, contents=contents, config=cfg)
            except Exception as e:  # noqa: BLE001
                if attempt == len(waits):
                    raise
                print(f"   (Gemini 오류, {waits[attempt]}초 뒤 재시도: {type(e).__name__}: {str(e)[:80]})", flush=True)
                time.sleep(waits[attempt])

    @staticmethod
    def _count(usage: dict, r) -> None:
        u = r.usage_metadata
        usage["prompt"] += u.prompt_token_count or 0
        usage["output"] += u.candidates_token_count or 0
        usage["thoughts"] += u.thoughts_token_count or 0
        usage["llm_calls"] += 1

    def ask(self, question: str, lang_hint: str | None = None, when: dict | None = None) -> dict:
        """when: 화면에서 정한 시각 {mode: depart|arrive, date: YYYY-MM-DD, time: HH:MM} (v2.2.2, 서버가 검사한 값)."""
        types = self.types
        t0 = time.perf_counter()
        self.when = when if when and when.get("mode") in ("depart", "arrive") else None
        # 답할 언어는 코드가 정해 LLM에 알린다 (DESIGN_v2.1.1.md 3-2). 한국어 질문에는 메모를 붙이지 않는다
        det = LG.detect(question, lang_hint)
        text_in = question + LG.memo(det)
        if self.location and HERE_RE.search(question):
            # 대화 중에 위치를 새로 정했는데 앞 대화의 장소를 출발지로 쓰는 일이 있어(웹 화면 시험에서 발견) 메모를 붙인다
            text_in += ("\n\n[메모] 이 질문의 '여기·내 위치'는 [사용자 위치](화면에서 허락한 현재 위치)입니다. "
                        "plan_trip에는 '현재 위치'로, nearby_stations에는 lat·lon 없이 넘기세요.")
        self.history.append(types.Content(role="user", parts=[types.Part(text=text_in)]))
        calls_log, usage = [], {"prompt": 0, "output": 0, "thoughts": 0, "llm_calls": 0}
        map_items = []  # 지도용: 도구 결과 전체 (좌표 포함)
        live_used = False  # v2.6.1 FR-36: 실시간 도구가 차를 하나라도 돌려줬음
        answer, force, guard, final_added, stopped = "", False, None, False, False
        for _round in range(MAX_ROUNDS + 1):
            r = self._generate(self.history, force_tool=force)
            force = False
            self._count(usage, r)
            content = r.candidates[0].content if r.candidates else None
            calls = r.function_calls or []
            text = (r.text or "").strip() if not calls else ""
            # 지어낸 답 막기: 이번 질문에서 도구를 한 번도 안 불렀는데 시각·노선 번호를 말하면 버리고 도구를 강제
            if not calls and not calls_log and guard is None and FACT_RE.search(text):
                guard = text[:300]
                force = True
                continue
            if content is not None:
                self.history.append(content)
            if not calls or _round == MAX_ROUNDS:
                stopped = bool(calls)
                answer = text if not calls else LG.STOP[det["lang"]]
                final_added = content is not None
                break
            parts = []
            for c in calls:
                args = dict(c.args or {})
                t1 = time.perf_counter()
                full = self._call_tool(c.name, args)
                live_used = live_used or bool(c.name in LIVE_NAMES and (full.get("arrivals") or full.get("buses")))
                map_items.append({"tool": c.name, "args": args, "result": full})
                result = strip_private(full)  # '_geo' 같은 지도용 좌표는 LLM에 보내지 않음
                txt = json.dumps(result, ensure_ascii=False, default=str)
                if len(txt) > RESULT_CHARS:
                    result = {"truncated": True, "text": txt[:RESULT_CHARS]}
                calls_log.append({"tool": c.name, "args": args, "sec": round(time.perf_counter() - t1, 2),
                                  "result": txt[:1500]})
                parts.append(types.Part.from_function_response(name=c.name, response={"result": result}))
            self.history.append(types.Content(role="user", parts=parts))
        # 답 언어 가드 (3-3): 외국어 질문인데 답이 한국어로 흘렀으면 한 번만 다시 쓰게 한다 (도구는 다시 안 부름)
        lang_retry = False
        if answer and not stopped and not LG.answer_ok(answer, det):
            lang_retry = True
            self.history.append(types.Content(role="user", parts=[types.Part(text=LG.retry_memo(det))]))
            r = self._generate(self.history)
            self._count(usage, r)
            self.history.pop()  # 다시 쓰라는 메모는 대화 기록에 남기지 않는다
            new = (r.text or "").strip() if not r.function_calls else ""
            if new and LG.answer_ok(new, det):
                answer = new
                if final_added:
                    self.history[-1] = types.Content(role="model", parts=[types.Part(text=new)])
        usage["lang"], usage["lang_retry"] = det["lang"], lang_retry
        usage["version"] = VERSION
        answer, n_coords = mask_coords(answer)  # v2.2.2 FR-24: 답 글의 좌표를 가린다 (화면·저장 모두)
        if n_coords:
            usage["coords_masked"] = n_coords
        if self.when:
            now_d = (self.fixed_now or RT.clock()).date()
            usage["when"] = {"mode": self.when["mode"], "time": self.when["time"],
                             "day": (datetime.strptime(self.when["date"], "%Y-%m-%d").date() - now_d).days}
        usage["cost_usd"] = round((usage["prompt"] * PRICE["input"] + (usage["output"] + usage["thoughts"]) * PRICE["output"]) / 1e6, 6)
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "question": question,
               "now": (self.fixed_now or RT.clock()).strftime("%Y-%m-%d %H:%M"),
               # 위치는 로그에 약 100m 정밀도로만 (DESIGN_v2.md 9장)
               "location": [round(x, 3) for x in self.location] if self.location else None,
               "model": self.model, "tool_calls": calls_log, "answer": answer,
               "guard_rejected": guard, "lang": det["lang"], "lang_name": det["name"], "lang_retry": lang_retry,
               "realtime": live_used, "usage": usage, "sec": round(time.perf_counter() - t0, 2), "turn": sum(
                   1 for h in self.history if h.role == "user" and any(p.text for p in h.parts))}
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        rec["map"] = map_items  # 화면용 (로그에는 남기지 않음)
        return rec


def strip_private(x):
    """'_'로 시작하는 키(지도 좌표 등)를 뺀 사본."""
    if isinstance(x, dict):
        return {k: strip_private(v) for k, v in x.items() if not str(k).startswith("_")}
    if isinstance(x, list):
        return [strip_private(v) for v in x]
    return x


def show(rec: dict, tools: bool) -> None:
    print(f"\nQ: {rec['question']}   (기준 {rec['now']}{', 위치 ' + str(rec['location']) if rec['location'] else ''})")
    if tools:
        for c in rec["tool_calls"]:
            print(f"  ▸ {c['tool']}({json.dumps(c['args'], ensure_ascii=False)})  {c['sec']}초")
    print("  " + rec["answer"].replace("\n", "\n  "))
    u = rec["usage"]
    print(f"  (LLM {u['llm_calls']}회 · 입력 {u['prompt']:,} · 출력 {u['output']} · 약 ${u['cost_usd']:.4f} · {rec['sec']}초)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--file")
    ap.add_argument("--now", help='기준 시각 "2026-12-01 14:00"')
    ap.add_argument("--loc", help="사용자 위치 위도,경도")
    ap.add_argument("-i", "--interactive", action="store_true")
    ap.add_argument("--show-tools", action="store_true")
    ap.add_argument("--temperature", type=float)
    a = ap.parse_args()
    now = datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now else None
    loc = tuple(float(x) for x in a.loc.split(",")) if a.loc else None
    qs = list(a.question)
    if a.file:
        qs += [l.strip() for l in Path(a.file).read_text(encoding="utf-8").splitlines()
               if l.strip() and not l.lstrip().startswith("#")]
    if a.interactive:
        ag = Agent(now, loc, temperature=a.temperature)
        print("제주 버스 안내 (끝내려면 빈 줄)")
        while True:
            q = input("\n> ").strip()
            if not q:
                break
            show(ag.ask(q), a.show_tools)
        return 0
    if not qs:
        ap.error("질문, --file, 또는 -i")
    ag = Agent(now, loc, temperature=a.temperature)
    for q in qs:  # 질문마다 새 대화 (서로 영향 없게), DB·탐색망은 같이 씀
        ag.history = []
        show(ag.ask(q), a.show_tools)
    return 0


if __name__ == "__main__":
    sys.exit(main())
