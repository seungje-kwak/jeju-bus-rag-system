"""OSM 제주 길 자료 → 보행망 data/walk.db (tasks/prd-origin-dest-walk-v2.2.md 4-1절, US-001).

원본: data/osm/jeju_highways.json — Overpass API로 받은 제주 본섬 범위 길(way["highway"])과 그 점
  [out:json][timeout:240];way["highway"](33.10,126.08,33.58,126.98);out body;>;out skel qt;
  (원본은 git에 넣지 않는다. 다시 받을 때는 사용자 허락을 받는다)

만드는 것 (walknet.py 머리말의 표):
- 걷기 가능한 길만 (INCLUDE, 빼는 조건 excluded())
- 교차점·길 끝만 노드로, 그 사이 점들은 간선 하나의 모양(3m 기준 단순화)과 길이(하버사인 합)로
- 노드 MIN_COMPONENT개 미만 떨어진 조각은 뺀다
- 사용 중 정류장(bus.db stations.use_yn='Y')을 가장 가까운 간선에 붙이고, 도로 거리 400m 이하 정류장 쌍(환승 걷기)
- 라이선스: ODbL 1.0, © OpenStreetMap contributors (bus.db와 따로 둔다)

실행:  python -I -X utf8 scripts/build_walk.py            (보고서를 찍고 data/walk.db를 새로 쓴다)
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
import time
from array import array
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import walknet as W  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "osm" / "jeju_highways.json"
BUS_DB = ROOT / "data" / "bus.db"
OUT = ROOT / "data" / "walk.db"
QUERY = '[out:json][timeout:240];way["highway"](33.10,126.08,33.58,126.98);out body;>;out skel qt;'

INCLUDE = {"footway", "pedestrian", "path", "steps", "living_street", "residential", "service", "unclassified", "track",
           "cycleway", "bridleway", "road", "tertiary", "tertiary_link", "secondary", "secondary_link", "primary",
           "primary_link", "trunk", "trunk_link"}
FOOT_OK = {"yes", "designated", "permissive"}
MIN_COMPONENT = 100
SIMPLIFY_M = 3.0


def excluded(tags: dict) -> bool:
    if tags.get("highway") not in INCLUDE:
        return True
    if tags.get("area") == "yes":
        return True
    foot = tags.get("foot", "")
    if foot == "no":
        return True
    if tags.get("access") in ("no", "private") and foot not in FOOT_OK:
        return True
    return False


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def simplify(pts: list[tuple[float, float]], tol: float = SIMPLIFY_M) -> list[tuple[float, float]]:
    """더글러스-포이커 (양 끝은 남김). 거리는 제주 기준 평면 m."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        (y1, x1), (y2, x2) = pts[i], pts[j]
        ax, ay, bx, by = x1 * W.KX, y1 * W.KY, x2 * W.KX, y2 * W.KY
        vx, vy = bx - ax, by - ay
        L = math.hypot(vx, vy)
        far, k = -1.0, -1
        for m in range(i + 1, j):
            px, py = pts[m][1] * W.KX, pts[m][0] * W.KY
            d = math.hypot(px - ax, py - ay) if L == 0 else abs(vx * (ay - py) - vy * (ax - px)) / L
            if d > far:
                far, k = d, m
        if far > tol:
            keep[k] = True
            stack += [(i, k), (k, j)]
    return [p for p, f in zip(pts, keep) if f]


def main() -> int:
    if not SRC.exists():
        print(f"원본이 없습니다: {SRC}")
        return 1
    t0 = time.perf_counter()
    raw = SRC.read_bytes()
    data = json.loads(raw)
    sha = hashlib.sha256(raw).hexdigest()
    base = data.get("osm3s", {}).get("timestamp_osm_base", "")
    nodes = {e["id"]: (e["lat"], e["lon"]) for e in data["elements"] if e["type"] == "node"}
    ways = [e for e in data["elements"] if e["type"] == "way"]
    hw = Counter(w.get("tags", {}).get("highway", "") for w in ways)
    kept = [w for w in ways if not excluded(w.get("tags", {}))]
    print(f"원본 {len(raw) / 1e6:.1f}MB · 길 {len(ways):,}개 · 점 {len(nodes):,}개 · 걷기 가능 {len(kept):,}개 ({time.perf_counter() - t0:.1f}초)")
    print("  뺀 길 종류:", dict(Counter(w.get("tags", {}).get("highway", "") for w in ways if excluded(w.get("tags", {}))).most_common(12)))

    # 교차점: 여러 길에 나오거나 한 길에 두 번 나오는 점, 그리고 길의 끝
    use = Counter(n for w in kept for n in w["nodes"])
    junction = {n for n, c in use.items() if c >= 2}
    for w in kept:
        junction.add(w["nodes"][0])
        junction.add(w["nodes"][-1])
    raw_edges = []  # (OSM a, OSM b, [OSM 점들])
    for w in kept:
        ns = [n for n in w["nodes"] if n in nodes]
        if len(ns) < 2:
            continue
        cur = [ns[0]]
        for n in ns[1:]:
            cur.append(n)
            if n in junction:
                if cur[0] != cur[-1] and len(cur) >= 2:
                    raw_edges.append((cur[0], cur[-1], cur))
                cur = [n]
    # 떨어진 조각 (union-find)
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b, _ in raw_edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    comp = Counter(find(n) for e in raw_edges for n in (e[0], e[1]))
    comp_nodes = Counter()
    seen = set()
    for a, b, _ in raw_edges:
        for n in (a, b):
            if n not in seen:
                seen.add(n)
                comp_nodes[find(n)] += 1
    big = {r for r, c in comp_nodes.items() if c >= MIN_COMPONENT}
    total_nodes = sum(comp_nodes.values())
    largest = max(comp_nodes.values())
    raw_edges = [e for e in raw_edges if find(e[0]) in big]
    print(f"조각 {len(comp_nodes):,}개 중 노드 {MIN_COMPONENT}개 이상 {len(big)}개 남김 · 가장 큰 조각 노드 {largest:,}/{total_nodes:,}"
          f" ({largest / total_nodes:.1%})")
    del comp

    # 번호 매기기, 모양 단순화, 길이
    nid: dict[int, int] = {}
    nlat, nlon = array("d"), array("d")
    ea, eb, elen, goff, gpts = array("i"), array("i"), array("d"), array("i", [0]), array("d")
    for a, b, ns in raw_edges:
        for n in (a, b):
            if n not in nid:
                nid[n] = len(nlat)
                nlat.append(nodes[n][0])
                nlon.append(nodes[n][1])
        pts = [nodes[n] for n in ns]
        m = sum(haversine(*p, *q) for p, q in zip(pts, pts[1:]))
        if m <= 0:
            continue
        sp = simplify(pts)
        ea.append(nid[a])
        eb.append(nid[b])
        elen.append(round(m, 2))
        for y, x in sp:
            gpts.append(round(y, 7))
            gpts.append(round(x, 7))
        goff.append(len(gpts))
    print(f"노드 {len(nlat):,}개 · 간선 {len(ea):,}개 · 모양 점 {len(gpts) // 2:,}개 · 길이 합 {sum(elen) / 1000:,.0f}km"
          f" ({time.perf_counter() - t0:.1f}초)")
    del data, ways, kept, nodes, raw_edges

    t1 = time.perf_counter()
    net = W.WalkNet(nlat, nlon, ea, eb, elen, goff, gpts)
    print(f"격자 만들기 {time.perf_counter() - t1:.1f}초")

    # 정류장 붙이기
    con = sqlite3.connect(BUS_DB)
    stations = {sid: (lat, lon) for sid, lat, lon in con.execute("SELECT station_id, lat, lon FROM stations WHERE use_yn='Y'")}
    bus_built = dict(con.execute("SELECT key, value FROM meta")).get("built_at", "")
    con.close()
    t1 = time.perf_counter()
    snaps: dict[str, W.Snap] = {}
    far = []
    for sid, (lat, lon) in stations.items():
        s = net.snap(lat, lon)
        if s is None:
            far.append(sid)
        else:
            snaps[sid] = s
    net.stop_snap = snaps
    d = sorted(s.snap_m for s in snaps.values())
    within50 = sum(1 for x in d if x <= 50)
    over100 = sorted(((round(s.snap_m), sid) for sid, s in snaps.items() if s.snap_m > 100), reverse=True)
    print(f"정류장 {len(stations):,}곳 중 붙임 {len(snaps):,} · 50m 안 {within50 / len(stations):.1%} · "
          f"중앙값 {d[len(d) // 2]:.1f}m · 100m 넘음 {len(over100)}곳 · 300m 넘어 못 붙임 {len(far)}곳 ({time.perf_counter() - t1:.1f}초)")
    if over100:
        print("  100m 넘는 곳(거리m, 번호):", over100[:15])
    if far:
        print("  못 붙인 곳:", far[:15])

    # 환승 걷기: 직선 TRANSFER_M 안 정류장 쌍만 도로 거리를 잰다
    t1 = time.perf_counter()
    cell = 0.004
    grid: dict[tuple[int, int], list[str]] = {}
    for sid in snaps:
        lat, lon = stations[sid]
        grid.setdefault((int(lat / cell), int(lon / cell)), []).append(sid)
    pairs = []
    for sid, s in snaps.items():
        lat, lon = stations[sid]
        near = [x for dy in (-1, 0, 1) for dx in (-1, 0, 1) for x in grid.get((int(lat / cell) + dy, int(lon / cell) + dx), [])
                if x != sid and W._meters(lat, lon, *stations[x]) <= W.TRANSFER_M]
        if not near:
            continue
        tree = net.search(s, W.TRANSFER_M)
        for x in near:
            r = net.dist_to(tree, snaps[x])
            if r is not None and r[0] <= W.TRANSFER_M:
                pairs.append((sid, x, round(r[0])))
    print(f"환승 걷기 쌍 {len(pairs):,}개 ({time.perf_counter() - t1:.1f}초)")

    # 쓰기
    tmp = OUT.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    out = sqlite3.connect(tmp)
    out.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE nodes (id INTEGER PRIMARY KEY, lat REAL, lon REAL);
        CREATE TABLE edges (id INTEGER PRIMARY KEY, a INTEGER, b INTEGER, meters REAL, geom BLOB);
        CREATE TABLE stop_snap (station_id TEXT PRIMARY KEY, edge_id INTEGER, along_m REAL, snap_m REAL);
        CREATE TABLE walk_transfers (from_sid TEXT, to_sid TEXT, meters INTEGER);
    """)
    out.executemany("INSERT INTO nodes VALUES (?,?,?)", ((i, nlat[i], nlon[i]) for i in range(len(nlat))))
    out.executemany("INSERT INTO edges VALUES (?,?,?,?,?)",
                    ((e, ea[e], eb[e], elen[e], gpts[goff[e]:goff[e + 1]].tobytes()) for e in range(len(ea))))
    out.executemany("INSERT INTO stop_snap VALUES (?,?,?,?)",
                    ((sid, s.edge, round(s.along, 2), round(s.snap_m, 2)) for sid, s in snaps.items()))
    out.executemany("INSERT INTO walk_transfers VALUES (?,?,?)", pairs)
    out.execute("CREATE INDEX wt_from ON walk_transfers(from_sid)")
    meta = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "license": "ODbL 1.0, © OpenStreetMap contributors (https://www.openstreetmap.org/copyright)",
        "source": "Overpass API (overpass-api.de)", "query": QUERY, "osm_base": base,
        "source_file": SRC.name, "source_sha256": sha, "source_bytes": str(len(raw)),
        "bus_db_built_at": bus_built, "nodes": str(len(nlat)), "edges": str(len(ea)),
        "components": str(len(big)), "largest_share": f"{largest / total_nodes:.4f}",
        "stops_snapped": str(len(snaps)), "stops_far": json.dumps(far), "stops_within_50m": f"{within50 / len(stations):.4f}",
        "transfer_pairs": str(len(pairs)), "include": json.dumps(sorted(INCLUDE)), "simplify_m": str(SIMPLIFY_M),
        "min_component": str(MIN_COMPONENT),
    }
    out.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    out.commit()
    out.execute("VACUUM")
    out.close()
    OUT.unlink(missing_ok=True)
    tmp.rename(OUT)
    print(f"→ {OUT} {OUT.stat().st_size / 1e6:.1f}MB · 모두 {time.perf_counter() - t0:.1f}초")
    return 0


if __name__ == "__main__":
    sys.exit(main())
