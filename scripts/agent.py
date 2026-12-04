"""버스 안내 에이전트: Gemini function calling + busdb 도구 (DESIGN_v2.md 7장).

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

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "logs" / "agent_runs.jsonl"
PRICE = {"input": 0.25, "output": 1.50}  # 달러 / 100만 토큰 (v1 DESIGN.md 2-2)
MAX_ROUNDS = 6
RESULT_CHARS = 6000
FACT_RE = re.compile(r"\d{1,2}:\d{2}|\d{2,4}(?:-\d{1,2})?번")  # 시각 또는 노선 번호
HERE_RE = re.compile(r"여기|내\s*위치|현재\s*위치|지금\s*있는\s*(곳|데)|이\s*근처|이\s*주변|가까운")

SYSTEM = """너는 제주도 버스 안내원이다. 한국어로 짧고 정확하게 답한다.

[사실의 출처]
1. 버스 노선·시각·정류장·경로는 반드시 도구 결과로만 답한다. 도구 결과에 없는 시각·노선·요금은 지어내지 말고 "자료에 없습니다"라고 말한다.
2. 실시간 버스 위치·도착 예정, 요금, 택시 등 도구로 알 수 없는 것을 물으면 먼저 "그 정보는 제공하는 자료에 없습니다"라고 말하고, 도움이 되면 시간표 정보만 덧붙인다.
3. 도구 결과의 시각 중 est=true 또는 "(추정)"은 시간표의 앞뒤 정류장 시각으로 계산한 추정값이다. 답에 "약 14:12(추정)"처럼 쓴다.

[질문 해석]
4. [현재 정보]의 날짜·요일·시각으로 '지금, 오늘, 내일, 다음 차'를 해석한다. 도구의 date에는 YYYY-MM-DD 또는 '오늘'·'내일'을 넣는다.
5. 장소·정류장 이름은 정식 이름으로 바꿔 도구에 넘긴다 (예: 제대병원 → 제주대학교병원, 제대 → 제주대학교, 공항 → 제주국제공항, 터미널 → 제주버스터미널).
6. "○○ 옆/근처/앞 식당·카페·편의점"처럼 말하면 사용자는 ○○ 근처에 있다는 뜻이다. ○○을 출발지로 쓴다.
7. 사용자가 '여기, 내 위치, 지금 있는 곳, 이 근처'라고 하면 앞 대화에 나온 장소가 아니라 [사용자 위치] 좌표를 뜻한다. origin에 "현재 위치"를 넣는다(nearby_stations에는 그 좌표). [사용자 위치]가 '모름'이면 어디에 있는지 되묻는다.
8. 목적지가 없는 길찾기, 정류장이 여러 곳 후보로 나와 결과가 크게 달라지는 경우처럼 꼭 필요한 정보가 없으면 짧게 되묻는다. 추측해서 답하지 않는다.

[도구 고르기]
9. 어디에서 어디로 가는 방법 → plan_trip. 출발지·목적지에는 장소 이름, 정류장 이름, "현재 위치", "위도,경도"를 그대로 넣을 수 있다. depart_at·after·date는 사용자가 시각·날짜를 말했을 때만 넣는다(없으면 도구가 지금 시각을 씀).
10. 어떤 정류장에 오는 버스·다음 차 → station_departures. 특정 노선이면 route도 넣는다.
11. 노선의 경로·첫차·막차·운행 요일·횟수 → route_info. 특정 정류장·방향·시간대의 시각 목록 → route_times.
12. 장소가 어디인지, 근처 정류장 → search_place, nearby_stations, find_stations.

[답 쓰기]
13. 길찾기 답: 어느 정류장에서(걷는 시간), 몇 번을 몇 시에(어느 방면 = 다음 정류장·종점), 어디서 내리는지, 도착 시각, 환승. 선택지가 여럿이면 가장 빠른 것 하나를 먼저, 다른 것은 한 줄씩.
14. 운행 조건(동절기, 방학 미운행, 수요맞춤형, 실시간 호출형 등)이 답에 영향을 주면 말한다.
15. 답은 3~7문장. 시각은 HH:MM. 마지막 줄에 "근거:" 뒤에 실제로 부른 도구와 노선·정류장을 짧게 적는다. 도구를 부르지 않았으면 "근거: 없음".
16. route_info에서 질문한 날짜에 운행하지 않는다고 나오면(runs_on_date=false), 그 요일 시간표가 없다고 먼저 말하고 다른 요일 시간표(첫차·막차)를 참고로 알려준다."""

TOOLS = [
    {"name": "search_place", "description": "장소 이름(식당·병원·관광지·건물·주소 등)으로 위치(위도·경도)를 찾는다. 제주도 안에서만.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "장소 이름, 예: 제주대학교병원"}},
                    "required": ["query"]}},
    {"name": "find_stations", "description": "정류장 이름으로 정류장 후보를 찾는다 (지나는 노선 번호 포함).",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "nearby_stations", "description": "좌표 근처의 정류장과 걷는 시간, 지나는 노선.",
     "parameters": {"type": "object", "properties": {"lat": {"type": "number"}, "lon": {"type": "number"},
                                                     "radius_m": {"type": "integer", "description": "기본 500"}},
                    "required": ["lat", "lon"]}},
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
    {"name": "plan_trip", "description": "출발지에서 목적지까지 버스 경로(걷기·탑승·하차·환승, 시각). 최대 3개 선택지.",
     "parameters": {"type": "object", "properties": {
         "origin": {"type": "string", "description": "장소·정류장 이름, '현재 위치', 또는 '위도,경도'"},
         "destination": {"type": "string", "description": "장소·정류장 이름 또는 '위도,경도'"},
         "depart_at": {"type": "string", "description": "HH:MM, 없으면 지금"},
         "date": {"type": "string"}}, "required": ["origin", "destination"]}},
]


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
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["parameters"]) for t in TOOLS]
        self.tool_cfg = [types.Tool(function_declarations=decls)]

    def _context(self) -> str:
        now = self.fixed_now or datetime.now()
        self.db.now = now
        self.db.location = self.location
        di = self.db.day_info(now.date())
        loc = (f"위도 {self.location[0]:.5f}, 경도 {self.location[1]:.5f} (사용자가 허락한 현재 위치)"
               if self.location else "모름")
        return (f"[현재 정보] {now:%Y-%m-%d}({di['weekday']}) {now:%H:%M} · 오늘은 {di['day_class']}"
                f"{' (' + di['holiday'] + ')' if di['holiday'] else ''}{' · 동절기' if di['winter'] else ''}\n"
                f"[사용자 위치] {loc}\n"
                f"[장소 검색] {'카카오 로컬 API 사용 가능' if kakao.available() else '카카오 키 없음 — 정류장 이름으로만 위치를 찾음'}")

    def _call_tool(self, name: str, args: dict) -> dict:
        fn = getattr(self.db, name, None)
        if fn is None or name not in {t["name"] for t in TOOLS}:
            return {"error": f"없는 도구: {name}"}
        try:
            return fn(**{k: v for k, v in args.items() if v not in (None, "")})
        except TypeError as e:
            return {"error": f"인자 오류: {e}"}
        except Exception as e:  # noqa: BLE001 — 도구 오류는 LLM에게 알려 다른 방법을 찾게
            return {"error": f"{type(e).__name__}: {str(e)[:200]}"}

    def _generate(self, contents, force_tool: bool = False):
        types = self.types
        cfg = types.GenerateContentConfig(system_instruction=SYSTEM + "\n\n" + self._context(), tools=self.tool_cfg,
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

    def ask(self, question: str) -> dict:
        types = self.types
        t0 = time.perf_counter()
        text_in = question
        if self.location and HERE_RE.search(question):
            # 대화 중에 위치를 새로 정했는데 앞 대화의 장소를 출발지로 쓰는 일이 있어(웹 화면 시험에서 발견) 메모를 붙인다
            text_in += (f"\n\n[메모] 이 질문의 '여기·내 위치'는 [사용자 위치] 좌표({self.location[0]:.5f},"
                        f" {self.location[1]:.5f})입니다. 도구에는 '현재 위치'로 넘기세요.")
        self.history.append(types.Content(role="user", parts=[types.Part(text=text_in)]))
        calls_log, usage = [], {"prompt": 0, "output": 0, "thoughts": 0, "llm_calls": 0}
        map_items = []  # 지도용: 도구 결과 전체 (좌표 포함)
        answer, force, guard = "", False, None
        for _round in range(MAX_ROUNDS + 1):
            r = self._generate(self.history, force_tool=force)
            force = False
            u = r.usage_metadata
            usage["prompt"] += u.prompt_token_count or 0
            usage["output"] += u.candidates_token_count or 0
            usage["thoughts"] += u.thoughts_token_count or 0
            usage["llm_calls"] += 1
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
                answer = text if not calls else "(도구 호출이 너무 많아 멈춤)"
                break
            parts = []
            for c in calls:
                args = dict(c.args or {})
                t1 = time.perf_counter()
                full = self._call_tool(c.name, args)
                map_items.append({"tool": c.name, "args": args, "result": full})
                result = strip_private(full)  # '_geo' 같은 지도용 좌표는 LLM에 보내지 않음
                txt = json.dumps(result, ensure_ascii=False, default=str)
                if len(txt) > RESULT_CHARS:
                    result = {"truncated": True, "text": txt[:RESULT_CHARS]}
                calls_log.append({"tool": c.name, "args": args, "sec": round(time.perf_counter() - t1, 2),
                                  "result": txt[:1500]})
                parts.append(types.Part.from_function_response(name=c.name, response={"result": result}))
            self.history.append(types.Content(role="user", parts=parts))
        usage["cost_usd"] = round((usage["prompt"] * PRICE["input"] + (usage["output"] + usage["thoughts"]) * PRICE["output"]) / 1e6, 6)
        rec = {"ts": datetime.now().isoformat(timespec="seconds"), "question": question,
               "now": (self.fixed_now or datetime.now()).strftime("%Y-%m-%d %H:%M"),
               # 위치는 로그에 약 100m 정밀도로만 (DESIGN_v2.md 9장)
               "location": [round(x, 3) for x in self.location] if self.location else None,
               "model": self.model, "tool_calls": calls_log, "answer": answer,
               "guard_rejected": guard,
               "usage": usage, "sec": round(time.perf_counter() - t0, 2), "turn": sum(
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
