"""보행망: 실제 길을 따라 걷는 거리 (tasks/prd-origin-dest-walk-v2.2.md 4-2절).

data/walk.db (scripts/build_walk.py가 OSM 제주 길 자료로 만든다, ODbL © OpenStreetMap contributors)
- nodes(id, lat, lon): 교차점과 길 끝. id는 0부터 빈틈 없이
- edges(id, a, b, meters, geom): 노드 a~b 사이 길 하나. geom = a부터 b까지 [위도, 경도, 위도, 경도, …] float64 바이트
- stop_snap(station_id, edge_id, along_m, snap_m): 정류장을 가장 가까운 길에 붙인 자리 (a에서 along_m, 길까지 snap_m)
- walk_transfers(from_sid, to_sid, meters): 도로 거리 TRANSFER_M 이하 정류장 쌍 (환승 걷기)
- meta(key, value)

거리 = 점 → 가장 가까운 길(직선, 붙이기 거리) + 길 따라 최단 거리 + 길 → 상대 점(직선).
메모리를 아끼려고 노드·간선·모양은 array 배열로 두고, 이웃은 CSR(노드별 시작 위치 + 간선 번호)로 둔다.
walk.db가 없으면 load() = None → 부르는 쪽(busdb)이 예전 방식(직선 × 1.3)으로 계산한다.
"""

from __future__ import annotations

import heapq
import math
import sqlite3
from array import array
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
WALK_DB = ROOT / "data" / "walk.db"

SNAP_MAX = 300.0      # 길에서 이보다 멀면 보행망을 쓰지 않음 (직선 대체)
TRANSFER_M = 400      # 환승 걷기 (예전 직선 300m × 1.3 ≈ 390m)
CELL = 0.002          # 붙이기 격자 (도). 위도 약 221m, 경도 약 186m
KY = 110_540.0        # 위도 1도 m
KX = 111_320.0 * math.cos(math.radians(33.4))  # 제주 경도 1도 m
MAX_PATH_POINTS = 400


class Snap(NamedTuple):
    edge: int       # 붙은 간선
    along: float    # 간선 시작(a)에서 붙은 자리까지 길이 (m, 간선 길이 기준)
    snap_m: float   # 점 → 붙은 자리 직선 거리
    lat: float      # 붙은 자리
    lon: float
    plat: float     # 원래 점
    plon: float


class Tree(NamedTuple):
    origin: Snap
    dist: dict      # 노드 → 거리 (출발 점의 붙이기 거리 포함)
    pred: dict      # 노드 → (앞 노드, 간선). 앞 노드 -1 = 출발 점에서 그 간선으로 바로
    max_m: float


def _meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lon2 - lon1) * KX, (lat2 - lat1) * KY)


class WalkNet:
    def __init__(self, nlat: array, nlon: array, ea: array, eb: array, elen: array, goff: array, gpts: array,
                 stop_snap: dict | None = None, transfers: dict | None = None, meta: dict | None = None):
        self.nlat, self.nlon, self.ea, self.eb, self.elen, self.goff, self.gpts = nlat, nlon, ea, eb, elen, goff, gpts
        self.meta = meta or {}
        n, m = len(nlat), len(ea)
        deg = array("i", bytes(4 * (n + 1)))
        for e in range(m):
            deg[ea[e] + 1] += 1
            deg[eb[e] + 1] += 1
        for i in range(n):
            deg[i + 1] += deg[i]
        self.adj_start = deg
        fill = array("i", deg[:-1])
        self.adj = array("i", bytes(4 * (2 * m)))
        for e in range(m):
            for v in (ea[e], eb[e]):
                self.adj[fill[v]] = e
                fill[v] += 1
        # 붙이기 격자: 간선 모양의 선분마다 지나는 칸에 간선 번호를 넣는다
        grid: dict[tuple[int, int], list[int]] = {}
        for e in range(m):
            cells = set()
            pts = self.geom(e)
            for (y1, x1), (y2, x2) in zip(pts, pts[1:]):
                for cy in range(int(min(y1, y2) // CELL), int(max(y1, y2) // CELL) + 1):
                    for cx in range(int(min(x1, x2) // CELL), int(max(x1, x2) // CELL) + 1):
                        cells.add((cy, cx))
            for c in cells:
                grid.setdefault(c, []).append(e)
        self.grid = {c: array("i", v) for c, v in grid.items()}
        self.stop_snap: dict[str, Snap] = stop_snap or {}
        self.transfers: dict[str, list[tuple[str, int]]] = transfers or {}

    # ---------- 읽기 ----------
    @classmethod
    def load(cls, path: Path = WALK_DB) -> "WalkNet | None":
        if not Path(path).exists():
            return None
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            meta = dict(con.execute("SELECT key, value FROM meta"))
            nlat, nlon = array("d"), array("d")
            for lat, lon in con.execute("SELECT lat, lon FROM nodes ORDER BY id"):
                nlat.append(lat)
                nlon.append(lon)
            ea, eb, elen, goff, gpts = array("i"), array("i"), array("d"), array("i", [0]), array("d")
            for a, b, m, g in con.execute("SELECT a, b, meters, geom FROM edges ORDER BY id"):
                ea.append(a)
                eb.append(b)
                elen.append(m)
                gpts.frombytes(g)
                goff.append(len(gpts))
            net = cls(nlat, nlon, ea, eb, elen, goff, gpts, meta=meta)
            for sid, e, along, sm in con.execute("SELECT station_id, edge_id, along_m, snap_m FROM stop_snap"):
                lat, lon = net.point_at(e, along)
                net.stop_snap[sid] = Snap(e, along, sm, lat, lon, lat, lon)  # 정류장 원래 좌표는 쓰는 쪽이 안다
            tr: dict[str, list[tuple[str, int]]] = {}
            for a, b, m in con.execute("SELECT from_sid, to_sid, meters FROM walk_transfers"):
                tr.setdefault(a, []).append((b, m))
            net.transfers = tr
        finally:
            con.close()
        return net

    def available(self) -> bool:
        return len(self.ea) > 0

    # ---------- 모양 ----------
    def geom(self, e: int) -> list[tuple[float, float]]:
        g = self.gpts[self.goff[e]:self.goff[e + 1]]
        return [(g[i], g[i + 1]) for i in range(0, len(g), 2)]

    def _cum(self, pts: list[tuple[float, float]], e: int) -> list[float]:
        """모양 점마다 a에서의 길이 (간선 길이에 맞춰 늘이거나 줄임)."""
        c = [0.0]
        for (y1, x1), (y2, x2) in zip(pts, pts[1:]):
            c.append(c[-1] + _meters(y1, x1, y2, x2))
        k = self.elen[e] / c[-1] if c[-1] > 0 else 0.0
        return [v * k for v in c]

    def point_at(self, e: int, along: float) -> tuple[float, float]:
        pts = self.geom(e)
        c = self._cum(pts, e)
        for i in range(1, len(pts)):
            if along <= c[i] or i == len(pts) - 1:
                seg = c[i] - c[i - 1]
                f = 0.0 if seg <= 0 else max(0.0, min(1.0, (along - c[i - 1]) / seg))
                return (pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * f, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * f)
        return pts[0]

    def part(self, e: int, frm: float, to: float) -> list[tuple[float, float]]:
        """간선 e 위 frm m → to m 사이 모양 (방향 그대로, 양 끝 점 포함)."""
        pts = self.geom(e)
        c = self._cum(pts, e)
        lo, hi = min(frm, to), max(frm, to)
        out = [self.point_at(e, lo)] + [p for p, v in zip(pts, c) if lo < v < hi] + [self.point_at(e, hi)]
        return out if frm <= to else out[::-1]

    # ---------- 붙이기 ----------
    def snap(self, lat: float, lon: float, max_m: float = SNAP_MAX) -> Snap | None:
        cy, cx = int(lat // CELL), int(lon // CELL)
        best = None  # (거리, 간선, 선분 번호, 선분 안 비율)
        for ring in range(0, 3):
            for dy in range(-ring, ring + 1):
                for dx in range(-ring, ring + 1):
                    if max(abs(dy), abs(dx)) != ring:
                        continue
                    for e in self.grid.get((cy + dy, cx + dx), ()):
                        pts = self.geom(e)
                        for i in range(len(pts) - 1):
                            (y1, x1), (y2, x2) = pts[i], pts[i + 1]
                            ax, ay = (x1 - lon) * KX, (y1 - lat) * KY
                            bx, by = (x2 - lon) * KX, (y2 - lat) * KY
                            vx, vy = bx - ax, by - ay
                            L = vx * vx + vy * vy
                            f = 0.0 if L == 0 else max(0.0, min(1.0, -(ax * vx + ay * vy) / L))
                            d = math.hypot(ax + vx * f, ay + vy * f)
                            if best is None or d < best[0]:
                                best = (d, e, i, f)
            # 이 고리까지 본 범위(가운데 칸 가장자리에서 ring칸)보다 가까우면 더 볼 필요 없음
            if best is not None and best[0] <= ring * CELL * min(KX, KY):
                break
        if best is None or best[0] > max_m:
            return None
        d, e, i, f = best
        pts = self.geom(e)
        c = self._cum(pts, e)
        along = c[i] + (c[i + 1] - c[i]) * f
        y = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * f
        x = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * f
        return Snap(e, along, d, y, x, lat, lon)

    # ---------- 최단 거리 ----------
    def search(self, s: Snap, max_m: float) -> Tree:
        """s에서 길 따라 max_m까지 다익스트라. dist에는 s의 붙이기 거리가 들어 있다."""
        e = s.edge
        dist: dict[int, float] = {}
        pred: dict[int, tuple[int, int]] = {}
        heap = [(s.snap_m + s.along, self.ea[e], -1, e), (s.snap_m + self.elen[e] - s.along, self.eb[e], -1, e)]
        heapq.heapify(heap)
        ea, eb, elen, start, adj = self.ea, self.eb, self.elen, self.adj_start, self.adj
        while heap:
            d, v, p, pe = heapq.heappop(heap)
            if v in dist:
                continue
            if d > max_m:
                break
            dist[v] = d
            pred[v] = (p, pe)
            for k in range(start[v], start[v + 1]):
                ee = adj[k]
                w = eb[ee] if ea[ee] == v else ea[ee]
                if w not in dist:
                    nd = d + elen[ee]
                    if nd <= max_m:
                        heapq.heappush(heap, (nd, w, v, ee))
        return Tree(s, dist, pred, max_m)

    def dist_to(self, t: Tree, s2: Snap) -> tuple[float, str] | None:
        """t의 출발 점 → s2(붙인 자리에서 원래 점까지 포함). (거리, 'a' | 'b' | 'same'), 닿지 않으면 None."""
        e = s2.edge
        cands = []
        a, b = self.ea[e], self.eb[e]
        if a in t.dist:
            cands.append((t.dist[a] + s2.along + s2.snap_m, "a"))
        if b in t.dist:
            cands.append((t.dist[b] + self.elen[e] - s2.along + s2.snap_m, "b"))
        if e == t.origin.edge:
            cands.append((t.origin.snap_m + abs(t.origin.along - s2.along) + s2.snap_m, "same"))
        return min(cands) if cands else None

    def stops_within(self, t: Tree, max_m: float | None = None) -> dict[str, float]:
        """붙여 둔 정류장 중 t에서 max_m 안인 것 → 도로 거리 (정류장 붙이기 거리 포함)."""
        lim = t.max_m if max_m is None else max_m
        out = {}
        for sid, s2 in self.stop_snap.items():
            r = self.dist_to(t, s2)
            if r is not None and r[0] <= lim:
                out[sid] = r[0]
        return out

    def path(self, t: Tree, s2: Snap) -> list[list[float]]:
        """t의 출발 점 → s2 원래 점까지 길 따라 좌표 줄 [[위도, 경도], …]. 닿지 않으면 []."""
        r = self.dist_to(t, s2)
        if r is None:
            return []
        o = t.origin
        pts: list[tuple[float, float]] = [(o.plat, o.plon)]
        if r[1] == "same":
            pts += self.part(o.edge, o.along, s2.along)
        else:
            end = self.ea[s2.edge] if r[1] == "a" else self.eb[s2.edge]
            chain = []
            v = end
            while True:
                p, pe = t.pred[v]
                chain.append((p, v, pe))
                if p == -1:
                    break
                v = p
            chain.reverse()
            first = chain[0]  # (-1, 출발 쪽 노드, 출발 간선)
            pts += self.part(o.edge, o.along, 0.0 if first[1] == self.ea[o.edge] else self.elen[o.edge])
            for p, v, pe in chain[1:]:
                pts += self.part(pe, 0.0, self.elen[pe]) if self.ea[pe] == p else self.part(pe, self.elen[pe], 0.0)
            pts += self.part(s2.edge, 0.0 if r[1] == "a" else self.elen[s2.edge], s2.along)
        pts.append((s2.plat, s2.plon))
        out: list[list[float]] = []
        for y, x in pts:
            q = [round(y, 6), round(x, 6)]
            if not out or out[-1] != q:
                out.append(q)
        if len(out) > MAX_PATH_POINTS:  # 고르게 솎되 양 끝은 남긴다
            step = (len(out) - 1) / (MAX_PATH_POINTS - 1)
            out = [out[round(i * step)] for i in range(MAX_PATH_POINTS)]
        return out

    def stop_point(self, sid: str, lat: float, lon: float) -> Snap | None:
        """정류장 붙인 자리 + 정류장 원래 좌표 (경로 그리기·거리용)."""
        s = self.stop_snap.get(sid)
        return s._replace(plat=lat, plon=lon) if s else None


def walk_minutes(meters: float) -> int:
    """도로 거리로 걷는 분 (분당 75m, planner.WALK_M_PER_MIN과 같음). 도로 거리에는 1.3을 곱하지 않는다."""
    return max(1, math.ceil(meters / 75.0))
