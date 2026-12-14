"""제주 버스 실시간 정보 (공공 오픈API busopen.jeju.go.kr, 인증키 없음, http만 됨) — v2.6.1 (tasks/prd-realtime-bus-v2.6.1.md 4-1).

- arrivals(정류장 번호)   그 정류장으로 오는 차: 노선 변형마다 다음 차 한 대 (BusArrives)
- positions(변형 번호)    그 변형을 지금 다니는 차와 다음 정류장 순번 (BusLocation)
- gather([...])           여러 곳을 함께, 정한 시간 안에 온 것만
- status()                off | wait | ok | fail

BUS_REALTIME=1일 때만 켜진다. 꺼져 있으면 API를 한 번도 부르지 않는다.

2026-12-14에 재어 안 것 (PRD 1-2)
- 약 30초마다 새로 계산되고, 받을 때 이미 1분쯤 묵어 있다 → 도착 시각은 '지금 + 남은 분'이 아니라 calcDate + predictTravTm
- 몇 년 묵은 줄이 섞여 있다 → 5분 넘은 줄은 버린다
- 위치는 정류장 단위다 (GPS 없음). 순번은 지나온 곳이 아니라 '지금 가고 있는 다음 정류장'
- 두 서비스의 차는 번호 끝 네 자리가 같다 (만든 예: arrvVhId 7009001 ↔ 번호판 …9001)

번호판·차 번호는 이 파일 밖으로 나가지 않는다: 밖에는 서버가 켜질 때마다 바뀌는 열쇠로 만든 임의 번호(Position.id, Arrival.id)만 준다.

BUS_RT_REPLAY=파일[@HH:MM:SS]  개발용: API 대신 scripts/measure_rt.py가 녹화한 파일을 시각 차례로 준다 (clock()도 녹화한 때로 흐름)

확인:  BUS_REALTIME=1 python -I -X utf8 scripts/realtime.py arrivals 405000124
       BUS_REALTIME=1 python -I -X utf8 scripts/realtime.py positions 405136521
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

BASE = "http://busopen.jeju.go.kr/OpenAPI/service/bis/"
KST = timezone(timedelta(hours=9))
MAX_AGE_MIN, MAX_AHEAD_MIN = 5, 2    # calcDate가 이보다 오래됐거나 미래면 버린다
CACHE_SEC, STALE_SEC = 20, 60        # 같은 것은 20초 안에 다시 묻지 않음 / 한도에 걸리면 60초 안의 것은 그냥 준다
TIMEOUT = (2, 4)                     # 연결, 읽기 (초)
PER_SEC, BURST = 5, 15               # 서버 전체에서 1초에 5번까지, 한꺼번에는 15번까지 (경로 카드 한 벌의 정류장이 최대 9곳)
FAILS, REST_SEC = 3, 60              # 세 번 잇달아 실패하면 60초 쉼
MAX_BYTES = 3_000_000                # 이보다 큰 응답은 읽지 않는다 (보통 수십 KB)
_SALT = secrets.token_bytes(16)      # 차의 임의 번호용, 메모리에만


class RealtimeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Arrival:
    route_id: str
    eta: datetime                    # 도착 예정 (한국 시간)
    left: int                        # 남은 정류장 수
    ord: int                         # 이 변형에서 이 정류장의 순번
    calc: datetime                   # 계산한 때
    id: str                          # 차의 임의 번호
    tail: str = field(repr=False, default="")  # 차 번호 끝 네 자리 (서버 안에서 위치와 이을 때만)


@dataclass(frozen=True)
class Position:
    route_id: str
    ord: int                         # 지금 가고 있는 정류장의 순번
    low: bool | None                 # 저상버스 (모르면 None)
    n_stops: int
    id: str
    tail: str = field(repr=False, default="")


def enabled() -> bool:
    return os.getenv("BUS_REALTIME", "").strip() == "1"


# ---------- 녹화 재생 (개발용, FR-6) ----------
class Replay:
    """measure_rt.py가 녹화한 파일. now()는 녹화한 때부터 실제 빠르기로 흐른다."""

    def __init__(self, spec: str):
        path, _, at = spec.partition("@")
        self.rows: dict[tuple[str, str], list[tuple[datetime, list]]] = defaultdict(list)
        first = None
        with open(path, encoding="utf-8") as f:
            for text in f:
                if text.strip():
                    r = json.loads(text)
                    t = datetime.fromisoformat(r["t"])
                    first = first or t
                    self.rows[(r["svc"], r["key"])].append((t, r["items"]))
        if first is None:
            raise ValueError("빈 녹화 파일")
        self.start = datetime.combine(first.date(), datetime.strptime(at, "%H:%M:%S").time()) if at else first
        self.t0 = time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=time.monotonic() - self.t0)

    def get(self, svc: str, key: str) -> tuple[list, datetime]:
        now = self.now()
        got = [x for x in self.rows.get((svc, key), []) if x[0] <= now]
        return (got[-1][1], got[-1][0]) if got else ([], now)


_replay: Replay | None = None


def replay() -> Replay | None:
    global _replay
    spec = os.getenv("BUS_RT_REPLAY", "").strip()
    if spec and _replay is None:
        _replay = Replay(spec)
    return _replay if spec else None


def clock() -> datetime:
    """지금 (한국 시간, 시간대 표시 없음). 재생 중이면 녹화한 때."""
    r = replay()
    return r.now() if r else datetime.now(KST).replace(tzinfo=None)


# ---------- 부르기: 캐시 · 같은 것은 한 요청만 · 한도 · 쉬기 (FR-5) ----------
_lock = threading.Lock()
_cache: dict[tuple[str, str], tuple[float, list, datetime]] = {}  # 열쇠 → (받은 때, 줄들, 받은 시각)
_flight: dict[tuple[str, str], threading.Event] = {}
_state = {"fails": 0, "rest_until": 0.0, "last_ok": None, "tokens": float(BURST), "at": time.monotonic()}
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="rt")


def _take_token() -> bool:  # _lock을 쥔 채로
    now = time.monotonic()
    _state["tokens"] = min(float(BURST), _state["tokens"] + (now - _state["at"]) * PER_SEC)
    _state["at"] = now
    if _state["tokens"] < 1:
        return False
    _state["tokens"] -= 1
    return True


def _request(svc: str, param: str, key: str) -> list[dict]:
    """API 한 번. 줄마다 {태그: 글}. 값은 모두 바깥 글이므로 쓰는 쪽에서 숫자·번호로 바꿔 본 것만 쓴다."""
    with requests.get(BASE + svc, params={param: key}, timeout=TIMEOUT, stream=True) as r:
        r.raise_for_status()
        body = b""
        for part in r.iter_content(65536):
            body += part
            if len(body) > MAX_BYTES:
                raise ValueError("응답이 너무 큼")
    if b"<!DOCTYPE" in body[:2000] or b"<!ENTITY" in body:
        raise ValueError("뜻밖의 응답")
    root = ET.fromstring(body)
    if root.findtext(".//resultCode") not in (None, "00"):
        raise ValueError("오류 코드")
    return [{c.tag: c.text for c in it} for it in root.iter("item")]


def _get(svc: str, param: str, key: str) -> tuple[list[dict], datetime]:
    """(줄들, 받은 시각). 못 받으면 RealtimeError."""
    if not enabled():
        raise RealtimeError("off")
    rp = replay()
    if rp:
        _state["last_ok"] = rp.now()
        return rp.get(svc, key)
    k = (svc, key)
    with _lock:
        hit, now = _cache.get(k), time.monotonic()
        if hit and now - hit[0] < CACHE_SEC:
            return hit[1], hit[2]
        other = _flight.get(k)
        if other is None:
            if now < _state["rest_until"] or not _take_token():
                if hit and now - hit[0] < STALE_SEC:
                    return hit[1], hit[2]
                raise RealtimeError("rest" if now < _state["rest_until"] else "busy")
            ev = _flight[k] = threading.Event()
    if other is not None:  # 같은 것을 먼저 물은 요청이 끝나기를 기다려 그 답을 쓴다
        other.wait(sum(TIMEOUT) + 1)
        with _lock:
            hit = _cache.get(k)
        if hit and time.monotonic() - hit[0] < CACHE_SEC:
            return hit[1], hit[2]
        raise RealtimeError("down")
    try:
        items = _request(svc, param, key)
        with _lock:
            if len(_cache) > 500:
                _cache.clear()
            got = clock()
            _cache[k] = (time.monotonic(), items, got)
            _state.update(fails=0, last_ok=got)
        return items, got
    except Exception as e:  # noqa: BLE001 — 연결·시간 초과·깨진 XML 모두 '실시간 없음'으로
        with _lock:
            _state["fails"] += 1
            if _state["fails"] >= FAILS:
                _state["rest_until"] = time.monotonic() + REST_SEC
                _state["fails"] = 0
                print(f"실시간 API {FAILS}번 잇달아 실패 ({type(e).__name__}), {REST_SEC}초 쉼", flush=True)
        raise RealtimeError("down") from e
    finally:
        with _lock:
            _flight.pop(k, None)
        ev.set()


def _tail(v) -> str:
    d = "".join(c for c in str(v or "") if c.isdigit())
    return d[-4:] if len(d) >= 4 and d.strip("0") else ""


def _vid(route_id: str, tail: str) -> str:
    """화면과 주고받는 차 번호: 변형 번호 + 임의 8자. 서버가 다시 켜지면 바뀐다."""
    return f"{route_id}-{hmac.new(_SALT, (route_id + tail).encode(), hashlib.sha256).hexdigest()[:8]}"


def same_vehicle(vid: str, x: Position) -> bool:
    """vid(다른 변형에서 만든 번호)가 이 차인가: 왕복 회차는 돌아 나올 때 변형 번호가 바뀐다."""
    return hmac.compare_digest(_vid(vid.split("-")[0], x.tail), vid)


def arrivals(station_id: str) -> list[Arrival]:
    """그 정류장으로 오고 있는 차, 이른 차례. 묵은 줄·차가 없는 줄·깨진 줄은 뺀다 (FR-2, FR-3)."""
    items, _ = _get("BusArrives", "station", station_id)
    now, out = clock(), []
    for x in items:
        tail = _tail(x.get("arrvVhId"))
        if not tail or not str(x.get("routeId") or "").isdigit():
            continue
        try:
            calc = datetime.fromisoformat(x["calcDate"])
            calc = calc.astimezone(KST).replace(tzinfo=None) if calc.tzinfo else calc
            age = (now - calc).total_seconds() / 60
            mins, left, ord_ = int(x["predictTravTm"]), int(x["leftStation"]), int(x["stationOrd"])
        except (KeyError, TypeError, ValueError):
            continue
        if not -MAX_AHEAD_MIN <= age <= MAX_AGE_MIN or not 0 <= mins <= 300 or not 0 <= left <= 300:
            continue
        rid = x["routeId"]
        out.append(Arrival(rid, calc + timedelta(minutes=mins), left, ord_, calc, _vid(rid, tail), tail))
    return sorted(out, key=lambda a: a.eta)


def positions(route_id: str) -> tuple[list[Position], datetime]:
    """(그 변형을 다니는 차들, 받은 시각). 이 API에는 계산 시각이 없다."""
    items, got = _get("BusLocation", "route", route_id)
    out = []
    for x in items:
        tail = _tail(x.get("plateNo"))
        if not tail or x.get("routeId") != route_id:
            continue
        try:
            ord_ = int(x["stationOrd"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append(Position(route_id, ord_, {"Y": True, "N": False}.get(x.get("lowPlateTp")), len(items), _vid(route_id, tail), tail))
    return out, got


def gather(fn, keys, timeout: float = 3.0) -> tuple[dict, int]:
    """fn(열쇠)를 함께 불러 timeout초 안에 온 것만 → ({열쇠: 값}, 실패 수). 늦게 온 것은 버리지 않고 캐시에 남는다."""
    keys = list(dict.fromkeys(keys))
    fs = {_pool.submit(fn, k): k for k in keys}
    done, late = wait(fs, timeout=timeout)
    out, bad = {}, len(late)
    for f in done:
        try:
            out[fs[f]] = f.result()
        except RealtimeError:
            bad += 1
    return out, bad


def status() -> dict:
    if not enabled():
        return {"state": "off", "last_ok": None}
    with _lock:
        last, resting, fails = _state["last_ok"], time.monotonic() < _state["rest_until"], _state["fails"]
    state = "fail" if resting or fails else ("ok" if last else "wait")
    return {"state": state, "last_ok": f"{last:%H:%M:%S}" if last else None}


def warm(station_id: str) -> None:
    """서버가 켜질 때 뒤에서 한 번 불러 본다 (FR-4: 켜지는 것을 막지 않음)."""
    if not enabled():
        return

    def go():
        try:
            n = len(arrivals(station_id))
            print(f"실시간 API 열림 (정류장 하나, 오는 차 {n}대)", flush=True)
        except RealtimeError as e:
            why = type(e.__cause__).__name__ if e.__cause__ else str(e)
            print(f"실시간 API 안 열림 ({why})", flush=True)
    _pool.submit(go)


if __name__ == "__main__":
    for row in (lambda r: r[0] if isinstance(r, tuple) else r)({"arrivals": arrivals, "positions": positions}[sys.argv[1]](sys.argv[2])):
        print(row)
