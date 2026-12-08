"""경로 탐색: RAPTOR (DESIGN_v2.md 6장).

Network = 하루치(요일 구분 × 동절기 여부) 운행 회차를 '패턴'(정류소 순서가 같은 회차 묶음)으로 정리한 것.
plan() = 출발 접근(걷기) → 라운드 k마다 버스 1번 더 타기 → 환승 걷기 → 도착 접근(걷기).

- 왕복 회차(302 등)는 DB에서 구간 2개(trip_id, trip_id#1)로 나뉘어 있으므로 여기서 하나로 잇는다(갈아타지 않음).
- 걷는 시간 = 직선거리 × 1.3 ÷ 75m/분 (시속 4.5km), 환승 여유 최소 5분, 환승 걷기 300m 이내.
  v2.2: 보행망(walknet, data/walk.db)이 있으면 환승 걷기는 도로 거리 400m 이하 정류장 쌍, 걷는 분 = 도로 거리 ÷ 75m
  (1.3을 곱하지 않음). 길에 붙이지 못한 정류장만 예전 방식. 걷기 단계마다 basis = "road" | "straight".
  (환승 여유: 앞 버스에서 내려 갈아탈 정류장에 닿은 뒤(걷기 포함) 다음 버스 출발까지 최소 시간)
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field

WALK_M_PER_MIN = 75.0
DETOUR = 1.3
TRANSFER_SLACK = 5  # 분 (2026-12-04에 2분 → 5분)
FOOT_RADIUS = 300
INF = 10 ** 9


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def walk_min(meters: float) -> int:
    """직선거리로 걷는 분 (돌아가는 몫 1.3을 곱함)."""
    return max(1, math.ceil(meters * DETOUR / WALK_M_PER_MIN))


def walk_min_road(meters: float) -> int:
    """도로 거리로 걷는 분 (v2.2, 이미 길을 따라 잰 거리이므로 1.3을 곱하지 않음)."""
    return max(1, math.ceil(meters / WALK_M_PER_MIN))


@dataclass
class Trip:
    trip_id: str
    route_num: str
    times: list[int]
    est: list[int]
    route_ids: list[str]
    notes: str = ""


@dataclass
class Pattern:
    stops: list[str]
    trips: list[Trip] = field(default_factory=list)
    first_times: list[int] = field(default_factory=list)  # 정렬용 (첫 정류소 시각)


class Network:
    def __init__(self, stations: dict[str, dict], rows, trip_meta: dict[str, dict], foot=None):
        """rows: (trip_id, route_id, ord, station_id, minute, est) — trip_id, 구간, ord 순서로 정렬된 것.
        foot: (정류장 → [(옆 정류장, 도로 m)], 길에 붙인 정류장 집합) — 보행망의 환승 걷기 (v2.2). None이면 직선 방식."""
        self.stations = stations
        seqs: dict[str, list] = defaultdict(list)
        for trip_id, route_id, _ord, sid, minute, est in rows:
            base = trip_id.split("#")[0]
            seq = seqs[base]
            if seq and seq[-1][0] == sid:  # 구간 경계(같은 정류소) — 하나로
                continue
            seq.append((sid, minute, est, route_id))
        by_key: dict[tuple, Pattern] = {}
        for base, seq in seqs.items():
            if len(seq) < 2:
                continue
            times = [x[1] for x in seq]
            if any(b < a for a, b in zip(times, times[1:])):
                continue  # 시각이 거꾸로 가는 회차는 탐색에서 뺌 (DB 점검에서 0건이어야 함)
            key = tuple(x[0] for x in seq)
            p = by_key.setdefault(key, Pattern(stops=list(key)))
            meta = trip_meta.get(base, {})
            p.trips.append(Trip(base, meta.get("route_num", ""), times, [x[2] for x in seq],
                                list(dict.fromkeys(x[3] for x in seq)), meta.get("notes", "")))
        self.patterns = list(by_key.values())
        for p in self.patterns:
            p.trips.sort(key=lambda t: t.times[0])
            p.first_times = [t.times[0] for t in p.trips]
        self.stop_patterns: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for pi, p in enumerate(self.patterns):
            for i, s in enumerate(p.stops):
                self.stop_patterns[s].append((pi, i))
        self.foot = self._footpaths(foot)
        self.n_trips = sum(len(p.trips) for p in self.patterns)

    def _footpaths(self, road=None) -> dict[str, list[tuple[str, int, int, str]]]:
        """정류장 → [(걸어갈 정류장, 걷는 분, m, 'road' | 'straight')]."""
        cell = 0.004  # 약 400m 격자
        grid: dict[tuple, list[str]] = defaultdict(list)
        used = [s for s in self.stop_patterns if s in self.stations]
        for s in used:
            st = self.stations[s]
            grid[(int(st["lat"] / cell), int(st["lon"] / cell))].append(s)
        foot: dict[str, list[tuple[str, int, int, str]]] = defaultdict(list)
        pairs, snapped = road if road else ({}, set())
        in_use = set(used)
        for s in used:
            if s in snapped:  # 보행망: 도로 거리 400m 이하 쌍 (build_walk.py가 미리 잼)
                for s2, m in pairs.get(s, []):
                    if s2 in in_use:
                        foot[s].append((s2, walk_min_road(m), int(m), "road"))
                continue
            a = self.stations[s]
            gx, gy = int(a["lat"] / cell), int(a["lon"] / cell)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for s2 in grid.get((gx + dx, gy + dy), []):
                        if s2 == s:
                            continue
                        b = self.stations[s2]
                        d = haversine(a["lat"], a["lon"], b["lat"], b["lon"])
                        if d <= FOOT_RADIUS:
                            foot[s].append((s2, walk_min(d), round(d), "straight"))
        return foot

    @staticmethod
    def _earliest_trip(p: Pattern, i: int, t: int) -> Trip | None:
        # 패턴 안 회차는 앞지르지 않는다고 보고(첫 정류소 시각 순), i번째 정류소 시각이 t 이상인 첫 회차
        lo = max(0, bisect_left(p.first_times, t - 24 * 60) - 1)
        for trip in p.trips[lo:]:
            if trip.times[i] >= t:
                return trip
        return None

    def plan(self, access: dict[str, tuple[int, int]], egress: dict[str, tuple[int, int]], t0: int,
             max_rides: int = 3) -> list[dict]:
        """access/egress: {정류소: (걷는 분, 걷는 m)}. 돌려주는 값: 탄 횟수별 가장 이른 도착 경로(파레토)."""
        tau = [defaultdict(lambda: INF) for _ in range(max_rides + 1)]
        best = defaultdict(lambda: INF)
        parent: list[dict] = [dict() for _ in range(max_rides + 1)]
        for s, (w, m) in access.items():
            tau[0][s] = t0 + w
            best[s] = min(best[s], t0 + w)
            parent[0][s] = ("access", w, m)
        marked = set(access)
        results = []
        best_total = INF
        for k in range(1, max_rides + 1):
            queue: dict[int, int] = {}
            for s in marked:
                for pi, i in self.stop_patterns.get(s, []):
                    if i < queue.get(pi, INF):
                        queue[pi] = i
            marked = set()
            for pi, i0 in queue.items():
                p = self.patterns[pi]
                trip, board = None, -1
                for i in range(i0, len(p.stops)):
                    s = p.stops[i]
                    if trip is not None:
                        arr = trip.times[i]
                        if arr < best[s] and arr < best_total:
                            tau[k][s] = arr
                            best[s] = arr
                            parent[k][s] = ("ride", pi, trip, board, i)
                            marked.add(s)
                    prev = tau[k - 1][s]
                    if prev < INF:
                        ready = prev + (TRANSFER_SLACK if k > 1 else 0)
                        if trip is None or ready <= trip.times[i]:
                            cand = self._earliest_trip(p, i, ready)
                            if cand is not None and (trip is None or cand.times[i] < trip.times[i]):
                                trip, board = cand, i
            for s in list(marked):
                for s2, w, m, basis in self.foot.get(s, []):
                    t = tau[k][s] + w
                    if t < tau[k][s2] and t < best[s2]:
                        tau[k][s2] = t
                        best[s2] = t
                        parent[k][s2] = ("walk", s, w, m, basis)
                        marked.add(s2)
            # 이번 라운드 도착
            cand = None
            for s, (w, m) in egress.items():
                if tau[k][s] < INF and tau[k][s] + w < (cand[0] if cand else INF):
                    cand = (tau[k][s] + w, s, w, m)
            if cand and cand[0] < best_total:
                best_total = cand[0]
                results.append({"arrive": cand[0], "rides": k, "legs": self._legs(parent, k, cand[1]) +
                                [{"type": "walk_egress", "minutes": cand[2], "meters": cand[3]}]})
            if not marked:
                break
        return results

    def _legs(self, parent, k: int, s: str) -> list[dict]:
        legs = []
        while True:
            pr = parent[k].get(s)
            if pr is None:
                break
            if pr[0] == "access":
                legs.append({"type": "walk_access", "to": s, "minutes": pr[1], "meters": pr[2]})
                break
            if pr[0] == "walk":
                legs.append({"type": "walk_transfer", "from": pr[1], "to": s, "minutes": pr[2], "meters": pr[3], "basis": pr[4]})
                s = pr[1]
                continue
            _, pi, trip, b, a = pr
            p = self.patterns[pi]
            legs.append({"type": "bus", "trip": trip, "board_stop": p.stops[b], "board_time": trip.times[b],
                         "board_est": trip.est[b], "alight_stop": p.stops[a], "alight_time": trip.times[a],
                         "alight_est": trip.est[a], "n_stops": a - b, "stops_seq": p.stops[b:a + 1],
                         "next_stop": p.stops[b + 1] if b + 1 < len(p.stops) else None,
                         "last_stop": p.stops[-1]})
            s = p.stops[b]
            k -= 1
        return legs[::-1]
