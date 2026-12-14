"""공개용 서버: FastAPI 하나가 화면과 API를 함께 맡는다 (Cloud Run, DESIGN_v2.md 10-10).

- GET  /              화면 (web/index.html, 공개용)
- GET  /api/health    살아 있는지
- GET  /api/config    저장 안내에 쓰는 값
- GET  /api/stops     지도 정류장 버튼용 목록 (v2.1.3, 한 번 받아 브라우저 캐시)
- GET  /api/names?lang=en|zh|ja  정류장 이름 표 (v2.3.2, 한 번 받아 브라우저 캐시)
- GET  /api/stops/{번호}  정류장 카드: 방면·노선·노선별 다음 출발 (v2.1.3, Gemini·저장 없음)
- POST /api/chat      {session, message, history, lat?, lon?, when?}
- v2.2 (tasks/prd-origin-dest-walk-v2.2.md): POST /api/address {lat, lon}, POST /api/places {q, lat?, lon?},
  POST /api/route {origin, destination, lang?} — Gemini 없음, 질문 수에 안 셈, 좌표·검색어가 URL에 남지 않게 POST.
  길찾기·정류장 카드·주소 카드 사용은 events 표에 (좌표·주소·검색어 없이, 응답을 보낸 뒤)
- v2.2.2 (tasks/prd-questions-time-lang-v2.2.2.md): /api/route와 /api/chat에 화면에서 정한 시각
  when {mode: now|depart|arrive, date: YYYY-MM-DD, time: HH:MM}. 날짜는 오늘 ~ 7일 뒤, 10분 넘게 지난 시각은 400 past_time,
  형식 오류는 400 bad_request (질문 수에 세지 않고 저장하지 않음). 기록에는 {mode, day(며칠 뒤), time}만
- v2.6.1 (tasks/prd-realtime-bus-v2.6.1.md): POST /api/live — 경로 카드·따라가는 버스·정류장의 실시간. Gemini 없음, 질문 수에 안 셈.
  BUS_REALTIME=1일 때만 켜짐 (아니면 {on: false, why: off}이고 제주 버스 API를 부르지 않음)
- POST /api/feedback  {id, rating, comment}
- POST /api/reset     (서버에 대화를 두지 않으므로 하는 일 없음 — 화면 호환용)

답을 만드는 agent.py·busdb.py·planner.py는 지금 시스템(시연·평가한 것) 그대로 쓰고, 공개에 필요한 것만 여기서 맞춘다.
실시간(v2.6.1)은 scripts/realtime.py가 제주 버스 API를 대신 부른다 (화면은 https라 http인 그 API를 직접 부를 수 없음).

시연용 scripts/web.py와 다른 점
- 서버가 대화를 기억하지 않음: 화면이 최근 대화를 함께 보냄 (서버가 꺼졌다 켜져도 이어짐)
- 질문을 동시에 처리: 질문마다 DB 연결과 기준 시각·위치를 따로 둠 (request_db)
- 에이전트 실행 기록(data/logs/agent_runs.jsonl)은 남기지 않음: 좌표가 들어가므로
- Gemini가 바쁠 때 오래 붙잡지 않음 (WebAgent: 한 번 15초, 1·2·4초 뒤 다시)
- 기본 모델이 오류를 내면 예비 모델로 바로 넘어감 (WebAgent, 2026-12-08 503 장애 뒤)
- 저장은 scripts/storage.py (Supabase). 모든 질문을 저장(2026-12-04부터 동의 확인 없이, 화면에 안내만), IP·좌표 없이,
  전화번호·이메일은 가려서 (mask_pii)

환경 변수: GEMINI_API_KEY, KAKAO_REST_API_KEY, KAKAO_JAVASCRIPT_KEY (필수),
  SUPABASE_URL·SUPABASE_SECRET_KEY, SURVEY_SALT, BUS_DAILY_CAP, GEMINI_PAID, CONTACT,
  LLM_MODEL, LLM_FALLBACK_MODEL, BUS_REALTIME (선택)

내 컴퓨터에서:  uvicorn server:app --app-dir scripts --host 127.0.0.1 --port 8780
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import BackgroundTasks, Body, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent as A  # noqa: E402
import build_db as B  # noqa: E402
import busdb  # noqa: E402
import kakao  # noqa: E402
import lang as LG  # noqa: E402
import realtime as RT  # noqa: E402
import webapi as WA  # noqa: E402
from storage import Store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
A.LOG = Path(os.devnull)  # agent.py가 질문마다 쓰는 실행 기록을 버림 (공개 서버에는 남기지 않음, Cloud Run 이미지는 쓰기도 막힘)


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


DAILY_CAP = int(env("BUS_DAILY_CAP", "150"))   # 하루 전체 질문 수 (비용 상한)
PER_MIN, PER_DAY = 6, 40                       # 한 사람
STOP_PER_MIN = 60                              # 한 사람이 1분에 여는 정류장 카드 수 (질문 수와 따로, v2.1.3)
RATE_PER_MIN = {"address": 30, "places": 30, "route": 20, "alert": 30, "live": 30}  # v2.2 화면 기능 (질문 수와 따로, 종류별로). v2.5.2: 내릴 곳 알림 기록, v2.6.1: 실시간
WARM_STOP = "405000124"                        # 서버가 켜질 때 실시간 API를 한 번 불러 볼 정류장 (제주시청)
MAX_PARALLEL = 8                               # 동시에 처리하는 질문 수
MAX_BODY = 40_000
MAX_SIM_CACHE = 300_000                        # 이름 비교 캐시 (질문마다 늘어나므로 넘으면 비움)
SALT = secrets.token_hex(16)                   # 횟수 제한용, 메모리에만
SURVEY_SALT = env("SURVEY_SALT") or secrets.token_hex(16)
FALLBACK_MODEL = "gemini-3.5-flash-lite"       # LLM_FALLBACK_MODEL이 없을 때 예비 모델 (빈 값이면 예비 모델을 쓰지 않음)

STATE: dict = {}
SLOTS = threading.BoundedSemaphore(MAX_PARALLEL)
LIMIT_LOCK = threading.Lock()
HITS: dict[str, list[float]] = {}
TOTAL: list[float] = []
STOP_HITS: dict[str, list[float]] = {}
RATE_HITS: dict[str, dict[str, list[float]]] = {k: {} for k in RATE_PER_MIN}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    missing = [k for k in ("GEMINI_API_KEY", "KAKAO_REST_API_KEY", "KAKAO_JAVASCRIPT_KEY") if not env(k)]
    if missing:
        raise RuntimeError(f"환경 변수가 없습니다: {', '.join(missing)}")
    offset = datetime.now().astimezone().utcoffset()
    if offset is None or offset.total_seconds() != 9 * 3600:
        raise RuntimeError(f"서버 시간대가 한국 시간이 아닙니다 (지금 {offset}). TZ=KST-9 또는 Asia/Seoul로 두세요")
    t0 = time.perf_counter()
    STATE["db"] = busdb.BusDB()
    STATE["db"]._day(STATE["db"].day_info())  # 오늘 탐색망을 미리
    STATE["store"] = Store()
    stops = STATE["db"].stop_list()  # 지도 정류장 버튼용 (v2.1.3): 한 번 만들어 두고 그대로 준다
    STATE["stops"] = json.dumps(stops, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    STATE["db"]._stop_maps()
    STATE["names_v"] = STATE["db"].names().v  # v2.3.2: 정류장 이름 표 × 3언어 (한 번 만듦)
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    STATE["html"] = (html.replace("{{KAKAO_JS_KEY}}", env("KAKAO_JAVASCRIPT_KEY")).replace("{{PUBLIC}}", "true")
                     .replace("{{REALTIME}}", "true" if RT.enabled() else "false")  # v2.6.1: BUS_REALTIME=1
                     .replace("{{I18N}}", LG.i18n_js())  # 화면 글 4개 언어 (DESIGN_v2.1.1.md 3-6)
                     .replace("{{STOPS_V}}", stops["v"])  # 정류장 목록 캐시 구분 (DB를 다시 만들면 바뀜)
                     .replace("{{NAMES_V}}", STATE["names_v"]))  # v2.3.2: 이름 표 캐시 구분 (사전이 바뀌면 바뀜)
    print(f"준비 완료 {time.perf_counter() - t0:.1f}초 · 저장 {'Supabase' if STATE['store'].remote else '파일'} · "
          f"{'시간표 + 실시간' if RT.enabled() else '시간표 기준'} · 하루 {DAILY_CAP}개", flush=True)
    RT.warm(WARM_STOP)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1000)  # 정류장 목록 237KB → 약 66KB (v2.1.3)


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method == "POST":
        try:
            size = int(request.headers.get("content-length") or -1)
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            return fail("too_large", 413)
    res = await call_next(request)
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["Permissions-Policy"] = "geolocation=(self), camera=(), microphone=()"
    if "cache-control" not in res.headers:  # 정류장 목록만 스스로 캐시를 정한다 (v2.1.3)
        res.headers["Cache-Control"] = "no-store"
    return res


@app.exception_handler(RequestValidationError)
async def bad_request(_req: Request, _exc: RequestValidationError):
    return fail("bad_request", 400)


# 오류·제한 안내: 한국어 error(예전 화면 호환)와 code(화면이 그 언어로 바꿈, DESIGN_v2.1.1.md 3-7)
ERRORS = {
    "too_large": "요청이 너무 크거나 길이를 알 수 없습니다",
    "bad_request": "잘못된 요청",
    "empty": "질문이 비었습니다",
    "daily_all": "오늘 받을 수 있는 질문 수가 다 찼습니다. 내일 다시 이용해 주세요.",
    "per_person": "한 사람이 하루에 할 수 있는 질문은 {n}개입니다. 내일 다시 이용해 주세요.",
    "too_fast": "질문이 너무 빠릅니다. 잠시 뒤에 다시 보내 주세요.",
    "busy": "지금 질문이 많습니다. 잠시 뒤에 다시 보내 주세요.",
    "failed": "답을 만들지 못했습니다. 잠시 뒤에 다시 시도해 주세요.",
    "no_stop": "정류장을 찾지 못했습니다",
    "out_of_area": "제주 밖의 위치입니다",
    "no_address": "주소 검색을 쓸 수 없습니다",
    "past_time": "이미 지난 시각입니다. 시각을 다시 정해 주세요.",
}


def fail(code: str, status: int) -> JSONResponse:
    body = {"error": ERRORS[code].format(n=PER_DAY), "code": code}
    if code == "per_person":
        body["n"] = PER_DAY
    return JSONResponse(body, status)


class Turn(BaseModel):
    q: str = Field(max_length=500)
    a: str = Field(max_length=4000)


class WhenIn(BaseModel):
    """화면에서 정한 시각 (v2.2.2 4-10절). 검사는 webapi.when_of."""
    mode: str = Field(default="now", max_length=8)
    date: str = Field(default="", max_length=10)
    time: str = Field(default="", max_length=5)


class Chat(BaseModel):
    session: str = Field(default="", max_length=64)
    message: str = Field(min_length=1, max_length=500)
    lang_hint: str = Field(default="", max_length=8)  # 지금 화면 언어 (질문 언어를 못 정할 때만 씀, DESIGN_v2.1.1.md 3-1)
    history: list[Turn] = Field(default_factory=list, max_length=4)
    lat: float | None = None
    lon: float | None = None
    when: WhenIn | None = None


class PointIn(BaseModel):
    lat: float
    lon: float


class PlacesIn(BaseModel):
    q: str = Field(min_length=1, max_length=50)
    lat: float | None = None
    lon: float | None = None
    lang: str | None = Field(default=None, max_length=5)  # v2.3.2: 화면 언어 (FR-31)


class EndpointIn(BaseModel):
    lat: float
    lon: float
    label: str = Field(default="", max_length=200)
    how: str = Field(default="", max_length=10)
    stations: list[str] = Field(default_factory=list, max_length=20)


class RouteIn(BaseModel):
    origin: EndpointIn
    destination: EndpointIn
    lang: str = Field(default="", max_length=8)
    when: WhenIn | None = None


class Feedback(BaseModel):
    id: uuid.UUID
    rating: str = Field(pattern="^(good|bad)$")
    comment: str = Field(default="", max_length=300)


@app.get("/", response_class=HTMLResponse)
def index():
    return STATE["html"]


@app.get("/api/health")
def health():
    return {"ok": True, "realtime": RT.status()}  # v2.6.1 FR-4: off | wait | ok | fail, 마지막 성공 시각


@app.get("/api/config")
def config():
    return {"gemini_paid": env("GEMINI_PAID", "0") == "1", "contact": env("CONTACT")}


@app.get("/api/stops")
def stops():
    """지도 정류장 버튼용 목록 (tasks/prd-map-stops-v2.1.3.md 4-2). 화면은 ?v=<DB를 만든 시각>을 붙여 부르므로 오래 캐시해도 된다."""
    return Response(STATE["stops"], media_type="application/json",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/names")
def names(lang: str = ""):
    """v2.3.2 (FR-39): 정류장 이름 표 한 언어 {lang, v, names: {한국어: [t, k, d]}}. 화면은 ?v=<NAMES_V>를 붙여 부른다."""
    try:
        body = WA.names_table(STATE["db"], lang)
    except WA.BadRequest as e:
        return fail(e.code, 400)
    return Response(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), media_type="application/json",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


def check_rate(hits: dict[str, list[float]], client: str, per_min: int) -> bool:
    """1분에 per_min번까지 (질문 수 HITS·TOTAL과 따로, 종류마다 hits를 따로 센다)."""
    now = time.time()
    key = hashlib.sha256((SALT + client).encode()).hexdigest()[:16]
    with LIMIT_LOCK:
        for k in [k for k, v in hits.items() if v[-1] <= now - 60]:
            del hits[k]
        xs = [t for t in hits.get(key, []) if t > now - 60]
        if len(xs) >= per_min:
            return False
        hits[key] = xs + [now]
    return True


def check_stop_limit(client: str) -> bool:
    """정류장 카드를 1분에 STOP_PER_MIN번까지 (v2.1.3)."""
    return check_rate(STOP_HITS, client, STOP_PER_MIN)


def person_of(request: Request) -> str:
    """화면이 머리글 X-Bus-Session에 넣은 대화 번호 → 질문 저장(person)과 같은 방법의 임의 번호. 없으면 '-'."""
    sid = (request.headers.get("x-bus-session") or "")[:64]
    return hashlib.sha256((SURVEY_SALT + sid).encode()).hexdigest()[:10] if sid else "-"


def save_event(person: str, kind: str, data: dict) -> None:
    """events 한 줄 (응답을 보낸 뒤 BackgroundTasks로). 좌표·주소·검색어·IP는 data에 없다 (webapi.*_event)."""
    STATE["store"].save_event({"person": person, "kind": kind, "data": data, "version": A.VERSION,
                               "revision": env("K_REVISION") or None})


@app.get("/api/stops/{station_id}")
def stop_card(station_id: str, request: Request, background: BackgroundTasks):
    """정류장 카드 (4-3절): 방면·노선·노선별 다음 출발, 시간표 기준. Gemini를 부르지 않는다.
    v2.2부터 사용 기록(events)에 정류장 번호와 노선 수만 남긴다. 공개 서버는 기준 시각을 받지 않고 서버 시각을 쓴다."""
    if not re.fullmatch(r"\d{9}", station_id):
        return fail("bad_request", 400)
    if not check_stop_limit(client_ip(request)):
        return fail("too_fast", 429)
    db = request_db()
    try:
        card = db.stop_card(station_id, after=f"{db.now:%H:%M}", date=db.now.date().isoformat())
    finally:
        db.con.close()
    if not card:
        return fail("no_stop", 404)
    background.add_task(save_event, person_of(request), "stop", WA.stop_event(card))  # v2.2: 열어 본 정류장
    return card


@app.post("/api/address")
def address(body: PointIn, request: Request, background: BackgroundTasks):
    """좌표 → 주소 (v2.2 4-5절, 카카오). 시·동 이름만 저장."""
    try:
        WA.point(body.lat, body.lon)
    except WA.BadRequest as e:
        return fail(e.code, 400)
    if not check_rate(RATE_HITS["address"], client_ip(request), RATE_PER_MIN["address"]):
        return fail("too_fast", 429)
    try:
        res = WA.address(body.lat, body.lon)
    except Exception as e:  # noqa: BLE001 — 좌표는 찍지 않음
        print(f"주소 오류 {type(e).__name__}", flush=True)
        background.add_task(save_event, person_of(request), "address", WA.address_event(None, "no_address"))
        return fail("no_address", 503)
    background.add_task(save_event, person_of(request), "address", WA.address_event(res))
    return res


@app.post("/api/alert")
def alert_log(request: Request, background: BackgroundTasks, body: dict = Body(...)):
    """v2.5.2 내릴 곳 알림 기록 (tasks/prd-next-card-alight-alert-v2.5.2.md FR-46): 켬·울림·끔만, 위치 없이.
    webapi.alert_event가 허용 목록의 칸만 남긴다 (좌표·정류장 이름·노선 번호는 버림). Gemini·DB를 부르지 않는다."""
    if not check_rate(RATE_HITS["alert"], client_ip(request), RATE_PER_MIN["alert"]):
        return fail("too_fast", 429)
    try:
        data = WA.alert_event(body)
    except WA.BadRequest as e:
        return fail(e.code, 400)
    background.add_task(save_event, person_of(request), "alert", data)
    return {"ok": True}


@app.post("/api/live")
def live(request: Request, background: BackgroundTasks, body: dict = Body(...)):
    """v2.6.1 실시간 (FR-10): 경로 카드 {date, opts, first} · 따라가는 버스 {date, track} · 정류장 {stop}.
    꺼짐·API 실패·오늘이 아님은 200 {on: false, why}. 카드에 처음 붙일 때만 개수를 기록한다 (FR-37)."""
    try:
        b = WA.live_body(body)
    except WA.BadRequest as e:
        return fail(e.code, 400)
    if not check_rate(RATE_HITS["live"], client_ip(request), RATE_PER_MIN["live"]):
        return fail("too_fast", 429)
    db = request_db()
    try:
        out = WA.live(db, b)
    except WA.BadRequest as e:
        return fail(e.code, 404 if e.code == "no_stop" else 400)
    except Exception as e:  # noqa: BLE001 — 실시간이 틀려도 화면은 시간표로 계속
        print(f"실시간 오류 {type(e).__name__}", flush=True)
        return {"on": False, "why": "down"}
    finally:
        db.con.close()
    if b["kind"] == "cards" and b["first"] and out.get("why") != "off":
        background.add_task(save_event, person_of(request), "live", WA.live_event(out))
    return out


@app.post("/api/places")
def places(body: PlacesIn, request: Request):
    """이름 → 정류장 묶음 + 카카오 장소 (v2.2 4-8절). 입력 중 글자마다 불리므로 저장하지 않는다."""
    if not check_rate(RATE_HITS["places"], client_ip(request), RATE_PER_MIN["places"]):
        return fail("too_fast", 429)
    try:
        return WA.places(STATE["db"], body.q, body.lat, body.lon, body.lang)
    except WA.BadRequest as e:
        return fail(e.code, 400)


@app.post("/api/route")
def route(body: RouteIn, request: Request, background: BackgroundTasks):
    """출발·도착 끝점 → 경로 (v2.2 4-9절). Gemini 없음, 질문 수·하루 한도에 안 셈. 공개 서버는 서버 시각."""
    when = body.when.model_dump() if body.when else None
    db = request_db()
    try:
        try:
            o, d = WA.endpoint(body.origin.model_dump()), WA.endpoint(body.destination.model_dump())
            w = WA.when_of(when, db.now)  # v2.2.2: 출발/도착 시각
        except WA.BadRequest as e:
            return fail(e.code, 400)
        if not check_rate(RATE_HITS["route"], client_ip(request), RATE_PER_MIN["route"]):
            return fail("too_fast", 429)
        try:
            out, o, d = WA.route(db, {"origin": body.origin.model_dump(), "destination": body.destination.model_dump(), "when": when})
        except Exception as e:  # noqa: BLE001
            print(f"길찾기 오류 {type(e).__name__}", flush=True)
            background.add_task(save_event, person_of(request), "route", WA.route_event(o, d, None, body.lang, "failed", w))
            return fail("failed", 500)
    finally:
        db.con.close()
    background.add_task(save_event, person_of(request), "route", WA.route_event(o, d, out, body.lang, when=w))
    return out


@app.post("/api/reset")
def reset():
    return {"ok": True}


def client_ip(request: Request) -> str:
    # Cloud Run은 X-Forwarded-For 맨 뒤에 실제 접속 주소를 붙인다 (앞쪽 값은 보낸 사람이 지어낼 수 있음)
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[-1].strip()
    return fwd or (request.client.host if request.client else "?")


def check_limit(client: str) -> str | None:
    """한 사람 횟수 제한 + (서버가 켜져 있는 동안의) 전체 한도. 넘으면 오류 코드 (ERRORS)."""
    now = time.time()
    key = hashlib.sha256((SALT + client).encode()).hexdigest()[:16]
    with LIMIT_LOCK:
        day = now - 86400
        TOTAL[:] = [t for t in TOTAL if t > day]
        for k in [k for k, v in HITS.items() if v[-1] <= day]:
            del HITS[k]
        xs = [t for t in HITS.get(key, []) if t > day]
        if len(TOTAL) >= DAILY_CAP:
            return "daily_all"
        if len(xs) >= PER_DAY:
            return "per_person"
        if sum(t > now - 60 for t in xs) >= PER_MIN:
            return "too_fast"
        HITS[key] = xs + [now]
        TOTAL.append(now)
    return None


def in_jeju(lat: float | None, lon: float | None) -> tuple[float, float] | None:
    return (lat, lon) if lat is not None and lon is not None and 32.9 < lat < 34.0 and 125.9 < lon < 127.2 else None


PHONE_RE = re.compile(r"(?<!\d)(?:\+?82[-. ]?)?0?1[016789][-. ]?\d{3,4}[-. ]?\d{4}(?!\d)|(?<!\d)0\d{1,2}[-. ]\d{3,4}[-. ]\d{4}(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def mask_pii(text: str) -> str:
    """동의 없이 저장하므로 질문·답에 적힌 전화번호·이메일은 가리고 저장한다 (버스 번호·시각은 그대로)."""
    return PHONE_RE.sub("[전화번호]", EMAIL_RE.sub("[이메일]", text))


def hide_coords(args: dict) -> dict:
    """도구 인자에 들어간 좌표는 저장하지 않는다."""
    return {k: "(좌표)" if k in ("lat", "lon") or re.search(r"3[23]\.\d+\s*,\s*12[67]\.\d+", str(v)) else v for k, v in args.items()}


class WebAgent(A.Agent):
    """화면용 에이전트. 답을 만드는 방법은 agent.py 그대로이고, Gemini를 부르는 것만 다르다:
    사람이 기다리므로 한 번에 15초까지, 오류면 1·2·4초 뒤 다시 (agent.py는 시간 제한 없이 10~90초씩 다섯 번).

    예비 모델: 기본 모델(LLM_MODEL)이 오류를 내면(503 붐빔·429 한도·시간 초과 등) 기다리지 않고 예비 모델
    (LLM_FALLBACK_MODEL)로 넘어가 이 질문을 끝까지 그 모델로 답하고, COOL_SEC 동안은 새 질문도 예비 모델로 시작한다.
    2026-12-08 gemini-3.1-flash-lite가 몇 시간째 '503 high demand'만 돌려주어 모든 질문이 실패한 뒤 넣었다.
    어느 모델이 답했는지는 저장 기록의 model에, 예비 모델을 썼으면 usage.fallback_from에 남는다."""
    TIMEOUT_MS, WAITS, COOL_SEC = 15_000, (1, 2, 4), 300
    primary_down_until = 0.0  # 모든 질문이 함께 보는 값 (time.monotonic 기준)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.primary = self.model
        fb = env("LLM_FALLBACK_MODEL", FALLBACK_MODEL)
        self.fallback = fb if fb and fb != self.primary else None
        if self.fallback and time.monotonic() < WebAgent.primary_down_until:
            self.model = self.fallback

    def ask(self, question: str, lang_hint: str | None = None, when: dict | None = None) -> dict:
        rec = super().ask(question, lang_hint, when)
        if self.model != self.primary and isinstance(rec.get("usage"), dict):
            rec["usage"]["fallback_from"] = self.primary
        return rec

    def _generate(self, contents, force_tool: bool = False):
        types = self.types
        system, tools = self._setup()  # v2.6.1: 실시간을 쓰는 질문이면 도구·규칙이 더 있음
        cfg = types.GenerateContentConfig(system_instruction=system + "\n\n" + self._context(), tools=tools,
                                          automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        if force_tool:
            cfg.tool_config = types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY"))
        if self.temperature is not None:
            cfg.temperature = self.temperature
        cfg.http_options = types.HttpOptions(timeout=self.TIMEOUT_MS)
        attempt = 0
        while True:
            try:
                return self.client.models.generate_content(model=self.model, contents=contents, config=cfg)
            except Exception as e:  # noqa: BLE001
                # 상태 번호(503, 429 …)까지 남긴다. Gemini의 오류 글에는 질문이 들어 있지 않지만 길게 찍지 않는다
                why = f"Gemini 오류 {type(e).__name__} {getattr(e, 'code', '') or ''} {getattr(e, 'status', '') or ''}".rstrip()
                if self.fallback and self.model != self.fallback:
                    WebAgent.primary_down_until = time.monotonic() + self.COOL_SEC
                    print(f"{why} ({self.model}), 예비 모델 {self.fallback}로", flush=True)
                    self.model = self.fallback
                    continue
                if attempt == len(self.WAITS):
                    print(f"{why} ({self.model}), 포기", flush=True)
                    raise
                print(f"{why} ({self.model}), {self.WAITS[attempt]}초 뒤 다시", flush=True)
                time.sleep(self.WAITS[attempt])
                attempt += 1


def request_db() -> busdb.BusDB:
    """질문 하나만 쓰는 DB 사본: 정류소·탐색망은 함께 쓰고, DB 연결·기준 시각·위치는 따로 (질문을 동시에 처리).
    다 쓰면 con.close()."""
    c = copy.copy(STATE["db"])
    c.con = sqlite3.connect(busdb.DB.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
    c.now, c.location = RT.clock(), None
    return c


def make_agent(db: busdb.BusDB, loc, history: list[Turn]) -> A.Agent:
    ag = WebAgent(db=db, location=loc)
    T = ag.types
    for t in history:
        ag.history += [T.Content(role="user", parts=[T.Part(text=t.q)]), T.Content(role="model", parts=[T.Part(text=t.a)])]
    return ag


@app.post("/api/chat")
def chat(body: Chat, request: Request):
    msg = body.message.strip()
    if not msg:
        return fail("empty", 400)
    try:  # v2.2.2: 화면에서 정한 시각 (틀리면 질문 수에 세기 전에 돌려보냄)
        when = WA.when_of(body.when.model_dump() if body.when else None, datetime.now())
    except WA.BadRequest as e:
        return fail(e.code, 400)
    limited = check_limit(client_ip(request))
    if limited:
        return fail(limited, 429)
    store: Store = STATE["store"]
    if store.take_quota(DAILY_CAP) is False:
        return fail("daily_all", 429)
    if not SLOTS.acquire(timeout=15):
        return fail("busy", 503)
    db = None
    try:
        db = request_db()
        ag = make_agent(db, in_jeju(body.lat, body.lon), body.history)
        rec = ag.ask(msg, body.lang_hint, when)
    except Exception as e:  # noqa: BLE001 — 자세한 내용은 서버 기록에만 (질문 글은 찍지 않음)
        print(f"오류 {type(e).__name__}", flush=True)
        return fail("failed", 500)
    finally:
        if db is not None:
            db.con.close()
        SLOTS.release()
        if B.sim.cache_info().currsize > MAX_SIM_CACHE:
            for fn in (B.sim, B.name_variants, B.name_variants_split):
                fn.cache_clear()
    # 모든 질문을 저장한다 (동의 확인 없이, 화면에 안내만). 이름·IP·좌표는 저장하지 않고 전화번호·이메일은 가린다
    answer_id = None
    qa_id = str(uuid.uuid4())
    person = hashlib.sha256((SURVEY_SALT + body.session).encode()).hexdigest()[:10]
    if store.save_qa({
            "id": qa_id, "person": person, "question": mask_pii(msg), "answer": mask_pii(rec["answer"][:8000]),
            "has_location": ag.location is not None, "realtime": bool(rec.get("realtime")), "turn": len(body.history) + 1,
            "tools": [{"tool": c["tool"], "args": hide_coords(c["args"])} for c in rec["tool_calls"]],
            "guard_rejected": bool(rec.get("guard_rejected")), "model": rec["model"], "sec": rec["sec"],
            # 코드 버전(agent.VERSION)과 Cloud Run 리비전: E3 질문을 버전별로 나누기 위해 (DESIGN_v2.1.md C3)
            "usage": {**rec["usage"], "revision": env("K_REVISION")}}):
        answer_id = qa_id
    return {"answer_id": answer_id, "answer": rec["answer"], "lang": rec.get("lang", "ko"), "now": rec["now"], "sec": rec["sec"],
            "usage": rec["usage"], "map": rec["map"], "tools": [{"tool": c["tool"]} for c in rec["tool_calls"]]}


@app.post("/api/feedback")
def feedback(body: Feedback):
    got = STATE["store"].save_feedback(str(body.id), body.rating, body.comment.strip())
    if got in ("ok", "dup"):
        return {"ok": True}
    return JSONResponse({"error": "의견을 저장하지 못했습니다"}, 400 if got == "missing" else 503)
