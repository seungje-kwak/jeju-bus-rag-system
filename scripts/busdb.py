"""버스 DB 도구 (DESIGN_v2.md 5장, v2.1 3-8). 에이전트가 부르는 함수들 = 사실은 전부 여기서 나온다.

search_place · find_stations · nearby_stations · station_departures · route_info · route_times · plan_trip
+ v2.1: bus_fare(노선 요금) · bus_info(공식 이용 안내 검색), plan_trip 선택지마다 요금(fare)
+ v2.1.3: stop_list · stop_card (지도 정류장 버튼과 카드, 에이전트 도구 아님 — 화면이 바로 부름)
+ v2.6.1: live_options · live_track · live_stop (화면), live_arrivals · live_buses (에이전트) — 실시간 (realtime.py, BUS_REALTIME=1일 때만)

확인용:
  python -I -X utf8 scripts/busdb.py find_stations name=제대병원
  python -I -X utf8 scripts/busdb.py station_departures station=제주대학교병원 after=14:00
  python -I -X utf8 scripts/busdb.py plan_trip origin=33.4691,126.5474 destination=제주국제공항 depart_at=14:00
  python -I -X utf8 scripts/busdb.py bus_fare route=101 board=제주국제공항 alight=성산일출봉입구
  python -I -X utf8 scripts/busdb.py bus_info query="환승 할인 시간"
  python -I -X utf8 scripts/busdb.py stop_card station_id=405000331 after=14:00
  (--now "2026-12-01 14:00" 으로 기준 시각 고정)
"""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
import sys
import threading
from collections import defaultdict
from datetime import date as Date, datetime, timedelta
from pathlib import Path

import holidays

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_db as B  # noqa: E402  (이름 유사도·줄임말 사전을 같이 쓴다)
import businfo  # noqa: E402
import fares as F  # noqa: E402
import kakao  # noqa: E402
import names as N  # noqa: E402  (v2.3.2 외국어 이름)
import planner as P  # noqa: E402
import realtime as RT  # noqa: E402  (v2.6.1 실시간)
import walknet as W  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "bus.db"
WEEKDAY_KO = "월화수목금토일"
ACCESS_RADIUS = 700
# v2.2 보행망 (tasks/prd-origin-dest-walk-v2.2.md 4-3): 출발·도착 쪽 걷기 도로 거리 단계 (예전 직선 700/1200/2000m × 1.3),
# 이보다 가까우면 버스 대신 걷기 (예전 직선 600m × 1.3)
WALK_ACCESS = (900, 1600, 2600)
WALK_SHORT = 800
_WALK_NET: dict = {}  # 보행망은 한 번만 읽어 모든 BusDB가 함께 쓴다


def walk_net():
    if "net" not in _WALK_NET:
        try:
            _WALK_NET["net"] = W.WalkNet.load()
        except Exception as e:  # noqa: BLE001 — 깨진 파일: 보행망 없이(직선 방식) 계속
            print(f"보행망을 읽지 못함 ({type(e).__name__}): 직선 거리로 계산", flush=True)
            _WALK_NET["net"] = None
    return _WALK_NET["net"]
TRANSFER_COST = 5  # 경로 정렬에서 환승 1회 = 5분
ARRIVE_WINDOW = 240  # v2.2.2 도착 기준: 도착 시각 4시간 전부터 출발을 찾는다 (섬 끝에서 끝까지 3시간 남짓)
DAY_START = 3 * 60   # 그날 운행의 시작으로 보는 시각 (경로 없음: 오늘 마지막 경로 찾기)
NEXT_DAY_FROM = 4 * 60  # 경로 없음: 다음 날 이 시각 이후 첫 경로
# v2.6.1 실시간 (tasks/prd-realtime-bus-v2.6.1.md 4-2)
LIVE_WINDOW = 60                  # 이 시간(분) 안에 타는 버스에만 실시간을 붙인다
LIVE_EARLY, LIVE_LATE = -10, 20   # 실시간 차를 시간표 회차에 맞추는 범위 (도착 예정 − 시간표, 분)
LIVE_SHOW = 3                     # 도착이 이만큼(분) 달라져야 카드의 도착 시각을 바꾼다 (그 안쪽은 '제시간')
LIVE_LEAVE_SPARE = 2              # 늦게 오는 버스에 맞춰 나설 때 남기는 여유 (분, 예측 오차 몫)
_STOP_LOCK = threading.Lock()  # 정류장 카드용 미리 계산 (_stop_maps)을 한 번만
HERE_WORDS = {"현재 위치", "현재위치", "내 위치", "내위치", "여기", "지금 위치", "current", "here"}


def hhmm(m: int | None) -> str:
    if m is None:
        return ""
    m = int(m)
    return f"{(m // 60) % 24:02d}:{m % 60:02d}" + ("(다음날)" if m >= 1440 else "")


def parse_hhmm(s: str | None) -> int | None:
    if not s:
        return None
    m = re.match(r"\s*(\d{1,2})\s*[:시]\s*(\d{1,2})?", str(s))
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2) or 0)


def norm_route(r: str) -> str:
    return re.sub(r"\s+|번|버스|노선", "", str(r or ""))


class BusDB:
    def __init__(self, path: Path = DB, now: datetime | None = None, location: tuple[float, float] | None = None):
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.now = now or datetime.now()
        self.location = location  # (위도, 경도) — 사용자 위치(CLI --loc, 나중에 브라우저)
        self.stations = {sid: {"id": sid, "name": n, "lon": lon, "lat": lat, "dir": d}
                         for sid, n, lon, lat, d in self.con.execute(
                             "SELECT station_id, name, lon, lat, dir_tp FROM stations WHERE use_yn='Y'")}
        self.route_meta = {rid: {"num": num, "nm": nm, "sub": sub, "use": use}
                           for rid, num, nm, sub, use in self.con.execute(
                               "SELECT route_id, route_num, route_nm, sub_nm, use_yn FROM routes")}
        self.station_routes: dict[str, set[str]] = defaultdict(set)
        for rid, sid in self.con.execute("SELECT route_id, station_id FROM route_stops"):
            self.station_routes[sid].add(self.route_meta[rid]["num"])
        self.timetabled = {n for (x,) in self.con.execute("SELECT DISTINCT route_num FROM tt_trips")
                           for n in x.split(",")}
        # '중문', '함덕'처럼 지역 이름만 말하면 그 지역의 환승정류장을 먼저 ('중문동' 정류장보다)
        self.hubs: dict[str, str] = {}
        for st in self.stations.values():
            m = re.match(r"(.+?)환승정류장", B.norm(st["name"]))
            if m and self.station_routes.get(st["id"]):
                self.hubs.setdefault(m.group(1), st["name"])
        self._day_cache: dict[tuple, dict] = {}
        # 계절 조건(동절기 변경 행·동절기 미운행 회차)이 있는 회차와 기간들
        self.season = {tid: (on, off) for tid, on, off in self.con.execute(
            "SELECT trip_id, season_on, season_off FROM tt_trips WHERE season_on IS NOT NULL OR season_off IS NOT NULL")}
        self.season_ranges = sorted({r for on, off in self.season.values() for r in (on, off) if r})
        self.info = businfo.InfoIndex()  # v2.1: 공식 이용 안내 (data/info/docs.json)
        self._dist_cache: dict[str, list] = {}
        self._stop_cache: dict = {}  # v2.1.3 정류장 카드 (_stop_maps). 사본(copy.copy)들이 같은 dict를 함께 쓴다
        self.walk = walk_net()  # v2.2 보행망. 없으면 None (걷기는 직선 × 1.3)

    def runs_in_season(self, trip_id: str, md: str) -> bool:
        on, off = self.season.get(trip_id, (None, None))
        if on and not _in_range(md, on):
            return False
        return not (off and _in_range(md, off))

    # ---------- 날짜 ----------
    def day_info(self, d: str | Date | None = None) -> dict:
        if d is None or d == "" or d == "오늘":
            day = self.now.date()
        elif isinstance(d, Date):
            day = d
        elif d == "내일":
            day = self.now.date() + timedelta(days=1)
        elif d == "모레":
            day = self.now.date() + timedelta(days=2)
        else:
            day = datetime.strptime(str(d)[:10], "%Y-%m-%d").date()
        hol = holidays.KR(years=[day.year]).get(day)
        cls = "토·공휴일" if hol or day.weekday() >= 5 else "평일"
        md = day.strftime("%m-%d")
        return {"date": day.isoformat(), "weekday": WEEKDAY_KO[day.weekday()], "day_class": cls,
                "holiday": hol or "", "md": md,
                "winter": any(_in_range(md, r) for r in getattr(self, "season_ranges", []))}

    def _day(self, di: dict) -> dict:
        """그날 운행하는 회차와 경로 탐색망 (요일 구분 × 계절 조건)."""
        key = (di["day_class"], tuple(_in_range(di["md"], r) for r in self.season_ranges))
        if key in self._day_cache:
            return self._day_cache[key]
        rows = self.con.execute(
            "SELECT tr.trip_id, tr.route_num, t.service_type, t.service_note, t.direction_title, t.table_id "
            "FROM tt_trips tr JOIN tt_tables t USING(table_id) WHERE t.day_type IN ('매일', ?)",
            (di["day_class"],)).fetchall()
        valid: dict[str, dict] = {}
        for trip_id, rnum, stype, snote, dtitle, tid in rows:
            if stype == "크루즈 입항일 운행":
                continue
            if not self.runs_in_season(trip_id, di["md"]):
                continue
            notes = " · ".join(x for x in [stype if stype != "일반" else "", snote] if x)
            valid[trip_id] = {"route_num": rnum, "notes": notes, "table": tid, "direction_title": dtitle}
        st_rows = [r for r in self.con.execute(
            "SELECT trip_id, route_id, ord, station_id, minute, est FROM stop_times ORDER BY trip_id, ord")
            if r[0].split("#")[0] in valid]
        foot = (self.walk.transfers, set(self.walk.stop_snap)) if self.walk else None
        net = P.Network(self.stations, st_rows, valid, foot=foot)
        self._day_cache[key] = {"valid": valid, "net": net}
        return self._day_cache[key]

    # ---------- 이름 → 정류소 ----------
    def _exact_named(self, name: str) -> set[str]:
        """괄호까지 그대로 부른 이름의 정류소들 ('제주시청(아라방면)', '고산동산(아라방면) / …'은 한쪽만 불러도). 괄호가 없으면 빈 집합.
        이름 비교는 괄호 안 글자만 같아도 1점이라, 그대로 부른 이름이 '남국원(아라방면)'에 밀렸다 (2026-12-14 실제 질문에서 발견)."""
        q = re.sub(r"\s+", "", str(name))
        if "(" not in q:
            return set()
        return {sid for sid, st in self.stations.items() if self.station_routes.get(sid)
                and q in {re.sub(r"\s+", "", x) for x in (st["name"], *st["name"].split(" / "))}}

    @staticmethod
    def _base_names(name: str) -> set[str]:
        """괄호와 끝 번호를 뺀 바탕 이름들: '제주국제공항3(용담,시청)' → {제주국제공항}, '용천마을/남서광마을(동광로 방향)' → 둘."""
        return {re.sub(r"\d+$", "", re.sub(r"\s+", "", x)) for x in re.sub(r"\([^)]*\)", "", name).split("/")} - {""}

    def _station_groups(self, name: str, min_sim: float = 0.7, limit: int = 5) -> list[dict]:
        q = B.norm(name)
        q = B.ALIASES.get(q, q)
        hub = self.hubs.get(q)
        exact = self._exact_named(name)
        base = set().union(*(self._base_names(self.stations[x]["name"]) for x in exact))
        scored = []
        for sid, st in self.stations.items():
            if not self.station_routes.get(sid):
                continue
            s = 1.0 if hub and st["name"] == hub else B.sim(q, st["name"])
            if s < 1.0 and not any(v.startswith(q[:2]) for v in B.name_variants(st["name"])):
                # 질문 이름과 앞부분이 다른 정류소는 낮춘다: '중앙로사거리' → '사거리' 정류장 (평가 A04에서 발견)
                s *= 0.9
            if exact:  # 그대로 부른 정류장이 먼저, 바탕 이름이 같은 곳(공항 1~6, 길 건너편)은 전과 같이, 괄호 안만 같은 곳은 뒤로
                s = 1.0 if sid in exact else s if base & self._base_names(st["name"]) else s * 0.9
            if s >= min_sim:
                scored.append((s, st["name"], sid))
        groups: dict[str, dict] = {}
        for s, nm, sid in sorted(scored, key=lambda x: (-x[0], x[2] not in exact, len(x[1]))):
            g = groups.setdefault(nm, {"name": nm, "score": round(s, 2), "station_ids": []})
            g["station_ids"].append(sid)
        out = list(groups.values())[:limit]
        for g in out:
            sts = [self.stations[s] for s in g["station_ids"]]
            g["lat"] = round(sum(x["lat"] for x in sts) / len(sts), 6)
            g["lon"] = round(sum(x["lon"] for x in sts) / len(sts), 6)
            g["routes"] = sorted({r for s in g["station_ids"] for r in self.station_routes[s]}, key=_route_key)
        return out

    def groups_named(self, names: list[str], limit: int = 3, scores: dict | None = None) -> list[dict]:
        """정류장 이름(그대로) 차례대로 → _station_groups와 같은 모양의 묶음 (v2.3.2 외국어 검색). scores: 이름 → 검색 점수."""
        out = []
        for nm in names:
            ids = [sid for sid, st in self.stations.items() if st["name"] == nm and self.station_routes.get(sid)]
            if not ids:
                continue
            sts = [self.stations[x] for x in ids]
            out.append({"name": nm, "score": round((scores or {}).get(nm, 1.0), 3), "station_ids": ids,
                        "lat": round(sum(x["lat"] for x in sts) / len(sts), 6), "lon": round(sum(x["lon"] for x in sts) / len(sts), 6),
                        "routes": sorted({r for x in ids for r in self.station_routes[x]}, key=_route_key)})
            if len(out) >= limit:
                break
        return out

    def _resolve_station(self, station: str) -> tuple[list[str], str, list[dict]]:
        """(정류소 ID들, 해석한 이름, 후보) — 이름이 같은 정류소(길 건너편 포함)는 함께 쓴다."""
        if re.fullmatch(r"\d{9}", str(station).strip()):
            sid = str(station).strip()
            nm = self.stations.get(sid, {}).get("name", "")
            ids = [s for s, st in self.stations.items() if st["name"] == nm] or [sid]
            return ids, nm, []
        exact = self._exact_named(station)
        if exact and re.search(r"(방면|방향)\s*\)", str(station)):  # 방향까지 부른 이름: 반대 방향을 섞지 않는다
            return sorted(exact), " / ".join(sorted({self.stations[x]["name"] for x in exact})[:4]), []
        groups = self._station_groups(station, limit=10)
        if not groups:
            return [], "", []
        top = groups[0]
        # 똑같이 잘 맞는 이름이 1km 안에 여럿이면 함께 쓴다: '중앙로터리' = 중앙로터리 + 중앙로터리/제주권역재활병원
        # (한쪽만 쓰면 반대 방향 버스만 보임 — 평가 A01에서 발견)
        tie = [g for g in groups if g["score"] >= top["score"] - 0.02
               and P.haversine(top["lat"], top["lon"], g["lat"], g["lon"]) <= 1000]
        ids = [s for g in tie for s in g["station_ids"]]
        name = top["name"] if len(tie) == 1 else " / ".join(g["name"] for g in tie[:4])
        return ids, name, [g for g in groups if g not in tie]

    def _resolve_for_route(self, name: str, rnum: str) -> tuple[list[str], str]:
        """노선을 알 때의 정류장 해석: 그 노선이 지나는 정류소 중에서 찾고, 시간표에 시각이 적힌 정류소(est=0)를 우선.
        '삼양'(351번), '수산 방향'(320번)처럼 섬 전체에서는 애매한 이름을 노선 안에서 풀기 위함 (평가 A02·A06에서 발견)."""
        rids = [rid for rid, m in self.route_meta.items() if _route_match(m["num"], rnum)]
        if not rids:
            return [], ""
        ph = ",".join("?" * len(rids))
        on_route = {s for (s,) in self.con.execute(f"SELECT DISTINCT station_id FROM route_stops WHERE route_id IN ({ph})", rids)}
        timed = {s for (s,) in self.con.execute(
            f"SELECT DISTINCT station_id FROM stop_times WHERE est=0 AND route_id IN ({ph})", rids)}
        exact = self._exact_named(name) & on_route
        if exact and re.search(r"(방면|방향)\s*\)", str(name)):
            return sorted(exact), " / ".join(sorted({self.stations[s]["name"] for s in exact})[:4])
        q = B.ALIASES.get(B.norm(name), B.norm(name))
        best: dict[str, float] = {}
        for sid in on_route:
            st = self.stations.get(sid)
            if not st:
                continue
            s = B.sim(q, st["name"]) + (0.05 if sid in timed else 0)
            if s >= 0.6:
                best[sid] = s
        if not best:
            return [], ""
        top = max(best.values())
        ids = [s for s, v in best.items() if v >= top - 0.02]
        names = sorted({self.stations[s]["name"] for s in ids})
        return ids, " / ".join(names[:4])

    # ---------- v2.2.2 장소 찾기: 이름이 맞는 곳 먼저, 주소, 오타 (PRD 4-1 ~ 4-3절) ----------
    def find_place(self, query: str) -> dict:
        """장소·주소 글 → {place, places, via(address|keyword|typo), match, typo_fixed?}. 못 찾으면 place=None.
        카카오 오류는 그대로 올린다. 예전에는 사용자 위치에서 가까운 순(20km)으로 찾아 '제주한라병원'이
        근처 '한라속시원내과의원'이 되었다 (실제 질문, 👎)."""
        q = str(query or "").strip()
        near = self.location

        def from_address():
            xs = kakao.address(address_query(q))
            return {"place": xs[0], "places": xs[:5], "via": "address", "match": "address"} if xs else None

        tried_addr = False
        if address_like(q):
            tried_addr = True
            hit = from_address()
            if hit:
                return hit
        xs = kakao.search(q, size=15, near=near, by_distance=False)
        if xs:
            p, m = pick_place(q, xs, near)
            return {"place": p, "places": [p] + [x for x in xs if x is not p][:4], "via": "keyword", "match": m}
        if not tried_addr:
            hit = from_address()
            if hit:
                return hit
        for v in typo_variants(q):  # 장소·주소 모두 0개일 때만 (카카오 최대 7번 더)
            xs = kakao.search(v, size=15, near=near, by_distance=False)
            if xs:
                p, m = pick_place(v, xs, near)
                return {"place": p, "places": [p] + [x for x in xs if x is not p][:4], "via": "typo", "match": m,
                        "typo_fixed": v}
        return {"place": None, "places": [], "via": None, "match": None}

    # ---------- 도구 ----------
    def search_place(self, query: str) -> dict:
        out = {"query": query}
        if kakao.available():
            try:
                f = self.find_place(query)
                if f["place"]:
                    out["places"], out["match"] = f["places"], f["match"]
                    nm = self.names()  # v2.3.2 FR-42: 화면이 카드 이름을 외국어로
                    out["_names"] = {p["name"]: nm.names_of(p["name"]) for p in f["places"] if p.get("name")}
                    if f["via"] == "address":
                        out["via"] = "주소 검색"
                    if f.get("typo_fixed"):
                        out["typo_fixed"] = f["typo_fixed"]
                        out["note"] = f"'{query}'로는 찾지 못해 '{f['typo_fixed']}'로 찾음 — 답에서 먼저 밝힐 것"
                    return out
            except Exception as e:  # noqa: BLE001
                out["kakao_error"] = str(e)[:120]
        else:
            out["note"] = "카카오 API 키가 없어 정류소 이름으로만 찾았습니다"
        out["places"] = [{"name": g["name"] + " (정류장)", "lat": g["lat"], "lon": g["lon"], "source": "정류소",
                          "routes": g["routes"][:12]} for g in self._station_groups(query, 0.6)]
        return out

    def find_stations(self, name: str) -> dict:
        groups = self._station_groups(name, 0.6)
        return {"query": name, "stations": [
            {"name": g["name"], "match": g["score"], "station_ids": g["station_ids"], "lat": g["lat"],
             "lon": g["lon"], "routes": g["routes"],
             "routes_with_timetable": [x for x in g["routes"] if x in self.timetabled]} for g in groups]}

    def nearby_stations(self, lat=None, lon=None, radius_m: int = 500, limit: int = 8, route: str | None = None) -> dict:
        """반경(직선) 안 정류장을 걷는 거리순으로. 보행망이 있으면 거리·걷는 분은 도로 기준 (v2.2).
        v2.2.2: lat에 '현재 위치'(또는 lat·lon 없이)면 사용자 위치. route를 주면 그 노선이 서는 정류장만, 정류장마다
        그 노선의 방면(toward). 그 노선이 끝나는 정류장(내리기만 함)은 뺀다. 반경 안에 없으면 1km, 2km로 넓히고 widened_to (PRD 4-5절)."""
        if lat is None or (isinstance(lat, str) and not re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", lat)):
            if not self.location:
                return {"error": "사용자 위치를 모름 — 어디 근처인지 물어볼 것"}
            lat, lon = self.location
        lat, lon = float(lat), float(lon)
        radius_m = int(radius_m or 500)
        rnum = norm_route(route) if route else None
        board = self._route_boardings(rnum) if rnum else {}
        if rnum and board:  # 탈 수 있는 곳만 ("281 어디서 타?"에 281이 끝나는 터미널(종점)을 답하지 않게)
            ok = lambda sid: sid in board  # noqa: E731
        else:  # 노선 정류장 순서 자료가 없는 노선은 정류장의 노선 목록으로
            ok = lambda sid: any(_route_match(r, rnum) for r in self.station_routes.get(sid, ())) if rnum else True  # noqa: E731
        rows, widened = [], None
        for rad in [radius_m] + [r for r in (1000, 2000) if r > radius_m]:
            rows = []
            for sid, st in self.stations.items():
                if not self.station_routes.get(sid) or not ok(sid):
                    continue
                d = P.haversine(lat, lon, st["lat"], st["lon"])
                if d <= rad:
                    rows.append((d, sid))
            if rows:
                widened = rad if rad != radius_m else None
                radius_m = rad
                break
        road = {}
        if self.walk and rows:
            sn = self.walk.snap(lat, lon)
            if sn is not None:
                tree = self.walk.search(sn, radius_m * 2.5)
                for _, sid in rows:
                    s2 = self.walk.stop_point(sid, self.stations[sid]["lat"], self.stations[sid]["lon"])
                    r = self.walk.dist_to(tree, s2) if s2 else None
                    if r is not None:
                        road[sid] = r[0]
        rows = [(road.get(sid, d * P.DETOUR), d, sid) for d, sid in rows]  # 걷는 거리(도로, 없으면 직선 × 1.3)순
        rows.sort()
        out, seen = [], set()
        for wm, d, sid in rows:
            st = self.stations[sid]
            key = (st["name"], st["dir"])
            if key in seen:
                continue
            seen.add(key)
            if sid in road:
                item = {"name": st["name"], "station_id": sid, "meters": round(road[sid]), "walk_min": P.walk_min_road(road[sid])}
            else:
                item = {"name": st["name"], "station_id": sid, "meters": round(d), "walk_min": P.walk_min(d)}
            item["walk_basis"] = "road" if sid in road else "straight"
            item["routes"] = sorted(self.station_routes[sid], key=_route_key)[:15]
            if rnum:
                item["toward"] = board.get(sid, [])
            out.append(item)
            if len(out) >= limit:
                break
        res = {"radius_m": radius_m, "stations": out,
               "_geo": {"center": [lat, lon], "points": [[self.stations[x["station_id"]]["lat"],
                                                          self.stations[x["station_id"]]["lon"], x["name"]] for x in out]}}
        if rnum:
            res["route"] = rnum
        if widened:
            res["widened_to"] = widened
        if not out:
            res["note"] = f"2km 안에 {'그 노선이 서는 ' if rnum else ''}정류장이 없음"
        return res

    def _route_boardings(self, rnum: str) -> dict[str, list[dict]]:
        """노선 rnum을 탈 수 있는 정류장 → 방면들 [{route, next, last}] (노선 정류장 순서 기준, 정류장마다 최대 4개).
        노선의 마지막 정류장은 그 방향으로는 탈 수 없으므로 넣지 않는다."""
        nm = lambda s: self.stations.get(s, {}).get("name", s)  # noqa: E731
        out: dict[str, list[dict]] = {}
        seen = set()
        for rid, m in self.route_meta.items():
            if not _route_match(m["num"], rnum):
                continue
            seq = [s for (s,) in self.con.execute("SELECT station_id FROM route_stops WHERE route_id=? ORDER BY ord", (rid,))]
            for i, sid in enumerate(seq[:-1]):
                key = (sid, m["num"], nm(seq[i + 1]), nm(seq[-1]))
                if key not in seen and len(out.get(sid, ())) < 4:
                    seen.add(key)
                    out.setdefault(sid, []).append({"route": key[1], "next": key[2], "last": key[3]})
        return out

    def station_departures(self, station: str, after: str | None = None, route: str | None = None,
                           date: str | None = None, limit: int = 10) -> dict:
        di = self.day_info(date)
        ids, name, groups = self._resolve_station(station)
        if not ids:
            return {"error": f"'{station}' 정류장을 찾지 못함", "day": di}
        t = parse_hhmm(after)
        if t is None:
            t = self.now.hour * 60 + self.now.minute if di["date"] == self.now.date().isoformat() else 0
        day = self._day(di)
        today = di["date"] == self.now.date().isoformat()
        now_m = self.now.hour * 60 + self.now.minute
        rnum = norm_route(route) if route else None
        q = ("SELECT s.trip_id, s.station_id, s.minute, s.est, s.ord, s.route_id FROM stop_times s "
             f"WHERE s.station_id IN ({','.join('?' * len(ids))}) AND s.minute >= ? ORDER BY s.minute")
        out = []
        for trip_id, sid, minute, est, _ord, rid in self.con.execute(q, (*ids, t)):
            base = trip_id.split("#")[0]
            v = day["valid"].get(base)
            if not v:
                continue
            if rnum and not _route_match(v["route_num"], rnum):
                continue
            nxt, last, turn = self._trip_after(trip_id, _ord)
            if last is None:  # 종점 도착만 하는 회차는 출발로 치지 않음
                continue
            item = {"time": hhmm(minute), "est": bool(est), "route": v["route_num"], "toward": last, "next_stop": nxt}
            if today:
                item["in_min"] = minute - now_m  # v2.2.2: 지금부터 몇 분 뒤
            if turn and turn != last:
                item["turns_at"] = turn  # 왕복 회차: 이 구간의 끝(돌아 나오는 곳)
            if v["notes"]:
                item["notes"] = v["notes"]
            out.append(item)
            if len(out) >= limit:
                break
        res = {"station": name, "station_ids": ids, "day": di, "after": hhmm(t), "departures": out,
               "_geo": {"points": [[self.stations[s]["lat"], self.stations[s]["lon"], name] for s in ids]}}
        if len(groups) > 1 and groups[1]["score"] >= groups[0]["score"] - 0.05:
            res["other_candidates"] = [g["name"] for g in groups[1:4]]
        if not out:
            res["note"] = "조건에 맞는 출발이 없음 (막차 이후이거나 이 요일에 운행하지 않음)"
        return res

    def _trip_after(self, trip_id: str, ord_: int) -> tuple[str | None, str | None, str | None]:
        """(다음 정류소, 회차의 종점(왕복이면 마지막 구간 끝), 지금 구간의 끝) 이름."""
        base = trip_id.split("#")[0]
        rows = self.con.execute(
            "SELECT trip_id, ord, station_id FROM stop_times WHERE trip_id >= ? AND trip_id < ? ORDER BY trip_id, ord",
            (base, base + "$")).fetchall()
        after = [r for r in rows if (r[0], r[1]) > (trip_id, ord_)]
        if not after:
            return None, None, None
        nm = lambda sid: self.stations.get(sid, {}).get("name", sid)  # noqa: E731
        seg = [r for r in rows if r[0] == trip_id]
        return nm(after[0][2]), nm(rows[-1][2]), nm(seg[-1][2])

    # ---------- v2.1.3: 지도에서 정류장 (tasks/prd-map-stops-v2.1.3.md) ----------
    def _stop_maps(self) -> dict:
        """정류장 카드에 쓰는 미리 계산한 값 (처음 한 번, DB 사본들이 함께 씀).
        toward: 정류장 → 방면(다음 정류장 이름, 4-3절 FR-16), last: 회차 → 마지막 (구간, 순번)."""
        m = self._stop_cache
        if "toward" in m:
            return m
        with _STOP_LOCK:
            if "toward" in m:
                return m
            nxt: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            prev = None
            for rid, _ord, sid in self.con.execute("SELECT route_id, ord, station_id FROM route_stops ORDER BY route_id, ord"):
                if prev and prev[0] == rid and prev[1] != sid and sid in self.stations:
                    nxt[prev[1]][self.stations[sid]["name"]] += 1
                prev = (rid, sid)
            toward = {sid: min(c.items(), key=lambda kv: (-kv[1], kv[0]))[0] for sid, c in nxt.items()}
            last: dict[str, tuple[str, int]] = {}
            for tid, mx in self.con.execute("SELECT trip_id, MAX(ord) FROM stop_times GROUP BY trip_id"):
                base = tid.split("#")[0]
                if base not in last or (tid, mx) > last[base]:
                    last[base] = (tid, mx)
            m.update(last=last, toward=toward)
        return m

    def stop_list(self) -> dict:
        """지도 버튼용: 노선이 지나는 사용 중 정류장 [번호, 이름, 위도, 경도]. v는 DB를 만든 시각 (브라우저 캐시 구분)."""
        built = self.con.execute("SELECT value FROM meta WHERE key='built_at'").fetchone()
        return {"v": built[0] if built else "", "stops": [
            [sid, st["name"], round(st["lat"], 6), round(st["lon"], 6)]
            for sid, st in sorted(self.stations.items()) if self.station_routes.get(sid)]}

    def stop_card(self, station_id: str, after: str | None = None, date: str | None = None, per_route: int = 2) -> dict | None:
        """정류장 하나(그 번호만, 길 건너 같은 이름 정류장은 섞지 않음)의 방면·노선·노선별 다음 출발. 없는 번호면 None.

        노선은 다섯 무리로 나뉘고 겹치지 않는다:
          routes        다음 출발이 있는 노선 (노선마다 per_route개까지)
          done          오늘 이 정류장에서 출발하지만 기준 시각 뒤로 더 없음
          ends_here     오늘 이 정류장에 도착만 함 (이곳이 회차의 종점)
          not_today     이 정류장 시각이 시간표에 있지만 오늘(요일·계절) 운행하는 회차가 없음
          no_timetable  지나가지만 이 정류장 시각이 시간표에 없음
        """
        st = self.stations.get(station_id)
        if not st or not self.station_routes.get(station_id):
            return None
        maps = self._stop_maps()
        di = self.day_info(date)
        t = parse_hhmm(after)
        if t is None:
            t = self.now.hour * 60 + self.now.minute if di["date"] == self.now.date().isoformat() else 0
        valid = self._day(di)["valid"]
        seen, today, departs = set(), set(), set()
        picked: dict[str, list] = {}
        rows = self.con.execute("SELECT trip_id, route_id, ord, minute, est FROM stop_times WHERE station_id = ? ORDER BY minute",
                                (station_id,)).fetchall()
        for trip_id, rid, ord_, minute, est in rows:
            num = self.route_meta.get(rid, {}).get("num") or rid
            seen.add(num)
            base = trip_id.split("#")[0]
            v = valid.get(base)
            if not v:
                continue
            today.add(num)
            if (trip_id, ord_) >= maps["last"].get(base, ("", -1)):  # 종점 도착만 하는 회차는 출발로 치지 않음
                continue
            departs.add(num)
            if minute < t or len(picked.get(num, [])) >= per_route:
                continue
            picked.setdefault(num, []).append((trip_id, ord_, minute, est, v["notes"]))
        out = []
        for num, xs in picked.items():
            trip_id, ord_, *_ = xs[0]
            _nxt, last, turn = self._trip_after(trip_id, ord_)
            dest = turn if turn and turn != st["name"] else last  # 왕복 회차는 이 구간의 끝(돌아 나오는 곳)으로
            row = {"route": num, "dest": dest, "next": [{"time": hhmm(m), "est": bool(e)} for _t, _o, m, e, _n in xs]}
            if di["date"] == self.now.date().isoformat():  # v2.2.2: 지금부터 몇 분 뒤
                now_m = self.now.hour * 60 + self.now.minute
                for x, (_t, _o, m, _e, _n) in zip(row["next"], xs):
                    x["in_min"] = m - now_m
            notes = sorted({n for *_x, n in xs if n})
            if notes:
                row["notes"] = notes
            out.append((xs[0][2], _route_key(num), row))
        out.sort(key=lambda x: (x[0], x[1]))
        everyone = set(self.station_routes[station_id]) | seen
        by_num = lambda s: sorted(s, key=_route_key)  # noqa: E731
        return {"station_id": station_id, "name": st["name"], "lat": st["lat"], "lon": st["lon"],
                "toward": maps["toward"].get(station_id), "day": di, "after": hhmm(t),
                "routes": [x[2] for x in out],
                "done": by_num(departs - set(picked)),
                "ends_here": by_num(today - departs),
                "not_today": by_num(seen - today),
                "no_timetable": by_num(everyone - seen),
                "realtime": False}

    # ---------- v2.6.1 실시간: 시간표 회차와 실시간 차 맞추기 (tasks/prd-realtime-bus-v2.6.1.md 4-2) ----------
    def _live_trips(self, g: dict, di: dict) -> list[dict]:
        """그날 g['route']번으로 bs에서 타 as에서 내리는 회차들 [{bt, at, est, trip, p, bi}], 타는 시각 차례.
        g의 타는 시각(bt)과 같은 회차가 없으면(옛 답 등) 그 시각 하나를 더한다."""
        net, want, best = self._day(di)["net"], norm_route(g["route"]), {}
        for pi, i in net.stop_patterns.get(g["bs"], []):
            p = net.patterns[pi]
            j = next((k for k in range(i + 1, len(p.stops)) if p.stops[k] == g["as"]), None)
            if j is None:
                continue
            for tr in p.trips:
                if norm_route(tr.route_num) != want:
                    continue
                x = {"bt": tr.times[i], "at": tr.times[j], "est": bool(tr.est[i]), "trip": tr, "p": p, "bi": i}
                old = best.get(tr.trip_id)  # 같은 정류장을 두 번 지나는 회차: 카드의 시각과 같은 쪽, 아니면 나중 쪽
                if old is None or (old["bt"] != g["bt"] and (x["bt"] == g["bt"] or x["bt"] > old["bt"])):
                    best[tr.trip_id] = x
        out = list(best.values())
        if not any(x["bt"] == g["bt"] for x in out):
            out.append({"bt": g["bt"], "at": g["at"], "est": True, "trip": None, "p": None, "bi": None})
        return sorted(out, key=lambda x: (x["bt"], x["at"]))

    def _live_chain(self, rid: str, ord_: int, g: dict, trips: list[dict]) -> tuple[list, int, int] | None:
        """변형 rid의 차가 bs를 지나 as까지 가는 정류장 줄 [(변형, 순번, 정류장)]과 bs·as의 자리. 그렇게 가지 않으면 None (FR-7).
        왕복 회차(변형 둘이 이어짐)는 다음 변형까지 잇는다."""
        seq = self._path_ids(rid)
        b = ord_ - 1 if 0 < ord_ <= len(seq) and seq[ord_ - 1] == g["bs"] else next((i for i, s in enumerate(seq) if s == g["bs"]), None)
        if b is None:
            return None
        chain = [(rid, i + 1, s) for i, s in enumerate(seq)]
        a = next((i for i in range(b + 1, len(chain)) if chain[i][2] == g["as"]), None)
        if a is None:
            ids = next((t["trip"].route_ids for t in trips if t["trip"] and rid in t["trip"].route_ids[:-1]), None)
            for nx in (ids[ids.index(rid) + 1:] if ids else []):
                more = [(nx, i + 1, s) for i, s in enumerate(self._path_ids(nx))]
                chain += more[1:] if more and chain[-1][2] == more[0][2] else more
            a = next((i for i in range(b + 1, len(chain)) if chain[i][2] == g["as"]), None)
            if a is None:
                return None
        return chain[:a + 1], b, a

    def _live_leg(self, g: dict, di: dict, arrivals: list | None) -> dict:
        """버스 단계 하나 → {trips, veh: [{eta, sec, left, a, chain, b, al}], match: {회차 자리: 차 자리}}. arrivals는 bs의 도착 줄."""
        trips, want, veh = self._live_trips(g, di), norm_route(g["route"]), []
        day0 = datetime.strptime(di["date"], "%Y-%m-%d")
        for a in arrivals or []:
            if norm_route(self.route_meta.get(a.route_id, {}).get("num", "")) != want:
                continue
            ch = self._live_chain(a.route_id, a.ord, g, trips)
            if ch:
                sec = int((a.eta - day0).total_seconds())
                veh.append({"eta": sec // 60, "sec": sec, "left": a.left, "a": a, "chain": ch[0], "b": ch[1], "al": ch[2]})
        veh.sort(key=lambda v: (v["eta"], v["left"]))
        return {"trips": trips, "veh": veh, "match": live_match([v["eta"] for v in veh], [t["bt"] for t in trips])}

    def live_options(self, date: str, opts: list[dict]) -> dict:
        """경로 카드들의 실시간 (FR-10 ~ 13). opts: [{walk, egress, legs: [{route, bs, as, bt, at, xw}]}] (시각은 'HH:MM').
        오늘이 아니거나 60분 안에 타는 버스가 없으면 {on: False, why: range}, 하나도 못 받으면 down."""
        now = RT.clock()
        if not RT.enabled():
            return {"on": False, "why": "off"}
        now_m = now.hour * 60 + now.minute
        for o in opts:
            for g in o["legs"]:
                g["bt"], g["at"] = _near_min(g["bt"], now_m), _near_min(g["at"], now_m)
        near = [o for o in opts if o["legs"] and o["legs"][0]["bt"] - now_m <= LIVE_WINDOW]
        if date != now.date().isoformat() or not near:
            return {"on": False, "why": "range"}
        di = self.day_info(date)
        stops = [g["bs"] for o in near for g in o["legs"] if g["bt"] - now_m <= LIVE_WINDOW]
        got, _bad = RT.gather(RT.arrivals, stops)
        if not got:
            return {"on": False, "why": "down"}
        out = []
        for o in opts:
            if not o["legs"] or o["legs"][0]["bt"] - now_m > LIVE_WINDOW:
                out.append(None)
                continue
            legs = [self._live_leg(g, di, got.get(g["bs"]) if g["bt"] - now_m <= LIVE_WINDOW else None) for g in o["legs"]]
            out.append(live_option(o, now_m * 60 + now.second, legs))
        asof = max((a.calc for xs in got.values() for a in xs), default=now)
        return {"on": True, "now": now.isoformat(timespec="seconds"), "asof": asof.isoformat(timespec="seconds"), "opts": out,
                "order": live_order(opts, out)}

    def live_track(self, date: str, g: dict, vid: str | None = None, walk: int = 0, nxt: dict | None = None) -> dict:
        """따라가는 버스 한 대 (FR-20). g = {route, bs, as, bt, at, xw}, vid = 앞에 받은 차 번호(있으면 그 차).
        nxt = 이어 탈 버스 단계 → xfer {slack, v, next, board: 탈 때} (내릴 때 + xw 걷기와 견줌, 실시간이 있으면 실시간으로).
        bus: 지금 가고 있는 정류장(next)·남은 정류장·도착 예정, 탈 곳을 지났는지(passed), 내릴 곳까지 지났는지(done).
        자리(i, bi, ai)는 이 응답의 줄 번호 (차가 같으면 늘 같음).
        path: 막 지난 정류장부터 탈 곳까지의 [위도, 경도] (FR-40 지도의 버스). 탈 곳을 지나면 지도에 그리지 않으므로 주지 않는다."""
        if not RT.enabled():
            return {"on": False, "why": "off"}
        now = RT.clock()
        now_m = now.hour * 60 + now.minute
        g = {**g, "bt": _near_min(g["bt"], now_m), "at": _near_min(g["at"], now_m)}
        if date != now.date().isoformat() or (not vid and g["bt"] - now_m > LIVE_WINDOW):
            return {"on": False, "why": "range"}
        di = self.day_info(date)
        rid0 = vid.split("-")[0] if vid else None
        if rid0 and rid0 not in self.route_meta:
            return {"on": True, "now": now.isoformat(timespec="seconds"), "asof": None, "bus": None}
        if nxt:
            nxt = {**nxt, "bt": _near_min(nxt["bt"], now_m), "at": _near_min(nxt["at"], now_m)}
        near2 = bool(nxt) and nxt["bt"] - now_m <= LIVE_WINDOW  # 이어 탈 버스의 실시간은 탈 때가 60분 안일 때만
        got, _bad = RT.gather(RT.arrivals, [g["bs"], g["as"]] + ([nxt["bs"]] if near2 else []))
        leg = self._live_leg(g, di, got.get(g["bs"]))
        pick = None
        if vid:
            pick = next((v for v in leg["veh"] if v["a"].id == vid), None)
        else:
            k = live_pick(leg, g)
            if k in leg["match"]:
                pick = leg["veh"][leg["match"][k]]
            else:
                pick = live_earlier(leg, k, now_m + walk, g["bt"])
        if pick:
            chain, b, al, rids = pick["chain"], pick["b"], pick["al"], [pick["a"].route_id]
        elif vid:  # 탈 곳을 지난 차는 그 정류장의 도착 줄에 없다 → 위치에서 찾는다
            ch = self._live_chain(rid0, 0, g, leg["trips"])
            if not ch:
                return {"on": True, "now": now.isoformat(timespec="seconds"), "asof": None, "bus": None}
            (chain, b, al), rids = ch, list(dict.fromkeys(x[0] for x in ch[0]))
        else:
            why = {"on": False, "why": "down"} if not got else {"on": True, "now": now.isoformat(timespec="seconds"), "asof": None, "bus": None}
            return why
        pos, _bad = RT.gather(RT.positions, rids)
        if not got and not pos:
            return {"on": False, "why": "down"}
        me, seen_at = None, None
        for rid in rids:
            xs, at = pos.get(rid, ([], None))
            for x in xs:
                # 왕복 회차로 변형이 바뀌면 번호판은 같지만 임의 번호가 달라진다 → 끝 네 자리로 잇는다
                if (pick and x.tail == pick["a"].tail) or (not pick and (x.id == vid or RT.same_vehicle(vid, x))):
                    me, seen_at = x, at
        if me:
            i = next((n for n, c in enumerate(chain) if c[0] == me.route_id and c[1] == me.ord), None)
            if i is None:  # 이 줄(내릴 곳까지) 밖: 그 변형의 내릴 곳을 지났거나 아직 다른 구간
                i = al + 1 if me.route_id == chain[al][0] and me.ord > chain[al][1] else None
        else:
            i = max(0, b - pick["left"] + 1) if pick else None
        if i is None:
            return {"on": True, "now": now.isoformat(timespec="seconds"), "asof": None, "bus": None}
        tail = pick["a"].tail if pick else me.tail
        to = next((a for a in got.get(g["as"]) or [] if a.tail == tail), None)  # 내릴 정류장의 도착 줄에 있는 같은 차
        day0 = datetime.strptime(di["date"], "%Y-%m-%d")
        mins = lambda t: int((t - day0).total_seconds() // 60)  # noqa: E731
        ride = g["at"] - g["bt"]
        eta = pick["eta"] if pick else None
        eta_as = mins(to.eta) if to else (eta + ride if eta is not None else None)
        calc = (to if i > b and to else pick["a"] if pick else None)
        asof = calc.calc if calc else (seen_at or now)
        st = lambda n: self.stations.get(chain[n][2]) if 0 <= n < len(chain) else None  # noqa: E731
        nx = st(min(i, al))
        bus = {"id": pick["a"].id if pick else vid, "i": i, "bi": b, "ai": al, "next": nx["name"] if nx else None,
               "left": max(0, b - i + 1), "low": me.low if me else None,
               "eta": _hm(eta), "eta_as": _hm(eta_as), "est_as": to is None,
               "in": _left_sec(pick["a"].eta, now) if pick else None, "in_as": _left_sec(to.eta, now) if to else None,
               "passed": i > b, "done": i > al}
        out = {"on": True, "now": now.isoformat(timespec="seconds"), "asof": asof.isoformat(timespec="seconds"), "bus": bus}
        if i <= b:
            out["path"] = [[x["lat"], x["lon"]] for x in map(st, range(max(0, i - 1), b + 1)) if x]
        if nxt and eta_as is not None:
            L2 = self._live_leg(nxt, di, got.get(nxt["bs"]) if near2 else None)
            x, k2 = live_xfer(nxt["route"], L2, live_pick(L2, nxt), (now_m if bus["done"] else eta_as) + g["xw"])
            out["xfer"] = {**x, "board": None if k2 is None else _hm(live_board(L2, k2))}
        return out

    def live_stop(self, station_id: str, limit: int = 20) -> dict | None:
        """정류장 카드의 실시간 (FR-32): 번호와 종점으로 묶어 이른 차례 [{route, dest, next, min, left}]. 없는 정류장이면 None."""
        if not self.stations.get(station_id):
            return None
        if not RT.enabled():
            return {"on": False, "why": "off"}
        got, _bad = RT.gather(RT.arrivals, [station_id])
        if not got:
            return {"on": False, "why": "down"}
        now, nm = RT.clock(), lambda s: self.stations.get(s, {}).get("name", "")
        rows, seen = [], set()
        for a in got[station_id]:
            m = self.route_meta.get(a.route_id)
            seq = self._path_ids(a.route_id)
            i = a.ord - 1 if 0 < a.ord <= len(seq) and seq[a.ord - 1] == station_id else next((k for k, s in enumerate(seq) if s == station_id), None)
            if not m or i is None or i >= len(seq) - 1:  # 이곳이 종점인 차는 탈 수 없다
                continue
            key = (m["num"], nm(seq[-1]))
            if key in seen:
                continue
            seen.add(key)
            rows.append({"route": m["num"], "dest": key[1], "next": nm(seq[i + 1]), "min": max(0, _left_sec(a.eta, now) // 60), "left": a.left})
        asof = max((a.calc for a in got[station_id]), default=now)
        return {"on": True, "now": now.isoformat(timespec="seconds"), "asof": asof.isoformat(timespec="seconds"), "rows": rows[:limit]}

    # ---------- v2.6.1 실시간: 에이전트 도구 (agent._live()일 때만 부름, FR-33) ----------
    def live_arrivals(self, station: str, route: str | None = None, limit: int = 8) -> dict:
        """지금 그 정류장으로 오고 있는 차 (남은 분·정류장 수)."""
        ids, name = self._resolve_for_route(station, norm_route(route)) if route else ([], "")
        if not ids:
            ids, name, _ = self._resolve_station(station)
        if not ids:
            return {"error": f"'{station}' 정류장을 찾지 못함"}
        got, _bad = RT.gather(RT.arrivals, ids[:8])
        now, rows = RT.clock(), []
        nm = lambda s: self.stations.get(s, {}).get("name", "")  # noqa: E731
        for sid, xs in got.items():
            for a in xs:
                m, seq = self.route_meta.get(a.route_id), self._path_ids(a.route_id)
                i = next((k for k, s in enumerate(seq) if s == sid), None)
                if not m or i is None or i >= len(seq) - 1 or (route and not _route_match(m["num"], norm_route(route))):
                    continue
                sec = _left_sec(a.eta, now)
                rows.append((sec, {"route": m["num"], "toward": nm(seq[-1]), "next_stop": nm(seq[i + 1]), "stop": nm(sid),
                                   "in_min": max(0, sec // 60), "arrive_at": f"{a.eta:%H:%M}", "stops_left": a.left}))
        rows.sort(key=lambda x: x[0])
        res = {"station": name, "source": "제주버스정보시스템 실시간 (예측값, 1분쯤 늦은 자료)", "now": f"{now:%H:%M}", "arrivals": [r for _, r in rows[:limit]],
               "_geo": {"points": [[self.stations[x]["lat"], self.stations[x]["lon"], nm(x)] for x in ids if x in self.stations]}}
        if not rows:
            res["note"] = ("실시간 정보를 받지 못함 → 시간표(station_departures)로 안내" if not got else
                           "지금 이 정류장으로 오고 있는 차가 실시간 정보에 없음 (아직 출발 전이거나 운행 종료) → 시간표(station_departures)로 안내")
        return res

    def live_buses(self, route: str) -> dict:
        """그 노선 버스들이 지금 어느 정류장으로 가고 있는지."""
        r = norm_route(route)
        rids = [rid for rid, m in self.route_meta.items() if _route_match(m["num"], r) and m["use"] == "Y"]
        if not rids:
            return {"route": r, "error": "자료에 없는 노선 번호"}
        got, _bad = RT.gather(RT.positions, rids[:16])
        rows, pts = [], []
        for rid, (xs, _at) in got.items():
            seq = self._path_ids(rid)
            for x in xs:
                st = self.stations.get(seq[x.ord - 1]) if 0 < x.ord <= len(seq) else None
                if not st:
                    continue
                last = self.stations.get(seq[-1], {}).get("name", "")
                rows.append({"next_stop": st["name"], "toward": last,  # 순번(4/11)은 주지 않는다: '4번째 정류장 전'으로 잘못 읽음
                             **({"low_floor": x.low} if x.low is not None else {})})
                pts.append([st["lat"], st["lon"], f"{r}번 → {last}"])
        res = {"route": r, "source": "제주버스정보시스템 실시간 (정류장 단위 위치)", "buses": rows, "count": len(rows), "_geo": {"points": pts}}
        if not rows:
            res["note"] = "실시간 정보를 받지 못함 → 시간표로 안내" if not got else "지금 운행 중인 차가 실시간 정보에 없음 → 시간표(route_info)로 안내"
        return res

    def route_info(self, route: str, date: str | None = None) -> dict:
        di = self.day_info(date)
        r = norm_route(route)
        tables = [t for t in self.con.execute(
            "SELECT table_id, route_nums, day_type, service_type, service_note, effective_date, direction_title, "
            "stops, group_name FROM tt_tables") if any(_route_match(n, r) for n in json.loads(t[1]))]
        variants = [{"variant": m["nm"], "to": m["sub"]} for rid, m in self.route_meta.items()
                    if _route_match(m["num"], r) and m["use"] == "Y"]
        if not tables:
            if variants:
                return {"route": r, "note": "노선은 운행 중(공공 API)이지만 시간표 자료가 없음", "variants": variants[:10]}
            return {"route": r, "error": "자료에 없는 노선 번호"}
        dirs = []
        for tid, nums, dtype, stype, snote, eff, dtitle, stops, gname in tables:
            trips = self.con.execute("SELECT trip_id, route_num, times FROM tt_trips WHERE table_id=?",
                                     (tid,)).fetchall()
            hdr = json.loads(stops)
            starts = []
            for trip_id, rn, times in trips:
                if not _route_match(rn, r) or not self.runs_in_season(trip_id, di["md"]):
                    continue
                ts = json.loads(times)
                i = next((k for k, v in enumerate(ts) if v is not None), None)
                if i is not None:
                    starts.append((ts[i], hdr[i]))
            starts.sort()
            dirs.append({
                "direction": dtitle or f"{hdr[0]} → {hdr[-1]}", "timetable_stops": hdr,
                "timetable_day_type": dtype, "runs_on_date": dtype in ("매일", di["day_class"]),
                "trips_per_day": len(starts),
                "first": f"{hhmm(starts[0][0])} {starts[0][1]} 출발" if starts else None,
                "last": f"{hhmm(starts[-1][0])} {starts[-1][1]} 출발" if starts else None,
                "service": " · ".join(x for x in [stype if stype != "일반" else "", snote] if x),
                "effective_date": eff})
        res = {"route": r, "day": di, "directions": dirs, "variants": variants[:12], "_geo": {"lines": self._route_lines(r)}}
        if not any(d["runs_on_date"] for d in dirs):
            have = sorted({d["timetable_day_type"] for d in dirs})
            ref = "; ".join(f"{d['direction']}: 첫차 {d['first']}, 막차 {d['last']}" for d in dirs if d["first"])
            res["note"] = (f"{di['date']}({di['weekday']})은 {di['day_class']}인데, 이 노선은 "
                           f"{'·'.join(have)} 시간표만 있음 → 이 날 운행 자료 없음. 참고({'·'.join(have)}): {ref}")
        return res

    def _route_lines(self, r: str, max_lines: int = 4) -> list[dict]:
        """지도용: 노선 변형의 경로 좌표 (정류소 수가 많은 변형부터, 서로 다른 종점 우선)."""
        rids = sorted((rid for rid, m in self.route_meta.items() if _route_match(m["num"], r) and m["use"] == "Y"),
                      key=lambda rid: -len(self._path_ids(rid)))
        out, ends = [], set()
        for rid in rids:
            ids = self._path_ids(rid)
            if not ids or (ids[0], ids[-1]) in ends:
                continue
            ends.add((ids[0], ids[-1]))
            path = [[self.stations[s]["lat"], self.stations[s]["lon"]] for s in ids if s in self.stations]
            # v2.2.3: 선 고르기 칩에 "어디서 → 어디로"를 쓰도록 첫 정류장 이름(from)과 정류장 수(n)
            first = next((s for s in ids if s in self.stations), None)
            out.append({"route": self.route_meta[rid]["num"], "to": self.route_meta[rid]["sub"],
                        "from": self.stations[first]["name"] if first else "", "n": len(path), "path": path})
            if len(out) >= max_lines:
                break
        return out

    def _path_ids(self, rid: str) -> list[str]:
        return [s for (s,) in self.con.execute("SELECT station_id FROM route_stops WHERE route_id=? ORDER BY ord", (rid,))]

    def route_times(self, route: str, station: str | None = None, toward: str | None = None,
                    date: str | None = None, time_from: str | None = None, time_to: str | None = None,
                    limit: int = 40) -> dict:
        di = self.day_info(date)
        r = norm_route(route)
        day = self._day(di)
        trips = [b for b, v in day["valid"].items() if _route_match(v["route_num"], r)]
        if not trips:
            info = self.route_info(r, date)
            return {"route": r, "day": di, "times": [], "note": info.get("error") or "이 날짜에 운행하는 회차 없음",
                    "variants": info.get("variants")}
        ids, name = [], None
        if station:
            ids, name = self._resolve_for_route(station, r)  # 노선 안에서 먼저
            if not ids:
                ids, name, _ = self._resolve_station(station)
            if not ids:
                return {"error": f"'{station}' 정류장을 찾지 못함"}
        tw_ids, tw_name = set(), None
        if toward:  # 노선 안에서 가장 잘 맞는 정류장(들)만 — '중문'이 중문동 같은 앞 정류장에 붙지 않게
            tw, tw_name = self._resolve_for_route(toward, r)
            tw_ids = set(tw)
            if not tw_ids:
                gs = self._station_groups(toward, 0.7, 5)
                tw_ids = {s for g in gs if g["score"] >= gs[0]["score"] - 0.05 for s in g["station_ids"]}
        lo, hi = parse_hhmm(time_from), parse_hhmm(time_to)
        cands = []  # (item, 시간표 표 ID, 그곳에 닿는지, 경로상 그쪽인지)
        for base in trips:
            rows = self.con.execute("SELECT trip_id, ord, station_id, minute, est, route_id FROM stop_times "
                                    "WHERE trip_id >= ? AND trip_id < ? ORDER BY trip_id, ord", (base, base + "$")).fetchall()
            if not rows:
                continue
            if ids:
                hits = [k for k, x in enumerate(rows) if x[2] in ids and k < len(rows) - 1]
                if not hits:
                    continue
            else:
                hits = [0]
            for k in hits:
                arr, on_path = None, False
                if tw_ids:
                    arr = next((x for x in rows[k + 1:] if x[2] in tw_ids), None)
                    on_path = bool({sid for (sid,) in self.con.execute(
                        "SELECT station_id FROM route_stops WHERE route_id=? AND ord>?", (rows[k][5], rows[k][1]))} & tw_ids)
                t = rows[k][3]
                if (lo is not None and t < lo) or (hi is not None and t > hi):
                    continue
                item = {"time": hhmm(t), "est": bool(rows[k][4]), "from": self.stations.get(rows[k][2], {}).get("name"),
                        "toward": self.stations.get(rows[-1][2], {}).get("name"), "_m": t}
                if tw_ids:
                    item["at_toward"] = f"{hhmm(arr[3])} 도착{'(추정)' if arr[4] else ''}" if arr else "그곳까지 가지 않는 회차"
                if day["valid"][base]["notes"]:
                    item["notes"] = day["valid"][base]["notes"]
                cands.append((item, day["valid"][base]["table"], bool(arr), on_path))
        if tw_ids:
            # '○○ 방향' = 그쪽으로 가는 같은 방향(같은 시간표 표)의 회차 전체. 표 안에서 한 회차라도 ○○에 닿으면 그 표는 ○○ 방향.
            # (351번 영주고 방향: 대부분 제주대에서 끝나고 일부만 영주고까지 — v1 정답 기준과 같음, 평가 A06에서 발견)
            tables = {tb for _, tb, reach, _ in cands if reach}
            # 시간표 머리글 순서로도 본다: 머리글에서 출발 정류장 열보다 ○○ 열이 뒤에 있는 표 (머리글 '영주고' 열이
            # 정류소에 연결되지 않아 DB에는 영주고에 닿는 회차가 없는 경우 — 351번)
            for tb in {c[1] for c in cands} - tables:
                hdr = json.loads(self.con.execute("SELECT stops FROM tt_tables WHERE table_id=?", (tb,)).fetchone()[0])
                xs = [B.sim(B.norm(toward), h) for h in hdr]
                xi = max(range(len(hdr)), key=lambda i: xs[i]) if hdr else None
                if xi is None or xs[xi] < 0.7:
                    continue
                if station:
                    ss = [B.sim(B.norm(station), h) for h in hdr]
                    si = max(range(len(hdr)), key=lambda i: ss[i])
                    if ss[si] >= 0.6 and si < xi:
                        tables.add(tb)
                elif xi > 0:
                    tables.add(tb)
            cands = [c for c in cands if c[2] or c[3] or c[1] in tables]
        out = [c[0] for c in cands]
        out.sort(key=lambda x: x["_m"])
        for x in out:
            x.pop("_m")
        res = {"route": r, "station": name or "(회차별 첫 정류장 기준)", "toward": tw_name or toward, "day": di,
               "count": len(out), "times": out[:limit]}
        if len(out) > limit:
            res["truncated"] = f"{len(out)}개 중 {limit}개만"
        return res

    # ---------- 길찾기 ----------
    def _endpoint(self, text) -> dict:
        """'현재 위치' / '33.47,126.54' / 정류장 이름 / 장소 이름 → {lat, lon, label, how, stations?}"""
        if isinstance(text, dict) and "lat" in text:
            ep = {"lat": float(text["lat"]), "lon": float(text["lon"]), "label": text.get("label") or "지정 좌표", "how": "좌표"}
            sts = [str(x) for x in text.get("stations") or [] if str(x) in self.stations]
            if sts:  # 화면에서 정류장으로 정한 끝점 (v2.2 /api/route): 그 정류장은 걷기 0분
                ep.update(stations=sts, how="정류장")
            return ep
        s = str(text or "").strip()
        if s in HERE_WORDS or s.replace(" ", "") in {w.replace(" ", "") for w in HERE_WORDS}:
            if not self.location:
                return {"error": "사용자 위치를 모름 — 출발지를 물어봐야 함"}
            return {"lat": self.location[0], "lon": self.location[1], "label": "현재 위치", "how": "사용자 위치"}
        m = re.fullmatch(r"\s*(3[23]\.\d+)\s*,\s*(12[67]\.\d+)\s*", s)
        if m:
            return {"lat": float(m.group(1)), "lon": float(m.group(2)), "label": "지정 좌표", "how": "좌표"}
        groups = self._station_groups(s, 0.6, 10)
        if groups and groups[0]["score"] >= 0.9:
            g = groups[0]
            # 같은 이름으로 똑같이 잘 맞는 정류장이 1km 안에 여럿이면(공항 1·2·3·6번, 하차전용 …) 모두 걷기 0분으로
            tie = [x for x in groups if x["score"] >= g["score"] - 0.02
                   and P.haversine(g["lat"], g["lon"], x["lat"], x["lon"]) <= 1000]
            ids = [sid for x in tie for sid in x["station_ids"]]
            label = g["name"] if len(tie) == 1 else f"{s} (정류장 {len(tie)}곳)"
            return {"lat": round(sum(x["lat"] for x in tie) / len(tie), 6), "lon": round(sum(x["lon"] for x in tie) / len(tie), 6),
                    "label": label, "how": "정류장 이름", "stations": ids}
        if kakao.available():
            try:
                f = self.find_place(s)
            except Exception as e:  # noqa: BLE001
                f, err = None, str(e)[:80]
            else:
                err = "장소·주소 검색 결과 없음"
            if f and f["place"]:
                p = f["place"]
                if f["via"] == "address":
                    ep = {"lat": p["lat"], "lon": p["lon"], "label": p.get("building") or p["name"],
                          "how": f"카카오 주소 검색({p['address']})"}
                else:
                    ep = {"lat": p["lat"], "lon": p["lon"], "label": p["name"], "how": f"카카오 장소 검색({p['address']})"}
                if f.get("typo_fixed"):
                    ep["typo_fixed"] = f["typo_fixed"]
                return ep
            # v2.2.2 FR-10: 비슷한 정류장 이름으로 몰래 바꾸지 않는다 ('제주시 남성로 7, 1' → 대천환승정류장이 되었음)
            return {"error": f"'{s}' 위치를 정확히 찾지 못함 ({err}) — 후보를 보여 주며 되물을 것",
                    "candidates": [g["name"] for g in groups[:3]]}
        err = "카카오 키 없음"
        if groups:  # 카카오 키가 없을 때만: 비슷한 정류장 이름 (예전 방식)
            g = groups[0]
            return {"lat": g["lat"], "lon": g["lon"], "label": g["name"], "how": f"정류장 이름 유사({g['score']}, {err})",
                    "stations": g["station_ids"]}
        return {"error": f"'{s}' 위치를 찾지 못함 ({err})"}

    def _access(self, ep: dict) -> dict[str, tuple[int, int]]:
        """끝점 → {정류장: (걷는 분, m)}. 보행망이 있고 끝점이 길에서 300m 안이면 도로 거리 (v2.2 4-3절),
        아니면 직선 × 1.3. 끝점의 stations(정류장으로 정한 곳)는 0분. ep에 _wtree(보행 탐색 결과)와 _straight를 남긴다."""
        acc: dict[str, tuple[int, int]] = {}
        sn = self.walk.snap(ep["lat"], ep["lon"]) if self.walk else None
        ep["_straight"] = set()
        if sn is not None:
            tree = self.walk.search(sn, WALK_ACCESS[-1])
            ep["_wtree"] = tree
            road = {}
            for sid, s2 in self.walk.stop_snap.items():
                st = self.stations.get(sid)
                if st is None:
                    continue
                r = self.walk.dist_to(tree, s2._replace(plat=st["lat"], plon=st["lon"]))
                if r is not None:
                    road[sid] = r[0]
            # 길에 붙이지 못한 정류장(추자도 등)은 직선으로
            loose = {sid: P.haversine(ep["lat"], ep["lon"], st["lat"], st["lon"]) for sid, st in self.stations.items()
                     if sid not in self.walk.stop_snap}
            for lim in WALK_ACCESS:
                acc = {sid: (P.walk_min_road(m), round(m)) for sid, m in road.items() if m <= lim}
                for sid, d in loose.items():
                    if d * P.DETOUR <= lim:
                        acc[sid] = (P.walk_min(d), round(d))
                        ep["_straight"].add(sid)
                if acc:
                    break
            ep["walk_basis"] = "road"
        else:
            for radius in (ACCESS_RADIUS, 1200, 2000):
                for sid, st in self.stations.items():
                    d = P.haversine(ep["lat"], ep["lon"], st["lat"], st["lon"])
                    if d <= radius:
                        acc[sid] = (P.walk_min(d), round(d))
                if acc:
                    break
            ep["walk_basis"] = "straight"
            ep["_straight"] = set(acc)
        for sid in ep.get("stations", []):
            acc[sid] = (0, 0)
        return acc

    def _walk_path(self, ep: dict, sid: str) -> list:
        """끝점 → 정류장 걷는 길 좌표 줄 (보행망, 없으면 [])."""
        tree, st = ep.get("_wtree"), self.stations.get(sid)
        if not (self.walk and tree and st) or sid in ep.get("_straight", ()):
            return []
        s2 = self.walk.stop_point(sid, st["lat"], st["lon"])
        return self.walk.path(tree, s2) if s2 else []

    def _walk_between(self, a: str, b: str) -> list:
        """정류장 a → b 걷는 길 좌표 줄 (환승 걷기, 보행망, 없으면 [])."""
        if not self.walk or a not in self.stations or b not in self.stations:
            return []
        sa = self.walk.stop_point(a, self.stations[a]["lat"], self.stations[a]["lon"])
        sb = self.walk.stop_point(b, self.stations[b]["lat"], self.stations[b]["lon"])
        if not sa or not sb:
            return []
        return self.walk.path(self.walk.search(sa, W.TRANSFER_M + 100), sb)

    def plan_trip(self, origin, destination, depart_at: str | None = None, date: str | None = None,
                  arrive_by: str | None = None) -> dict:
        """경로 최대 3개. depart_at(그 시각 이후 출발, 없으면 지금) 또는 arrive_by(그 시각까지 도착, v2.2.2 4-9절).
        경로가 없으면 no_route(오늘 마지막 경로, 내일 첫 경로, 이유: v2.2.2 4-4절)."""
        di = self.day_info(date)
        o, d = self._endpoint(origin), self._endpoint(destination)
        if "error" in o or "error" in d:
            return {"error": o.get("error") or d.get("error"), "origin": o, "destination": d}
        T = parse_hhmm(arrive_by)
        t0 = parse_hhmm(depart_at)
        both = T is not None and t0 is not None
        if T is None and t0 is None:
            t0 = self.now.hour * 60 + self.now.minute if di["date"] == self.now.date().isoformat() else 6 * 60
        day = self._day(di)
        acc, egr = self._access(o), self._access(d)
        straight = P.haversine(o["lat"], o["lon"], d["lat"], d["lon"])
        res = {"origin": _ep_out(o), "destination": _ep_out(d), "day": di, "straight_km": round(straight / 1000, 1), "options": []}
        if T is not None:
            res.update(mode="arrive", arrive_by=hhmm(T))
            if both:
                res["note_time"] = "depart_at과 arrive_by가 함께 와서 arrive_by(도착 시각) 기준으로 찾음"
        else:
            res.update(mode="depart", depart_at=hhmm(t0))
        res = {k: res[k] for k in ("origin", "destination", "mode", "depart_at", "arrive_by", "note_time", "day",
                                   "straight_km", "options") if k in res}
        # 걷는 편이 나은지: 보행망이 있으면 출발 → 도착 도로 거리 WALK_SHORT 이하, 없으면 직선 600m 미만 (v2.2 FR-21)
        road = None
        if o.get("_wtree") and self.walk:
            sd = self.walk.snap(d["lat"], d["lon"])
            r = self.walk.dist_to(o["_wtree"], sd) if sd else None
            if r is not None:
                road = r[0]
        if (road is not None and road <= WALK_SHORT) or (road is None and straight < 600):
            res["note"] = "출발지와 목적지가 가까워 걷는 편이 나음"
            if road is not None:
                res["walk_min"], res["walk_m"], res["walk_basis"] = P.walk_min_road(road), round(road), "road"
                path = self.walk.path(o["_wtree"], sd)
            else:
                res["walk_min"], res["walk_m"], res["walk_basis"] = P.walk_min(straight), round(straight), "straight"
                path = []
            if T is not None:
                res["leave_at"] = hhmm(T - res["walk_min"])
            res["_geo"] = {"origin": [o["lat"], o["lon"], o.get("label", "출발")],
                           "destination": [d["lat"], d["lon"], d.get("label", "도착")],
                           "walk_path": path or [[o["lat"], o["lon"]], [d["lat"], d["lon"]]]}
            return self._with_names(res, o, d)
        net = day["net"]
        if T is None:
            res["options"] = self._depart_options(net, acc, egr, t0, o, d)
        else:
            res["options"], late = self._arrive_options(net, acc, egr, T, o, d)
            if late:
                res["late_option"] = late
        if res["options"] or res.get("late_option"):
            fares = [x for x in res["options"] + ([res["late_option"]] if res.get("late_option") else [])]
            res["fare_basis"] = (f"{F.BASIS}. 요금은 교통카드 기준이고, 환승 할인은 내릴 때 카드를 태그한 뒤 "
                                 f"{F.TRANSFER_MIN}분 안에 다음 버스를 타야 적용(최대 {F.MAX_TRANSFERS}회)")
            if any(F.route_type(x) == "공항 리무진" for o_ in fares for x in o_["routes"]):
                res["fare_basis"] += f". 공항 리무진은 {F.LIMOUSINE_BASIS}"
            res["fare_basis"] += f". {F.CASH_NOTE}"
        res["_geo"] = {"origin": [o["lat"], o["lon"], o.get("label", "출발")],
                       "destination": [d["lat"], d["lon"], d.get("label", "도착")]}
        # 걷기 계산 기준: 모두 도로 / 일부 직선(길에서 먼 끝점·정류장) / 보행망 없음 (v2.2 FR-23)
        legs = [g for x in res["options"] + ([res["late_option"]] if res.get("late_option") else []) for g in x["_legs"]
                if g["kind"].startswith("walk")]
        if not self.walk:
            res["walk_basis"] = "straight"
        else:
            res["walk_basis"] = "mixed" if any(g.get("est") for g in legs) else "road"
        if not res["options"] and not res.get("late_option"):
            ref = T if T is not None else t0
            res["note"] = ("이 시각까지 닿는 경로를 찾지 못함" if T is not None else
                           "이 시각 이후 탈 수 있는 경로를 찾지 못함 (막차 이후, 시간표 없는 노선, 또는 2회 환승으로도 닿지 않음)")
            res["no_route"] = self._no_route(net, acc, egr, ref, di, o, d)
        return self._with_names(res, o, d)

    # ---------- v2.3.2 외국어 이름 (tasks/prd-nearest-stop-lang-v2.3.2.md 4-8, FR-42) ----------
    def names(self) -> "N.Names":
        """정류장 이름 표 × 3언어 + 외국어 장소 검색 (서버 하나에 하나)."""
        return N.shared([st["name"] for sid, st in self.stations.items() if self.station_routes.get(sid)])

    def _with_names(self, res: dict, o: dict, d: dict) -> dict:
        """출발·도착 이름 중 정류장 이름 표에 없는 것(카카오 장소·주소)의 외국어 이름 → res['_names'] (화면만 씀)."""
        nm = self.names()
        labels = [e.get("label") for e in (o, d) if e.get("label") and e.get("how") != "사용자 위치"]
        extra = {x: nm.names_of(x) for x in labels if x not in nm.table["en"]}
        if extra:
            res["_names"] = extra
        return res

    def _finish(self, opts: list[dict], key, dominated) -> list[dict]:
        """선택지 걸러 정렬하고 계산용 키(_arrive, _leave)를 뺀다."""
        opts = [x for x in opts if not any(dominated(x, y) for y in opts)]
        opts.sort(key=key)
        for x in opts:
            x.pop("_arrive", None)
            x.pop("_leave", None)
        return opts[:3]

    def _depart_options(self, net, acc, egr, t0: int, o: dict, d: dict) -> list[dict]:
        """t0 이후 출발: 가장 빠른 경로 + 다음 출발 경로들 (v2.2까지의 plan_trip 그대로)."""
        opts, seen, start = [], set(), t0
        for _ in range(4):
            found = net.plan(acc, egr, start)
            if not found:
                break
            for j in found:
                key = tuple((l["trip"].trip_id if l["type"] == "bus" else l["type"]) for l in j["legs"])
                if key not in seen:
                    seen.add(key)
                    opts.append(self._format_journey(j, t0, o, d))
            first_bus = next((l for l in found[0]["legs"] if l["type"] == "bus"), None)
            if not first_bus or len(opts) >= 3:
                break
            walk0 = found[0]["legs"][0]["minutes"] if found[0]["legs"][0]["type"] == "walk_access" else 0
            start = first_bus["board_time"] - walk0 + 1
        # 환승 1회는 5분으로 친다: 환승을 더 해서 5분도 안 빨라지는 경로는 뺀다 (예: 1분 빠르려고 1정거장 더 갈아타기)
        return self._finish(opts, key=lambda x: (x["_arrive"] + TRANSFER_COST * x["transfers"], x["_arrive"]),
                            dominated=lambda x, y: y["transfers"] < x["transfers"] and
                            y["_arrive"] - x["_arrive"] < TRANSFER_COST * (x["transfers"] - y["transfers"]))

    @staticmethod
    def _latest_depart(net, acc, egr, lo: int, hi: int, ok, cache: dict | None = None):
        """[lo, hi]에서 ok(경로 탐색 결과)가 참인 가장 늦은 출발 시각 → (t, 결과). lo에서도 거짓이면 (None, lo의 결과).
        회차는 앞지르지 않는다고 보므로(planner._earliest_trip과 같은 가정) 늦게 떠날수록 도착도 같거나 늦다 → 이분 탐색.
        돌려주는 t는 늘 ok를 직접 확인한 값이다 (가정이 틀려도 틀린 경로는 내지 않음)."""
        cache = {} if cache is None else cache

        def f(t):
            if t not in cache:
                cache[t] = net.plan(acc, egr, t)
            return cache[t]
        if not ok(f(lo)):
            return None, f(lo)
        if ok(f(hi)):
            return hi, f(hi)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if ok(f(mid)):
                lo = mid
            else:
                hi = mid
        return lo, f(lo)

    def _arrive_options(self, net, acc, egr, T: int, o: dict, d: dict) -> tuple[list[dict], dict | None]:
        """T까지 도착하는 경로, 가장 늦게 떠나는 것부터 최대 3개 (v2.2.2 FR-36 ~ FR-41). 없으면 ([], 늦는 경로 하나)."""
        lo = max(T - ARRIVE_WINDOW, 0)
        cache: dict = {}
        opts, seen, cut = [], set(), T
        for _ in range(4):
            t, found = self._latest_depart(net, acc, egr, lo, cut, lambda r, c=cut: bool(r) and min(j["arrive"] for j in r) <= c, cache)
            if t is None:
                break
            js = [j for j in found if j["arrive"] <= cut]
            for j in js:
                key = tuple((l["trip"].trip_id if l["type"] == "bus" else l["type"]) for l in j["legs"])
                if key not in seen:
                    seen.add(key)
                    x = self._format_journey(j, t, o, d)
                    x.pop("wait_min", None)
                    x["slack_min"] = T - x["_arrive"]
                    opts.append(x)
            if len(opts) >= 3:
                break
            cut = min(j["arrive"] for j in js) - 1
            if cut <= lo:
                break
        if opts:
            # 늦게 떠나고 환승이 적은 것 먼저. 다른 경로가 환승이 같거나 적고, 같거나 먼저 닿고, (환승 1회 = 5분으로 쳐서)
            # 더 늦게 떠나면 뺀다. 더 일찍 떠나 더 일찍 닿는 '한 대 앞 경로'는 여유가 있으므로 남긴다
            return self._finish(opts, key=lambda x: (-(x["_leave"] - TRANSFER_COST * x["transfers"]), -x["_leave"]),
                                dominated=lambda x, y: y["transfers"] <= x["transfers"] and y["_arrive"] <= x["_arrive"] and
                                x["_leave"] - y["_leave"] < TRANSFER_COST * (x["transfers"] - y["transfers"])), None
        early = cache.get(lo) or net.plan(acc, egr, lo)
        if not early:
            return [], None
        j = min(early, key=lambda j: j["arrive"])
        x = self._format_journey(j, lo, o, d)
        x.pop("wait_min", None)
        x["late_min"] = x["_arrive"] - T
        x.pop("_arrive", None)
        x.pop("_leave", None)
        return [], x

    def _no_route(self, net, acc, egr, ref: int, di: dict, o: dict, d: dict) -> dict:
        """경로가 없을 때: 그날 ref 전에 마지막으로 떠날 수 있었던 시각, 다음 날 첫 경로, 이유 (v2.2.2 FR-15)."""
        out = {"last_today": None, "next_day": None, "reason": None}
        start = min(DAY_START, ref)
        t, found = self._latest_depart(net, acc, egr, start, ref, bool)
        if t is not None and found:
            out["last_today"] = max(self._format_journey(j, t, o, d)["leave_at"] for j in found)
        nd = self.day_info(Date.fromisoformat(di["date"]) + timedelta(days=1))
        opts = self._depart_options(self._day(nd)["net"], acc, egr, NEXT_DAY_FROM, o, d)
        if opts:
            for x in opts:
                x.pop("wait_min", None)
            out["next_day"] = {"day": nd, "options": opts[:2]}
        out["reason"] = "after_last" if out["last_today"] else ("none_today" if out["next_day"] else "none")
        return out

    def _format_journey(self, j: dict, t0: int, o: dict | None = None, d: dict | None = None) -> dict:
        nm = lambda sid: self.stations.get(sid, {}).get("name", sid)  # noqa: E731
        o, d = o or {}, d or {}
        lg = j["legs"]
        # 걷기 단계마다 직선 어림인지 (v2.2): 출발 쪽은 o, 도착 쪽은 d의 _straight, 환승은 planner의 basis
        last_bus = next((l for l in reversed(lg) if l["type"] == "bus"), None)
        egress_stop = last_bus["alight_stop"] if last_bus else None
        st_o, st_d = o.get("_straight", set()), d.get("_straight", set())
        for l in lg:
            if l["type"] == "walk_access":
                l["est"] = l["to"] in st_o
            elif l["type"] == "walk_transfer":
                l["est"] = l.get("basis") == "straight"
        egress_path = []
        if len(lg) >= 2 and lg[-2]["type"] == "walk_transfer" and lg[-1]["type"] == "walk_egress":
            # 내린 뒤 옆 정류장까지 걷고 다시 목적지로 걷는 것은 '걷기' 하나로
            w, e = lg[-2], lg[-1]
            e_est = w["to"] in st_d
            egress_path = self._walk_between(w["from"], w["to"])
            tail = self._walk_path(d, w["to"])[::-1] if d else []
            egress_path = egress_path + tail[1:] if egress_path and tail else []
            j = {**j, "legs": lg[:-2] + [{"type": "walk_egress", "minutes": w["minutes"] + e["minutes"],
                                           "meters": w["meters"] + e["meters"], "est": w.get("est") or e_est}]}
        elif lg and lg[-1]["type"] == "walk_egress":
            lg[-1]["est"] = egress_stop in st_d
            egress_path = self._walk_path(d, egress_stop)[::-1] if d and egress_stop else []
        legs, buses = [], [l for l in j["legs"] if l["type"] == "bus"]
        card = []  # 화면이 언어마다 그리는 구조화된 단계 (DESIGN_v2.1.1.md 3-4). 한국어 steps는 LLM용으로 그대로
        leave = buses[0]["board_time"] - (j["legs"][0]["minutes"] if j["legs"][0]["type"] == "walk_access" else 0)
        # g: 이 단계의 지도 그림 번호. _geo는 아래에서 j["legs"] 하나에 하나씩 같은 순서로 만든다 (v2.4.1 FR-19)
        for gi, l in enumerate(j["legs"]):
            about = "약 " if l.get("est") else ""  # 직선으로 어림한 걷기 (v2.2 FR-24)
            if l["type"] == "walk_access":
                if l["minutes"]:
                    legs.append(f"걷기 {about}{l['minutes']}분({l['meters']}m) → {nm(l['to'])} 정류장")
                    card.append({"kind": "walk_access", "min": l["minutes"], "m": l["meters"], "to": nm(l["to"]),
                                 "est": bool(l.get("est")), "g": gi})
            elif l["type"] == "walk_transfer":
                legs.append(f"환승 걷기 {about}{l['minutes']}분({l['meters']}m): {nm(l['from'])} → {nm(l['to'])}")
                card.append({"kind": "walk_transfer", "min": l["minutes"], "m": l["meters"],
                             "from": nm(l["from"]), "to": nm(l["to"]), "est": bool(l.get("est")), "g": gi})
            elif l["type"] == "bus":
                tr = l["trip"]
                card.append({"kind": "bus", "route": tr.route_num, "board": nm(l["board_stop"]),
                             "board_time": hhmm(l["board_time"]), "board_est": bool(l["board_est"]),
                             "next": nm(l["next_stop"]), "last": nm(l["last_stop"]), "alight": nm(l["alight_stop"]),
                             "alight_time": hhmm(l["alight_time"]), "alight_est": bool(l["alight_est"]),
                             "stops": l["n_stops"], "note": tr.notes or "", "g": gi,
                             # v2.6.1 FR-9: 탈 곳·내릴 곳 정류장 번호 (실시간 도착을 찾을 때. '_legs'라 Gemini에는 가지 않음)
                             "bs": l["board_stop"], "as": l["alight_stop"]})
                legs.append(f"{tr.route_num}번 탑승 {nm(l['board_stop'])} {hhmm(l['board_time'])}"
                            f"{'(추정)' if l['board_est'] else ''} (다음 정류장 {nm(l['next_stop'])}, 종점 {nm(l['last_stop'])} 방면)"
                            f" → {nm(l['alight_stop'])} {hhmm(l['alight_time'])}{'(추정)' if l['alight_est'] else ''} 하차"
                            f", {l['n_stops']}개 정류장{(' · ' + tr.notes) if tr.notes else ''}")
            elif l["type"] == "walk_egress" and l["minutes"]:
                legs.append(f"걷기 {about}{l['minutes']}분({l['meters']}m) → 목적지")
                card.append({"kind": "walk_egress", "min": l["minutes"], "m": l["meters"], "est": bool(l.get("est")), "g": gi})
        # 지도용 좌표 (LLM에는 보내지 않음: '_'로 시작하는 키는 agent가 뺀다)
        pt = lambda sid: [self.stations[sid]["lat"], self.stations[sid]["lon"]] if sid in self.stations else None  # noqa: E731
        geo = []
        for l in j["legs"]:
            if l["type"] == "bus":
                # v2.5.2 FR-40: 내리기 1정거장 전 정류장 (내릴 곳 바로 앞부터 거꾸로 보아 좌표가 있는 첫 정류장, 한 정거장만 타면 탄 곳)
                prev = next((s for s in reversed(l["stops_seq"][:-1]) if pt(s)), l["board_stop"])
                geo.append({"kind": "bus", "route": l["trip"].route_num,
                            "path": [p for p in (pt(s) for s in l["stops_seq"]) if p],
                            "board": [*pt(l["board_stop"]), nm(l["board_stop"]), hhmm(l["board_time"])],
                            "alight": [*pt(l["alight_stop"]), nm(l["alight_stop"]), hhmm(l["alight_time"])],
                            "prev": [*pt(prev), nm(prev)]})
            elif l["type"] == "walk_transfer":  # v2.2: 길을 따라 그린 좌표 줄 (보행망이 없으면 두 정류장 직선)
                geo.append({"kind": "walk", "path": self._walk_between(l["from"], l["to"]) or [pt(l["from"]), pt(l["to"])]})
            elif l["type"] == "walk_access":
                path = self._walk_path(o, l["to"]) if l["minutes"] else []
                geo.append({"kind": "walk", "from": "origin", "path": path or [pt(l["to"])]})
            elif l["type"] == "walk_egress":
                geo.append({"kind": "walk", "to": "destination", "path": egress_path})
        return {"leave_at": hhmm(leave), "arrive_at": hhmm(j["arrive"]), "total_min": j["arrive"] - leave,
                "wait_min": leave - t0, "transfers": len(buses) - 1, "routes": [b["trip"].route_num for b in buses],
                "steps": legs, "fare": self._journey_fare(buses), "_arrive": j["arrive"], "_leave": leave, "_geo": geo, "_legs": card}

    # ---------- 요금 (v2.1) ----------
    def _journey_fare(self, buses: list[dict]) -> dict:
        """경로의 버스 구간으로 요금·환승 할인 판정 (fares.py, 공식 규칙). 급행은 탄 구간 거리로, 공항 리무진은 구간 요금표로."""
        rides, est = [], False
        for l in buses:
            tr, km, secs = l["trip"], None, None
            typ = F.route_type(tr.route_num)
            if typ == "급행":
                km, e = self._ride_km(tr.route_ids, l["board_stop"], l["alight_stop"], l["stops_seq"])
                est = est or e
            elif typ == "공항 리무진":
                secs = self._limo_sections(tr.route_num, tr.route_ids, [l["board_stop"]], [l["alight_stop"]])
            rides.append({"route": tr.route_num, "board_time": l["board_time"], "alight_time": l["alight_time"], "km": km,
                          "sections": secs})
        out = F.summary_for_trip(rides)
        if est:
            out.setdefault("notes", []).append("급행 거리 일부는 정류장 직선거리로 추정")
        return out

    def _route_dists(self, rid: str) -> list[tuple[str, int]]:
        if rid not in self._dist_cache:
            self._dist_cache[rid] = self.con.execute(
                "SELECT station_id, dist FROM route_stops WHERE route_id=? ORDER BY ord", (rid,)).fetchall()
        return self._dist_cache[rid]

    def _limo_sections(self, num: str, route_ids: list[str], boards: list[str], alights: list[str]) -> tuple | None:
        """공항 리무진: 탄·내린 정류장의 요금표 구간 ((lo, hi), (lo, hi)). 노선 변형마다 운행 순서로 찾는다.
        후보가 여럿이면 요금이 하나로 정해지는(요금표에 있는) 쪽을 고른다. 못 찾으면 None."""
        tb = F.limousine_table(num)
        if not tb:
            return None
        nm = lambda s: self.stations.get(s, {}).get("name", "")  # noqa: E731
        # 같은 요금표 정류장이면 방향이 다른 정류소(예: 컨벤션센터 가는 쪽·오는 쪽)도 같은 곳으로 본다
        b_keys = {F.limousine_stop(tb, nm(s)) for s in boards} - {None}
        a_keys = {F.limousine_stop(tb, nm(s)) for s in alights} - {None}
        best = None
        for rid in route_ids:
            sids = [s for s, _ in self._route_dists(rid)]
            secs = F.limousine_sections(tb, [nm(s) for s in sids])
            is_b = [s in boards or (sc is not None and sc[0] == sc[1] and sc[0] in b_keys) for s, sc in zip(sids, secs)]
            is_a = [s in alights or (sc is not None and sc[0] == sc[1] and sc[0] in a_keys) for s, sc in zip(sids, secs)]
            for i, s in enumerate(sids):
                if not is_b[i] or not secs[i]:
                    continue
                j = next((k for k in range(i + 1, len(sids)) if is_a[k] and secs[k]), None)
                if j is None:
                    continue
                cand = (secs[i], secs[j])
                exact = secs[i][0] == secs[i][1] and secs[j][0] == secs[j][1]
                if best is None or (exact and not best[1]):
                    best = (cand, exact)
        return best[0] if best else None

    def _ride_km(self, route_ids: list[str], board: str, alight: str, stops_seq: list[str] | None = None) -> tuple[float | None, bool]:
        """(탄 정류장~내린 정류장 도로 거리 km, 추정 여부). 공공 API 경유 정류소의 기점 거리(routeDist)를 쓰고,
        왕복 회차(변형 2개)는 이어 붙인다. 찾지 못하면 지나는 정류장 직선거리 합 × 1.1."""
        seq: list[tuple[str, float]] = []
        for rid in route_ids:
            rows = self._route_dists(rid)
            if not rows:
                continue
            off = 0.0
            if seq:
                off = seq[-1][1] - (rows[0][1] or 0) if seq[-1][0] == rows[0][0] else seq[-1][1]
                if seq[-1][0] == rows[0][0]:
                    rows = rows[1:]
            seq += [(sid, (d or 0) + off) for sid, d in rows]
        i = next((k for k, x in enumerate(seq) if x[0] == board), None)
        j = next((k for k in range(i + 1, len(seq)) if seq[k][0] == alight), None) if i is not None else None
        if i is not None and j is not None:
            return round((seq[j][1] - seq[i][1]) / 1000, 1), False
        if stops_seq and len(stops_seq) >= 2:
            pts = [self.stations[s] for s in stops_seq if s in self.stations]
            m = sum(P.haversine(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(pts, pts[1:]))
            return round(m * 1.1 / 1000, 1), True
        return None, True

    def bus_fare(self, route: str, board: str | None = None, alight: str | None = None,
                 age: str | None = None, payment: str | None = None) -> dict:
        """노선 하나의 요금. 탈·내릴 정류장을 주면 급행은 그 구간 거리로, 공항 리무진은 구간 요금표로 계산."""
        r = norm_route(route)
        typ = F.route_type(r)
        km, b_name, a_name, note, secs = None, None, None, None, None
        if typ == "공항 리무진" and board and alight:
            b_ids, b_name = self._resolve_for_route(board, r)
            a_ids, a_name = self._resolve_for_route(alight, r)
            rids = [rid for rid, m in self.route_meta.items() if _route_match(m["num"], r) and m["use"] == "Y"]
            secs = self._limo_sections(r, rids, b_ids, a_ids) if b_ids and a_ids else None
            if secs is None:
                note = "두 정류장을 이 노선의 같은 방향 경로에서 찾지 못해 요금표 전체 범위로 계산"
        if typ == "급행" and board and alight:
            b_ids, b_name = self._resolve_for_route(board, r)
            a_ids, a_name = self._resolve_for_route(alight, r)
            best = None
            for rid, m in self.route_meta.items():
                if not _route_match(m["num"], r) or m["use"] != "Y":
                    continue
                rows = self._route_dists(rid)
                for i, (sid, d) in enumerate(rows):
                    if sid not in b_ids:
                        continue
                    for sid2, d2 in rows[i + 1:]:
                        if sid2 in a_ids:
                            if best is None or d2 - d < best:
                                best = d2 - d
                            break
            if best is not None:
                km = round(best / 1000, 1)
            else:
                note = "두 정류장을 이 노선의 같은 방향 경로에서 찾지 못해 거리 요금을 범위로 계산"
        f = F.ride_fare(r, age, payment, km, secs)
        res = {"route": r, "type": f["type"], "age": f"{f['age']}({F.AGE_RANGE[f['age']]})", "payment": f["pay"],
               "fare": F.won(f["total"])}
        if typ == "급행":
            res["detail"] = (f"기본 {F.won(f['base'])}(20km까지, 탈 때) + 거리 요금 {F.won(f['extra'])}(내릴 때)"
                             if f["pay"] == F.CARD else "현금은 최대 요금")
        elif typ == "공항 리무진":
            res["detail"] = f"{f['table']}번 구간 요금표 기준 (요금표에 카드·현금 구분이 없음)"
            if f.get("section"):
                res["section"] = f["section"]
        if km is not None or secs is not None:
            if km is not None:
                res["km"] = km
            res["board"], res["alight"] = b_name, a_name
        res["all_ages"] = {a: {"카드": F.won(F.ride_fare(r, a, F.CARD, km, secs)["total"]),
                               "현금": F.won(F.ride_fare(r, a, F.CASH, km, secs)["total"])} for a in F.AGES}
        notes = f["notes"] + ([note] if note else [])
        if notes:
            res["notes"] = notes
        res["transfer_rule"] = F.TIPS[0]
        res["cash_note"] = F.CASH_NOTE
        res["basis"] = F.BASIS + (f"; {F.LIMOUSINE_BASIS}" if typ == "공항 리무진" else "")
        return res

    def bus_info(self, query: str) -> dict:
        """공식 이용 안내(요금·환승·교통카드·복지카드·공항 리무진·공지) 검색."""
        return self.info.search(query, today=self.now.date())


def _in_range(md: str, rng: str) -> bool:
    """md='12-01', rng='11-01~02-28' (해를 넘는 기간 포함)."""
    a, b = rng.split("~")
    return a <= md <= b if a <= b else (md >= a or md <= b)


def _ep_out(e: dict) -> dict:
    """경로 결과의 출발·도착 (LLM이 봄). 사용자 위치는 좌표를 빼고 이름만 (v2.2.2 FR-22, 지도는 _geo로 그림)."""
    keys = ("label", "how", "typo_fixed") if e.get("how") == "사용자 위치" else ("label", "how", "lat", "lon", "typo_fixed")
    return {k: e[k] for k in keys if k in e}


# ---------- v2.2.2 장소 찾기 (tasks/prd-questions-time-lang-v2.2.2.md 4-1 ~ 4-3절) ----------
# 주소 모양: '남성로 7', '광양9길 10', '이도이동 1176-1'
ADDR_RE = re.compile(r"(?:로|길)\s*\d+(?:-\d+)?|(?:동|리)\s+\d+(?:-\d+)?")
TYPO_SWAP = {1: 5, 5: 1, 3: 7, 7: 3}  # 한글 중성 번호: ㅐ↔ㅔ, ㅒ↔ㅖ (소리가 같아 가장 흔한 오타)
TYPO_MAX_SYLL = 3                     # 바꿔 볼 음절은 앞에서 3개까지 → 조합 최대 7개


def _pnorm(s: str) -> str:
    """장소 이름 비교용: 앞의 '제주특별자치도 '를 떼고 띄어쓰기를 뺀다."""
    s = re.sub(r"^\s*제주(?:특별자치)?도\s+", "", str(s or ""))
    return re.sub(r"\s+", "", s).lower()


def address_like(s: str) -> bool:
    return bool(ADDR_RE.search(str(s or "")))


def address_query(s: str) -> str:
    """주소 검색에 넘길 글: 쉼표·괄호 뒤와 '…호/층'은 뗀다 ('제주시 남성로 7, 1' → '제주시 남성로 7')."""
    s = re.split(r"[,，(（]", str(s or ""))[0]
    s = re.sub(r"\s+\d+\s*(?:호|층).*$", "", s)
    return s.strip()


def typo_variants(q: str) -> list[str]:
    """ㅐ↔ㅔ, ㅒ↔ㅖ를 바꾼 글자들, 바꾼 음절이 많은 것부터. '제주' 낱말 안은 바꾸지 않는다 (FR-12·13)."""
    chars = list(str(q or ""))
    keep = {i for m in re.finditer("제주", q) for i in range(m.start(), m.end())}
    idx = []
    for i, ch in enumerate(chars):
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172 and i not in keep and (c // 28) % 21 in TYPO_SWAP:
            idx.append(i)
    idx = idx[:TYPO_MAX_SYLL]
    out = []
    for k in range(len(idx), 0, -1):
        for combo in itertools.combinations(idx, k):
            cs = chars[:]
            for i in combo:
                c = ord(cs[i]) - 0xAC00
                cho, jung, jong = c // 588, (c // 28) % 21, c % 28
                cs[i] = chr(0xAC00 + (cho * 21 + TYPO_SWAP[jung]) * 28 + jong)
            out.append("".join(cs))
    return out


def pick_place(query: str, places: list[dict], near: tuple[float, float] | None = None) -> tuple[dict | None, str | None]:
    """카카오 후보(이름이 잘 맞는 순) 중 하나 → (장소, match). FR-2:
    1) 이름이 검색어와 같은 곳  2) 검색어 + '…점'(체인 지점)  3) 카카오 1등. 1·2에서 여럿이면 가까운 곳."""
    if not places:
        return None, None
    q = _pnorm(query)
    dist = (lambda p: P.haversine(near[0], near[1], p["lat"], p["lon"])) if near else (lambda p: 0)  # noqa: E731
    exact = [p for p in places if _pnorm(p["name"]) == q]
    if exact:
        return min(exact, key=dist), "exact"
    branch = [p for p in places if len(q) >= 2 and (n := _pnorm(p["name"])).startswith(q) and len(n) > len(q) and n.endswith("점")]
    if branch:
        return min(branch, key=dist), "prefix"
    return places[0], "top"


def _route_key(r: str):
    m = re.match(r"(\d+)(?:-(\d+))?", r)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (10 ** 6, 0)


def _route_match(have: str, want: str) -> bool:
    """'43' 질문은 43-1·43-2·43-3에, '302'는 302에만 (302-1 같은 수요맞춤형 번호는 따로)."""
    have, want = norm_route(have), norm_route(want)
    if have == want:
        return True
    return want == "43" and have.startswith("43-")


# ---------- v2.6.1 실시간 계산 (순수 함수, tasks/prd-realtime-bus-v2.6.1.md 4-2. 시각은 그날 0시부터 분) ----------
def _hm(m: int | None) -> str | None:
    """분 → 'HH:MM' (자정 넘김 표시 없이, 화면과 주고받는 값)."""
    return None if m is None else f"{int(m) // 60 % 24:02d}:{int(m) % 60:02d}"


def _near_min(hm, now_m: int) -> int:
    """'HH:MM' → 분. 지금보다 12시간 넘게 이르면 다음 날 (밤에 찾은 00:10 출발)."""
    if isinstance(hm, int):
        return hm
    m = int(hm[:2]) * 60 + int(hm[3:5])
    return m + 1440 if m < now_m - 720 else m


def _left_sec(eta: datetime, now: datetime) -> int:
    return int((eta - now).total_seconds())


def live_match(etas: list[int], scheds: list[int]) -> dict[int, int]:
    """실시간 차(도착 예정, 이른 차례)를 시간표 회차(이른 차례)에 → {회차 자리: 차 자리} (FR-8).
    도착 예정 − 시간표가 LIVE_EARLY ~ LIVE_LATE분인 짝만. 앞차는 앞 회차에 (앞지르지 않는다고 봄), 짝을 되도록 많이,
    그 안에서 차이의 합이 가장 작게. 같으면 이른 회차."""
    n, m, skip = len(etas), len(scheds), 100
    cost = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        cost[i][m] = skip + cost[i + 1][m]
    how = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            d = etas[i] - scheds[j]
            c = [(abs(d) + cost[i + 1][j + 1], 0)] if LIVE_EARLY <= d <= LIVE_LATE else []
            c += [(cost[i][j + 1], 1), (skip + cost[i + 1][j], 2)]
            cost[i][j], how[i][j] = min(c)
    out, i, j = {}, 0, 0
    while i < n and j < m:
        w = how[i][j]
        if w == 0:
            out[j] = i
        i, j = i + (w != 1), j + (w != 2)
    return out


def live_earlier(leg: dict, k: int, ready: float, board: int) -> dict | None:
    """회차 k보다 앞 회차에 붙었거나 회차가 없는 차 가운데, 걸어가 탈 수 있고(ready 뒤) 3분 이상 빠른 가장 이른 차 (FR-13)."""
    trip_of = {v: t for t, v in leg["match"].items()}
    for n, v in enumerate(leg["veh"]):
        if trip_of.get(n, -1) < k and ready <= v["eta"] <= board - 3:
            return {**v, "k": trip_of.get(n)}
    return None


def live_board(leg: dict, k: int) -> int:
    """회차 k가 탈 곳에 오는 때: 실시간 차가 붙었으면 도착 예정, 아니면 시간표."""
    return leg["veh"][leg["match"][k]]["eta"] if k in leg["match"] else leg["trips"][k]["bt"]


def live_later(leg: dict, k: int, need: int) -> int | None:
    """회차 k 뒤에서 need(분)에 탈 수 있는 첫 회차."""
    return next((n for n in range(k + 1, len(leg["trips"])) if live_board(leg, n) >= need), None)


def live_pick(leg: dict, g: dict) -> int:
    """시간표로 찾은 그 회차의 자리 (타는 때가 같은 것, 여럿이면 내리는 때가 가까운 것)."""
    return min((i for i, t in enumerate(leg["trips"]) if t["bt"] == g["bt"]), key=lambda i: abs(leg["trips"][i]["at"] - g["at"]))


def live_xfer(route: str, leg: dict, k: int, need: int, live: bool = True) -> tuple[dict, int | None]:
    """이어 타기 (FR-12): need(내려서 걸어간 때) 뒤로 회차 k까지 몇 분 → ({slack, v: ok|tight|miss, next}, 탈 회차).
    놓치면(miss) 그 뒤의 탈 수 있는 첫 회차로. live = 앞뒤에 실시간이 하나라도 있음 (없으면 시간표 그대로 ok)."""
    slack = live_board(leg, k) - need
    v = "ok" if slack >= P.TRANSFER_SLACK or not live else "tight" if slack >= 0 else "miss"
    nx = None
    if v == "miss":
        k = live_later(leg, k, need)
        nx = None if k is None else {"route": route, "time": _hm(live_board(leg, k))}
    return {"slack": slack, "v": v, "next": nx}, k


def live_option(opt: dict, now: int, legs: list[dict]) -> dict:
    """경로 하나를 실시간으로 다시 셈한다 (FR-11 ~ 13). opt: {walk, egress, legs: [{route, bt, at, xw}]}, now: 지금(그날 0시부터 초),
    legs: 단계마다 {trips: [{bt, at, est}], veh: [{eta(분), sec(초), left}], match: {회차: 차}}. 실시간 차가 하나도 없으면 시간표 값 그대로.
    in = 도착까지 남은 초 (화면이 '몇 분 뒤'를 스스로 줄여 가게)."""
    now_m = now // 60
    ready = now_m + (opt.get("walk") or 0)
    out = {"legs": [], "earlier": None, "gone": None, "xfers": [], "leave": None, "arrive": None, "live": False, "changed": False}
    cur = []  # 단계마다 고른 회차 자리
    for g, L in zip(opt["legs"], legs):
        k = live_pick(L, g)
        cur.append(k)
        v = L["veh"][L["match"][k]] if k in L["match"] else None
        out["legs"].append({"eta": _hm(v["eta"]), "in": v["sec"] - now, "left": v["left"],
                            "late": None if L["trips"][k].get("est") else v["eta"] - g["bt"]} if v else None)
    out["live"] = any(out["legs"])

    k, t = cur[0], live_board(legs[0], cur[0])
    if out["legs"][0] and t < ready:  # FR-12b: 걸어가서는 못 타는 차 → 다음 회차로
        k = live_later(legs[0], k, ready)
        out["gone"] = {"eta": _hm(t), "next": None if k is None else {"route": opt["legs"][0]["route"], "time": _hm(live_board(legs[0], k))}}
        out["changed"] = True
        if k is None:
            return out
        t = live_board(legs[0], k)
    e = live_earlier(legs[0], k, ready, t)
    if e:
        out["earlier"] = {"eta": _hm(e["eta"]), "in": e["sec"] - now,
                          "sched": None if e["k"] is None else _hm(legs[0]["trips"][e["k"]]["bt"])}
    first, sched = t, opt["legs"][0]["bt"]
    plain = sched - (opt.get("walk") or 0)
    late = first - sched
    out["leave"] = _hm(first - (opt.get("walk") or 0) - LIVE_LEAVE_SPARE if late >= 3 else min(plain, first - (opt.get("walk") or 0)))
    for i, g in enumerate(opt["legs"]):
        tr = legs[i]["trips"][k]
        off = t + tr["at"] - tr["bt"]
        if i == len(opt["legs"]) - 1:
            out["arrive"] = _hm(off + (opt.get("egress") or 0))
            out["changed"] = out["changed"] or abs(off - g["at"]) >= LIVE_SHOW
            break
        x, k = live_xfer(opt["legs"][i + 1]["route"], legs[i + 1], cur[i + 1], off + (g.get("xw") or 0), out["live"])
        out["xfers"].append(x)
        out["changed"] = out["changed"] or x["v"] == "miss"
        if k is None:  # 오늘은 이어 탈 버스가 없음
            break
        t = live_board(legs[i + 1], k)
    return out


def live_order(opts: list[dict], lives: list[dict | None]) -> list[int]:
    """실시간으로 다시 본 카드 차례 (FR-19): 도착 + 5분 × 환승 수가 작은 것부터 (_depart_options의 차례와 같은 식). 도착을 모르면 맨 뒤.
    도착은 화면에 보이는 것과 같은 값: 실시간으로 3분 이상 달라졌으면(changed) 그 값, 아니면 시간표."""
    def key(i: int):
        o, v = opts[i], lives[i]
        plain = (o["legs"][-1]["at"] + (o.get("egress") or 0)) if o["legs"] else 0
        if not v or not v["changed"]:
            a = plain
        elif v["arrive"] is None:
            return (10 ** 6, 0, i)
        else:
            a = _near_min(v["arrive"], plain)
        return (a + TRANSFER_COST * max(0, len(o["legs"]) - 1), a, i)
    return list(range(len(opts))) if any(not o["legs"] for o in opts) else sorted(range(len(opts)), key=key)  # 모르는 카드가 있으면 그대로


def main() -> int:
    args = sys.argv[1:]
    now = None
    if "--now" in args:
        i = args.index("--now")
        now = datetime.strptime(args[i + 1], "%Y-%m-%d %H:%M")
        args = args[:i] + args[i + 2:]
    loc = None
    if "--loc" in args:
        i = args.index("--loc")
        loc = tuple(float(x) for x in args[i + 1].split(","))
        args = args[:i] + args[i + 2:]
    db = BusDB(now=now, location=loc)
    fn, kw = args[0], dict(a.split("=", 1) for a in args[1:])
    kw = {k: (int(v) if re.fullmatch(r"-?\d+", v) and k in ("limit", "radius_m") else v) for k, v in kw.items()}
    print(json.dumps(getattr(db, fn)(**kw), ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
