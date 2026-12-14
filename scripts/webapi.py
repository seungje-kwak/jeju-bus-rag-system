"""v2.2 화면 기능 API의 계산 (tasks/prd-origin-dest-walk-v2.2.md 4-5·4-8·4-9·4-13절).

공개 서버(server.py, FastAPI)와 로컬 서버(web.py, 표준 라이브러리)가 함께 쓴다. 서버는 받기·횟수 제한·저장만.
- address(lat, lon)        좌표 → 주소 (카카오, 메모리 캐시)
- places(db, q, lat, lon, lang)  이름 → 정류장 묶음 + 장소 (v2.3.2: 외국어 검색어는 사전·관광정보 목록, 항목마다 names)
- route(db, body)          출발·도착 끝점 (+ v2.2.2 when: 출발/도착 시각) → plan_trip 결과 (Gemini 없음)
- when_of(x, now)          화면에서 정한 시각 검사 (v2.2.2 tasks/prd-questions-time-lang-v2.2.2.md 4-10절)
- *_event(...)             events 표에 남길 값 (좌표·주소·검색어 없이)
- alert_event(x)           v2.5.2 내릴 곳 알림 기록 검사 (허용 칸만, 위치 없이)
- live_body(x), live(db, b) v2.6.1 실시간: 경로 카드 · 따라가는 버스 · 정류장 (tasks/prd-realtime-bus-v2.6.1.md FR-10)
모두 Gemini를 부르지 않는다. 좌표·검색어는 찍지 않는다.
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta

import kakao
import names as N

JEJU = (32.9, 34.0, 125.9, 127.2)        # in_jeju와 같은 범위 (위도 최소·최대, 경도 최소·최대)
ADDR_CACHE_MAX = 2000
LABEL_MAX = 60
HOWS = {"gps", "map", "stop", "search"}  # 화면에서 끝점을 정한 방법
PICKS = {"recent", "fav"}  # v2.5.1: 최근·자주 가는 곳 목록에서 골랐음 (사용 기록에만)
ALERT_ACTS = {"on", "fire", "off"}  # v2.5.2: 내릴 곳 알림 기록 (위치 없이)
ALERT_STAGES = {"prev", "at"}
ALERT_WHY = {"user", "route", "denied", "done", "long"}
LANGS = ("ko", "en", "zh", "ja")
LIVE_OPTS, LIVE_LEGS = 3, 3   # v2.6.1: 한 번에 묻는 경로 카드·버스 단계 수
WHEN_DAYS = 7        # v2.2.2: 오늘부터 7일 뒤까지
WHEN_PAST_MIN = 10   # 이보다 더 지난 시각이면 past_time
_ADDR: OrderedDict = OrderedDict()
_ADDR_LOCK = threading.Lock()


class BadRequest(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code  # bad_request | out_of_area | past_time


def point(lat, lon) -> tuple[float, float]:
    """숫자 좌표 검사. 형식이 틀리면 bad_request, 제주 밖이면 out_of_area."""
    if isinstance(lat, bool) or isinstance(lon, bool):
        raise BadRequest("bad_request")
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        raise BadRequest("bad_request") from None
    if la != la or lo != lo:  # NaN
        raise BadRequest("bad_request")
    if not (JEJU[0] < la < JEJU[1] and JEJU[2] < lo < JEJU[3]):
        raise BadRequest("out_of_area")
    return round(la, 6), round(lo, 6)


def _clean(s, n: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", str(s or "")).strip()[:n]


# ---------- 주소 ----------
def address(lat, lon) -> dict:
    """{lat, lon, road, jibun, building, region}. 카카오 키가 없거나 오류면 RuntimeError."""
    la, lo = point(lat, lon)
    key = (round(la, 4), round(lo, 4))  # 약 11m
    with _ADDR_LOCK:
        hit = _ADDR.get(key)
        if hit is not None:
            _ADDR.move_to_end(key)
    if hit is None:
        if not kakao.available():
            raise RuntimeError("카카오 키 없음")
        hit = kakao.reverse(la, lo)
        with _ADDR_LOCK:
            _ADDR[key] = hit
            while len(_ADDR) > ADDR_CACHE_MAX:
                _ADDR.popitem(last=False)
    return {"lat": la, "lon": lo, **hit}


def address_event(res: dict | None, error: str | None = None) -> dict:
    """시·동 이름과 주소가 있었는지만 (좌표·도로명·지번·건물 없이)."""
    if not res:
        return {"region": None, "found": False, "error": error}
    return {"region": res.get("region"), "found": bool(res.get("road") or res.get("jibun")), "error": error}


# ---------- 장소·정류장 이름 검색 ----------
PLACE_STOPS, PLACE_MAX = 3, 5
KIND_KO = {"airport": "공항", "port": "항구", "terminal": "버스터미널", "public": "공공기관", "hospital": "병원", "school": "학교",
           "market": "시장", "sight": "관광지", "culture": "문화시설", "leisure": "레포츠", "shopping": "쇼핑", "hotel": "숙박"}


def _place_names(nm, p: dict) -> dict:
    """사전·관광정보 장소의 {en, zh, ja: {t, k, d}} — 그 언어 이름이 없으면 규칙 번역."""
    return {lang: {"t": p[lang], "k": p["ko"], "d": None} if p.get(lang) else N.translate(p["ko"], lang) for lang in N.LANGS}


def places(db, q, lat=None, lon=None, lang=None) -> dict:
    """v2.2 4-8 + v2.3.2 4-7 (FR-31 ~ 38). 검색어 글자로 종류를 정한다: 한글 ko · 가나 ja · 한자 zh(화면 ja면 ja) · 라틴 en.
    ko: 정류장 묶음 + 카카오. en: 사전·관광정보 장소 → 정류장 번역 이름 → 카카오. zh·ja: 사전·관광정보 장소 → 정류장 (카카오 없음).
    항목마다 names = {en, zh, ja: {t, k, d}}."""
    q = _clean(q, 50)
    if not q:
        raise BadRequest("bad_request")
    near = None
    if lat is not None and lon is not None:
        try:
            near = point(lat, lon)
        except BadRequest:
            near = None  # 지도 가운데가 제주 밖이어도 검색은 제주 범위로
    nm = db.names()
    script = N.script_of(q, lang if lang in ("ko", "en", "zh", "ja") else None)
    if script == "ko":
        groups = db._station_groups(q, 0.6, PLACE_STOPS)
        hits_places = []  # [(점수, 사전·관광정보 장소)]
    else:
        found = nm.search(q, script, PLACE_MAX)
        scores = {n: s for s, k in found["stops"] for n in nm.by_k.get(k, [])}  # 점수 순 (dict는 넣은 차례)
        groups = db.groups_named(list(scores), PLACE_STOPS, scores)
        hits_places = found["places"]
    stops = [{"name": g["name"], "station_ids": g["station_ids"][:20], "lat": round(g["lat"], 6), "lon": round(g["lon"], 6),
              "routes": g["routes"][:6], "score": g["score"], "names": nm.names_of(g["name"])} for g in groups]
    out = {"q": q, "stops": stops, "places": [], "kakao_ok": True}
    for sc, p in hits_places:  # score: 화면이 정류장·장소 중 무엇을 먼저 보일지 정할 때 (카카오 장소에는 없음)
        out["places"].append({"name": p["ko"], "address": p.get("addr", ""), "category": KIND_KO.get(p["kind"], ""),
                              "lat": round(p["lat"], 6), "lon": round(p["lon"], 6), "score": round(sc, 3), "names": _place_names(nm, p)})
    if script in ("ko", "en"):
        if kakao.available():
            try:
                for p in kakao.search(q, size=PLACE_MAX, near=near, by_distance=False):
                    same = any(x["name"] == p["name"] or N._hav(x["lat"], x["lon"], p["lat"], p["lon"]) <= 50 for x in out["places"])
                    if not same and len(out["places"]) < PLACE_MAX:
                        out["places"].append({"name": p["name"], "address": p["address"], "category": p["category"],
                                              "lat": round(p["lat"], 6), "lon": round(p["lon"], 6), "names": nm.names_of(p["name"])})
            except Exception:  # noqa: BLE001 — 검색어는 찍지 않음
                out["kakao_ok"] = False
        else:
            out["kakao_ok"] = False
    out["places"] = out["places"][:PLACE_MAX]
    if script in ("zh", "ja") and not out["stops"] and not out["places"]:
        out["hint"] = "foreign_none"
    return out


def names_table(db, lang) -> dict:
    """GET /api/names?lang=en|zh|ja (FR-39): {lang, v, names: {한국어 정류장 이름: [t, k, d]}}. ko·모르는 값이면 bad_request."""
    if lang not in N.LANGS:
        raise BadRequest("bad_request")
    nm = db.names()
    return {"lang": lang, "v": nm.v, "names": nm.export(lang)}


# ---------- v2.2.2 시각 ----------
def when_of(x, now: datetime) -> dict | None:
    """화면에서 정한 시각 {mode, date, time} 검사 → {mode, date, time, day} 또는 None(지금 출발).
    날짜는 오늘 ~ 7일 뒤, 시각은 00:00 ~ 23:59, 10분 넘게 지난 시각은 past_time."""
    if x is None:
        return None
    if not isinstance(x, dict):
        raise BadRequest("bad_request")
    mode = x.get("mode")
    if mode in (None, "now"):
        return None
    if mode not in ("depart", "arrive"):
        raise BadRequest("bad_request")
    date, tm = str(x.get("date") or ""), str(x.get("time") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", tm):
        raise BadRequest("bad_request")
    try:
        d = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise BadRequest("bad_request") from None
    day = (d - now.date()).days
    if day > WHEN_DAYS:
        raise BadRequest("bad_request")
    if datetime.combine(d, datetime.strptime(tm, "%H:%M").time()) < now - timedelta(minutes=WHEN_PAST_MIN):
        raise BadRequest("past_time")
    return {"mode": mode, "date": date, "time": tm, "day": day}


def when_event(w: dict | None) -> dict:
    """사용 기록용: 날짜는 '며칠 뒤'로만."""
    return {"mode": "now"} if not w else {"mode": w["mode"], "day": w["day"], "time": w["time"]}


# ---------- 길찾기 ----------
def endpoint(x) -> dict:
    """화면의 끝점 {lat, lon, label?, how?, stations?} 검사 → plan_trip에 넘길 dict (+ how)."""
    if not isinstance(x, dict):
        raise BadRequest("bad_request")
    la, lo = point(x.get("lat"), x.get("lon"))
    sts = x.get("stations") or []
    if not isinstance(sts, list) or len(sts) > 20 or any(not re.fullmatch(r"\d{9}", str(s)) for s in sts):
        raise BadRequest("bad_request")
    how, pick = str(x.get("how") or ""), str(x.get("pick") or "")
    return {"lat": la, "lon": lo, "label": _clean(x.get("label"), LABEL_MAX) or None, "how": how if how in HOWS else "map",
            "stations": [str(s) for s in sts], "pick": pick if pick in PICKS else None}


def route(db, body: dict) -> tuple[dict, dict, dict]:
    """→ (응답, 출발 끝점, 도착 끝점). db는 요청마다 쓰는 사본 (기준 시각 db.now).
    v2.2.2: body.when이 있으면 그 날짜의 출발 시각(depart) 또는 도착 시각(arrive) 기준. 응답의 when은 쓴 기준."""
    if not isinstance(body, dict):
        raise BadRequest("bad_request")
    o, d = endpoint(body.get("origin")), endpoint(body.get("destination"))
    w = when_of(body.get("when"), db.now)
    t0 = time.perf_counter()
    # pick은 기록에만 (plan_trip에 섞지 않음, v2.5.1 FR-33)
    oo = {k: v for k, v in {**o, "label": o["label"] or "출발"}.items() if k != "pick"}
    dd = {k: v for k, v in {**d, "label": d["label"] or "도착"}.items() if k != "pick"}
    if w is None:
        res = db.plan_trip(oo, dd, depart_at=f"{db.now:%H:%M}", date=db.now.date().isoformat())
    elif w["mode"] == "depart":
        res = db.plan_trip(oo, dd, depart_at=w["time"], date=w["date"])
    else:
        res = db.plan_trip(oo, dd, arrive_by=w["time"], date=w["date"])
    sec = round(time.perf_counter() - t0, 2)
    return {"result": res, "now": f"{db.now:%Y-%m-%d %H:%M}", "sec": sec,
            "when": {k: v for k, v in w.items() if k != "day"} if w else {"mode": "now"}}, o, d


def route_event(o: dict | None, d: dict | None, out: dict | None, lang: str = "", error: str | None = None,
                when: dict | None = None) -> dict:
    """길찾기 기록: 끝점을 정한 방법, 정류장·검색한 장소 이름(지도·내 위치로 정한 곳은 이름도 없이), 찾은 경로 요약."""
    def ep(e):
        if not e:
            return None
        x = {"how": e["how"], "name": e["label"] if e["how"] in ("stop", "search") else None, "stations": len(e["stations"])}
        if e.get("pick"):  # v2.5.1 FR-33: 최근·자주 목록에서 고른 곳
            x["pick"] = e["pick"]
        return x
    ev = {"from": ep(o), "to": ep(d), "lang": lang if lang in ("ko", "en", "zh", "ja") else None, "error": error,
          "when": when_event(when)}
    if out:
        r = out["result"]
        opts = r.get("options") or []
        ev.update(straight_km=r.get("straight_km"), n_options=len(opts), walk_only=bool(r.get("walk_min") and not opts),
                  walk_basis=r.get("walk_basis"), sec=out["sec"])
        if opts:
            b = opts[0]
            ev["best"] = {"wait_min": b.get("wait_min"), "total_min": b["total_min"], "transfers": b["transfers"], "routes": b["routes"]}
            if "slack_min" in b:
                ev["best"]["slack_min"] = b["slack_min"]
        if r.get("no_route"):
            ev["no_route"] = r["no_route"]["reason"]
        if r.get("late_option"):
            ev["late_min"] = r["late_option"]["late_min"]
    return ev


def stop_event(card: dict) -> dict:
    return {"station_id": card.get("station_id"), "n_routes": len(card.get("routes") or [])}


# ---------- v2.5.2 내릴 곳 알림 기록 (tasks/prd-next-card-alight-alert-v2.5.2.md FR-46) ----------
def _int_in(v, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise BadRequest("bad_request")
    return v


def _bool(v) -> bool:
    if not isinstance(v, bool):
        raise BadRequest("bad_request")
    return v


def alert_event(x) -> dict:
    """화면의 알림 기록 → events.data. 허용 목록의 칸만 새로 만든다: 좌표·정류장 이름·노선 번호는 받아도 버린다.
    on: n·vib·wake / fire: k·n·stage·late / off: why·fired. lang은 네 언어가 아니면 None."""
    if not isinstance(x, dict):
        raise BadRequest("bad_request")
    act = x.get("act")
    if act not in ALERT_ACTS:
        raise BadRequest("bad_request")
    lang = x.get("lang")
    out = {"act": act, "lang": lang if lang in LANGS else None}
    if act == "on":
        out.update(n=_int_in(x.get("n"), 1, 9), vib=_bool(x.get("vib")), wake=_bool(x.get("wake")))
    elif act == "fire":
        n = _int_in(x.get("n"), 1, 9)
        if x.get("stage") not in ALERT_STAGES:
            raise BadRequest("bad_request")
        out.update(k=_int_in(x.get("k"), 1, n), n=n, stage=x["stage"], late=_bool(x.get("late", False)))
    else:
        if x.get("why") not in ALERT_WHY:
            raise BadRequest("bad_request")
        out.update(why=x["why"], fired=_int_in(x.get("fired", 0), 0, 99))
    return out


# ---------- v2.6.1 실시간 (tasks/prd-realtime-bus-v2.6.1.md 4-2, 4-9) ----------
def _live_leg_in(x) -> dict:
    """화면의 버스 단계 {route, bs, as, bt, at, xw?} 검사. 정류장 번호 9자리, 노선 번호, 시각 HH:MM."""
    if not isinstance(x, dict):
        raise BadRequest("bad_request")
    g = {k: str(x.get(k) or "") for k in ("route", "bs", "as", "bt", "at")}
    if not re.fullmatch(r"[0-9-]{1,8}", g["route"]) or any(not re.fullmatch(r"[0-9]{9}", g[k]) for k in ("bs", "as")) \
            or any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", g[k]) for k in ("bt", "at")):
        raise BadRequest("bad_request")
    g["xw"] = _int_in(x.get("xw", 0), 0, 120)
    return g


def live_body(x) -> dict:
    """POST /api/live 몸통 검사 → {kind: cards|track|stop, …}. 셋 중 하나만."""
    if not isinstance(x, dict) or sum(k in x for k in ("opts", "track", "stop")) != 1:
        raise BadRequest("bad_request")
    if "stop" in x:
        if not re.fullmatch(r"[0-9]{9}", str(x["stop"])):
            raise BadRequest("bad_request")
        return {"kind": "stop", "stop": str(x["stop"])}
    date = str(x.get("date") or "")
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
        raise BadRequest("bad_request")
    if "track" in x:
        tr = x["track"]
        g = _live_leg_in(tr)
        vid = tr.get("id")
        if vid is not None and not re.fullmatch(r"[0-9]{9}-[0-9a-f]{8}", str(vid)):
            raise BadRequest("bad_request")
        nxt = _live_leg_in(tr["next"]) if tr.get("next") else None
        return {"kind": "track", "date": date, "leg": g, "id": vid, "walk": _int_in(tr.get("walk", 0), 0, 180), "next": nxt}
    opts = x["opts"]
    if not isinstance(opts, list) or not 1 <= len(opts) <= LIVE_OPTS:
        raise BadRequest("bad_request")
    out = []
    for o in opts:
        legs = o.get("legs") if isinstance(o, dict) else None
        if not isinstance(legs, list) or len(legs) > LIVE_LEGS:
            raise BadRequest("bad_request")
        out.append({"walk": _int_in(o.get("walk", 0), 0, 180), "egress": _int_in(o.get("egress", 0), 0, 180),
                    "legs": [_live_leg_in(g) for g in legs]})
    return {"kind": "cards", "date": date, "opts": out, "first": x.get("first") is True}


def live(db, b: dict) -> dict:
    """검사한 몸통 → 응답. 꺼짐·실패·범위 밖은 {on: false, why}. 없는 정류장은 no_stop. 차 번호·번호판은 어디에도 없다."""
    if b["kind"] == "stop":
        out = db.live_stop(b["stop"])
        if out is None:
            raise BadRequest("no_stop")
        return out
    if b["kind"] == "track":
        return db.live_track(b["date"], b["leg"], b["id"], b["walk"], b["next"])
    return db.live_options(b["date"], b["opts"])


def live_event(out: dict) -> dict:
    """실시간을 카드에 처음 붙일 때의 기록 (FR-37): 개수만 (정류장·노선·시각 없음). best_changed = 실시간으로 보면 1번 카드가 가장 좋지 않음."""
    if not out.get("on"):
        return {"on": False, "why": out.get("why")}
    opts = [o for o in out["opts"] if o]
    vs = [x["v"] for o in opts for x in o["xfers"]]
    return {"on": True, "n_opts": len(opts), "n_legs": sum(len(o["legs"]) for o in opts), "n_first": sum(bool(o["legs"] and o["legs"][0]) for o in opts),
            "n_live": sum(x is not None for o in opts for x in o["legs"]), "tight": vs.count("tight"), "miss": vs.count("miss"),
            "best_changed": bool(out["order"] and out["order"][0] != 0), "gone": sum(o["gone"] is not None for o in opts), "earlier": sum(o["earlier"] is not None for o in opts)}
