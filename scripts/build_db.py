"""공공 API 정류소·노선 + 시간표 엑셀 → SQLite(data/bus.db). DESIGN_v2.md 4장.

1. stations / routes / route_stops : data/bis/*.csv (운행 중인 노선(useYn Y·A)의 사용 중인 경유 정류소만)
2. tt_tables / tt_trips            : data/timetables/raw/*.xlsx (ttparse.read_sheet, 같은 표(table_hash)는 하나만)
3. 회차 ↔ 노선 경로 맞추기          : 회차의 노선 번호와 같은 BIS 노선 변형들 중에서, 시각이 있는 표 머리글 정류장들이
                                     경로 순서대로 가장 잘 맞는 변형을 고른다 (이름 유사도 + 순서를 지키는 정렬(DP)).
4. stop_times                       : 고른 경로의 모든 정류장 시각. 표에 있는 정류장은 원래 시각(est=0),
                                     사이 정류장은 기점부터 거리(routeDist)로 선형 보간(est=1).
출력: data/bus.db, data/db_report.csv (표마다 맞춘 경로·비율)

실행:  python -I -X utf8 scripts/build_db.py
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ttparse as T  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BIS = ROOT / "data" / "bis"
TT = ROOT / "data" / "timetables"
DB = ROOT / "data" / "bus.db"
REPORT = ROOT / "data" / "db_report.csv"

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE stations(station_id TEXT PRIMARY KEY, name TEXT, lon REAL, lat REAL, dir_tp TEXT, use_yn TEXT, upd TEXT);
CREATE TABLE routes(route_id TEXT PRIMARY KEY, route_num TEXT, route_nm TEXT, sub_nm TEXT, route_tp TEXT,
                    orgt_station_id TEXT, dst_station_id TEXT, station_cnt INT, route_len INT, use_yn TEXT, upd TEXT);
CREATE TABLE route_stops(route_id TEXT, ord INT, station_id TEXT, dist INT, PRIMARY KEY(route_id, ord));
CREATE TABLE tt_tables(table_id TEXT PRIMARY KEY, group_id TEXT, group_name TEXT, groute_type INT, file TEXT,
                       sheets TEXT, route_label TEXT, route_nums TEXT, day_type TEXT, service_type TEXT,
                       service_note TEXT, effective_date TEXT, direction_title TEXT, path TEXT, service_info TEXT,
                       stops TEXT, n_trips INT, n_matched INT);
CREATE TABLE tt_trips(trip_id TEXT PRIMARY KEY, table_id TEXT, label TEXT, route_num TEXT, winter INT,
                      replaces TEXT, note TEXT, cells TEXT, times TEXT, route_id TEXT, match_ratio REAL,
                      first_min INT, last_min INT,
                      season_on TEXT, season_off TEXT);  -- 'MM-DD~MM-DD': 이 기간에만 운행 / 이 기간에는 운행 안 함
CREATE TABLE stop_times(trip_id TEXT, route_id TEXT, ord INT, station_id TEXT, minute INT, est INT);
"""
INDEXES = """
CREATE INDEX rs_station ON route_stops(station_id);
CREATE INDEX rt_num ON routes(route_num);
CREATE INDEX st_station ON stop_times(station_id, minute);
CREATE INDEX st_trip ON stop_times(trip_id, ord);
CREATE INDEX tr_table ON tt_trips(table_id);
CREATE INDEX tr_route ON tt_trips(route_num);
"""

# 시간표 머리글에 흔한 줄임말 → 정류소 이름에 들어 있는 말
ALIASES = {
    "제주공항": "제주국제공항", "공항": "제주국제공항", "제주대": "제주대학교", "제대": "제주대학교",
    "시청": "제주시청", "터미널": "제주버스터미널", "버스터미널": "제주버스터미널", "제주터미널": "제주버스터미널",
    "서귀포터미널": "서귀포버스터미널", "중앙R": "중앙로터리", "중앙로타리": "중앙로터리", "제대병원": "제주대학교병원",
    "한라대": "제주한라대학교", "국제대": "제주국제대학교", "관광대": "제주관광대학교", "도청": "제주도청",
    "제주대병원": "제주대학교병원", "한라병원": "한라병원", "서귀포버스터미널": "서귀포버스터미널",
}
MIN_SIM = 0.6
# 동절기 기간: '동절기(11월1일~2월28일까지)', '동절기(11월1일~3월31일)'
SEASON_RE = re.compile(r"동절기\s*\(\s*(\d{1,2})월\s*(\d{1,2})일\s*~\s*(\d{1,2})월\s*(\d{1,2})일")
# 240번: '동절기(11월1일~3월31일) 미운행 : 컨벤션센터 출발 8:10, 17:50, 18:50'
CANCEL_RE = re.compile(r"미운행\s*:\s*(\S+?)\s*출발\s*((?:\d{1,2}:\d{2}[\s,]*)+)")


def season_range(text: str, default: str = "11-01~02-28") -> str:
    m = SEASON_RE.search(text or "")
    if not m:
        return default
    a, b, c, d = (int(x) for x in m.groups())
    return f"{a:02d}-{b:02d}~{c:02d}-{d:02d}"


def apply_season_rules(trip_rows: list[list], header: list[str], notes: str) -> int:
    """동절기 변경 행(43번)과 동절기 미운행 회차(240번)에 운행·미운행 기간을 단다. 바꾼 회차 수를 돌려준다.
    trip_rows 열: 0 trip_id, 4 winter, 5 replaces, 8 times(json), 13 season_on, 14 season_off"""
    rng = season_range(notes)
    by_id = {r[0]: r for r in trip_rows}
    n = 0
    for r in trip_rows:
        if r[4]:  # 동절기 변경 행 → 동절기에만 운행, 원래 회차는 동절기에 운행 안 함
            r[13] = rng
            if r[5] in by_id:
                by_id[r[5]][14] = rng
            n += 1
    m = CANCEL_RE.search(notes or "")
    if m:
        stop, times = m.group(1), {T.to_min(x) for x in re.findall(r"\d{1,2}:\d{2}", m.group(2))}
        col = max(range(len(header)), key=lambda i: sim(stop, header[i])) if header else None
        if col is not None and sim(stop, header[col]) >= MIN_SIM:
            for r in trip_rows:
                ts = json.loads(r[8])
                if col < len(ts) and ts[col] in times:
                    r[14] = rng
                    n += 1
    return n


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


@lru_cache(maxsize=None)
def name_variants_split(name: str) -> tuple[frozenset[str], frozenset[str]]:
    """(주 이름들, 보조 이름들). '제주국제공항3(용담,시청)' → 주: 제주국제공항3, 제주국제공항, 용담, 시청 …
    보조 = '입구·방면·정류장' 같은 꼬리말을 뗀 이름 ('제주국제공항입구' → 제주국제공항). 보조끼리 같으면 0.93."""
    n = norm(name)
    core = re.sub(r"\(.*?\)|\[.*?\]", "", n)
    out = {n, core}
    out.update(re.findall(r"\(([^()]*)\)", n))
    for part in re.split(r"[/,·]", core):
        out.add(part)
    out |= {re.sub(r"\d+$", "", x) for x in out}
    out |= {ALIASES[x] for x in out if x in ALIASES}
    sub = {re.sub(r"(방면|방향|종점|입구|정류장|정류소)$", "", x) for x in out}
    sub |= {ALIASES[x] for x in sub if x in ALIASES}
    keep = lambda s: frozenset(x for x in s if len(x) >= 2)  # noqa: E731
    return keep(out), keep(sub - out)


@lru_cache(maxsize=None)
def name_variants(name: str) -> tuple[str, ...]:
    p, s = name_variants_split(name)
    return tuple(sorted(p | s, key=len, reverse=True))


def _is_subseq(short: str, long_: str) -> bool:
    it = iter(long_)
    return all(ch in it for ch in short)


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)}


@lru_cache(maxsize=None)
def sim(a: str, b: str) -> float:
    """머리글 이름 a와 정류소 이름 b의 유사도 0~1."""
    (pa, sa), (pb, sb) = name_variants_split(a), name_variants_split(b)
    if pa & pb:
        return 1.0
    best = 0.93 if (pa | sa) & (pb | sb) else 0.0
    for x in name_variants(a):
        for y in name_variants(b):
            if x == y:
                continue
            short, long_ = (x, y) if len(x) <= len(y) else (y, x)
            if short in long_ and (len(short) >= 3 or long_.startswith(short)):
                best = max(best, 0.6 + 0.35 * len(short) / len(long_))
                continue
            if len(short) >= 4 and short[0] == long_[0] and _is_subseq(short, long_):  # '남원체육관' ~ '남원생활체육관'
                best = max(best, 0.6 + 0.3 * len(short) / len(long_))
            pre = next((k for k in range(min(len(x), len(y)), 0, -1) if x[:k] == y[:k]), 0)
            if pre >= 3 and pre >= len(short) / 2:  # '중앙로사거리' ~ '중앙로 제민신협본점'
                best = max(best, 0.6 + 0.3 * pre / len(long_))
            bx, by = _bigrams(x), _bigrams(y)
            if bx and by:
                d = 2 * len(bx & by) / (len(bx) + len(by))
                if d >= 0.6:
                    best = max(best, 0.8 * d)
    if 0 < best < 1 and "환승정류장" in b:  # 시간표 머리글은 대개 환승정류장 같은 큰 정류장 ('함덕' → 함덕환승정류장)
        best = min(best + 0.08, 0.99)
    return best


def align(cols: list[str], stops: list[dict]) -> dict[int, tuple[int, float]]:
    """순서를 지키는 정렬(DP): 머리글 열 i → 경로 정류장 위치 j. 유사도 합이 가장 큰 짝짓기."""
    n, m = len(cols), len(stops)
    S = [[sim(cols[i], stops[j]["name"]) for j in range(m)] for i in range(n)]
    # 경로에 더 잘 맞는 정류소가 있으면 덜 맞는 후보는 버린다
    # (왕복 표의 두 번째 '제주대'가 경로 끝 제주대학교에 붙도록, 첫 번째 '제주대'가 제주대학교병원에 붙지 않게)
    for i in range(n):
        top = max(S[i], default=0)
        S[i] = [s if s >= top - 0.1 else 0.0 for s in S[i]]
    F = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            s = S[i - 1][j - 1]
            F[i][j] = max(F[i - 1][j], F[i][j - 1], F[i - 1][j - 1] + s if s >= MIN_SIM else -1)
    out, i, j = {}, n, m
    while i > 0 and j > 0:
        s = S[i - 1][j - 1]
        if s >= MIN_SIM and abs(F[i][j] - (F[i - 1][j - 1] + s)) < 1e-9:
            out[i - 1] = (j - 1, s)
            i, j = i - 1, j - 1
        elif F[i][j] == F[i - 1][j]:
            i -= 1
        else:
            j -= 1
    return out


MAX_KMH = 80


def best_chain(pts: list[tuple[int, int, int]], dist: list[int]) -> list[tuple[int, int, int]]:
    """(경로 위치, 분, 열) 점들 중 경로 순서·시각 순서·속도(80km/h 이하)를 모두 지키는 가장 긴 부분열.
    잘못 연결된 머리글 하나(예: 다른 시의 '시청')가 회차 전체를 망치지 않게 한다."""
    def ok(a, b):
        dd, dt = dist[b[0]] - dist[a[0]], b[1] - a[1]
        if b[0] <= a[0] or dt < 0:
            return False
        return dd <= 800 if dt == 0 else dd / 1000 / (dt / 60) <= MAX_KMH
    n = len(pts)
    L, prev = [1] * n, [-1] * n
    for j in range(n):
        for i in range(j):
            if L[i] + 1 > L[j] and ok(pts[i], pts[j]):
                L[j], prev[j] = L[i] + 1, i
    if not n:
        return []
    j = max(range(n), key=lambda k: L[k])
    out = []
    while j >= 0:
        out.append(pts[j])
        j = prev[j]
    return out[::-1]


def unwrap(times: list[int | None]) -> list[int | None]:
    """자정을 넘는 시각(23:50 → 00:10)을 24시 이후 분으로."""
    out, prev, add = [], None, 0
    for t in times:
        if t is None:
            out.append(None)
            continue
        if prev is not None and t + add < prev - 600:
            add += 1440
        out.append(t + add)
        prev = t + add
    return out


def load_bis(con: sqlite3.Connection) -> dict[str, list[dict]]:
    st = list(csv.DictReader((BIS / "stations.csv").open(encoding="utf-8-sig")))
    con.executemany("INSERT INTO stations VALUES (?,?,?,?,?,?,?)",
                    [(r["stationId"], r["stationNm"], float(r["localX"] or 0), float(r["localY"] or 0),
                      r["dirTp"], r["useYn"], r["upd"]) for r in st])
    names = {r["stationId"]: r["stationNm"] for r in st}
    rt = [r for r in csv.DictReader((BIS / "routes.csv").open(encoding="utf-8-sig")) if r["useYn"] in ("Y", "A")]
    con.executemany("INSERT INTO routes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [(r["routeId"], r["routeNum"], r["routeNm"], r["routeSubNm"], r["routeTp"], r["orgtStationId"],
                      r["dstStationId"], int(r["stationCnt"] or 0), int(r["routeLen"] or 0), r["useYn"], r["upd"])
                     for r in rt])
    ids = {r["routeId"] for r in rt}
    paths: dict[str, list[dict]] = defaultdict(list)
    for r in csv.DictReader((BIS / "route_stops.csv").open(encoding="utf-8-sig")):
        if r["routeId"] in ids and r["useYn"] == "Y":
            paths[r["routeId"]].append({"ord": int(r["stationOrd"]), "station_id": r["stationId"],
                                        "dist": int(r["routeDist"] or 0), "name": names.get(r["stationId"], "")})
    rows = []
    for rid, xs in paths.items():
        xs.sort(key=lambda x: x["ord"])
        rows += [(rid, x["ord"], x["station_id"], x["dist"]) for x in xs]
    con.executemany("INSERT INTO route_stops VALUES (?,?,?,?)", rows)
    print(f"정류소 {len(st):,} · 노선 변형 {len(rt):,} · 경유 정류소 {len(rows):,}")
    return paths


def main() -> int:
    t0 = time.perf_counter()
    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    paths = load_bis(con)
    route_num_of = {rid: num for rid, num in con.execute("SELECT route_id, route_num FROM routes")}
    route_len = {rid: ln for rid, ln in con.execute("SELECT route_id, route_len FROM routes")}
    by_num: dict[str, list[str]] = defaultdict(list)
    for rid, num in route_num_of.items():
        if rid in paths:
            by_num[T.route_no(num)].append(rid)

    manifest = [r for r in csv.DictReader((TT / "manifest.csv").open(encoding="utf-8-sig")) if r["status"] == "ok"]
    seen_hash: set[str] = set()
    report, n_trips, n_matched, n_st, n_season = [], 0, 0, 0, 0
    align_cache: dict[tuple, dict] = {}

    for m in manifest:
        wb = openpyxl.load_workbook(TT / "raw" / m["file"], data_only=True)
        sheets = []
        for ws in wb.worksheets:
            try:
                sh = T.read_sheet(ws)
            except Exception as e:  # noqa: BLE001
                report.append({"file": m["file"], "sheet": ws.title, "status": f"읽기 실패: {e}"})
                continue
            if sh["table_hash"] in seen_hash:  # 공동 노선·숨은 중복 묶음(예: 405151)
                continue
            seen_hash.add(sh["table_hash"])
            sheets.append(sh)
        wb.close()
        group_nums = [T.route_no(x) for x in re.sub(r"\(.*?\)", "", m["routes"]).split(",") if x.strip()]

        for t_no, sh in enumerate(sheets, start=1):
            dt = T.day_type(sh)
            table_id = f"{m['gschedule_id']}-t{t_no:02d}"
            prefix = T.sheet_route(sh)
            if sh["has_route_col"]:
                nums = sorted({T.route_no(t["route"].replace("동절기", "")) for t in sh["trips"] if t["route"]})
            else:
                nums = [prefix] if prefix else group_nums
            notes = T.service_notes(sh)
            trip_rows, st_rows, matched_here, used_routes = [], [], 0, defaultdict(int)
            last_regular: dict[str, str] = {}
            for k, trip in enumerate(sh["trips"], start=1):
                trip_id = f"{table_id}-{k:03d}"
                rnum = T.route_no(trip["route"].replace("동절기", "")) if sh["has_route_col"] and trip["route"] else (
                    nums[0] if len(nums) == 1 else "")
                cand_nums = [rnum] if rnum else nums
                times = unwrap(trip["times"])
                timed = [i for i, t in enumerate(times) if t is not None]
                xcols = {i for i, c in enumerate(trip["cells"]) if c.strip().upper() == "X"}

                def match(sub: list[int], min_ratio: float = 0.5):
                    """sub(시각 있는 열들)에 가장 잘 맞는 노선 변형 하나: (점수, route_id, 비율, [(경로 위치, 분, 열)])"""
                    best = None
                    for num in cand_nums:
                        for rid in by_num.get(num, []):
                            key = (sh["table_hash"], rid)
                            if key not in align_cache:
                                align_cache[key] = align(sh["stops"], paths[rid])
                            A = align_cache[key]
                            pts = [(A[i][0], times[i], i) for i in sub if i in A]
                            if len(pts) < 2:
                                continue
                            good = best_chain(pts, [p["dist"] for p in paths[rid]])
                            viol = len(pts) - len(good)
                            if len(good) < 2:
                                continue
                            lo, hi = good[0][0], good[-1][0]
                            xpen = sum(1 for i in xcols if i in A and lo < A[i][0] < hi)
                            span = paths[rid][hi]["dist"] - paths[rid][lo]["dist"]
                            total = max(route_len.get(rid) or paths[rid][-1]["dist"] or 1, 1)
                            ratio = len(good) / len(sub)
                            score = (ratio - 0.1 * viol / len(sub) - 0.1 * xpen / max(len(sh["stops"]), 1)
                                     - 0.15 * (1 - min(span / total, 1)))
                            if best is None or score > best[0]:
                                best = (score, rid, ratio, good)
                    return best if best and best[2] >= min_ratio else None

                # 왕복·순환 회차(예: 302 공항→국제대→공항)는 BIS에서 노선 변형 2개로 나뉘어 있으므로
                # 가장 잘 맞는 구간을 먼저 잡고, 그 앞·뒤에 남은 열을 다른 변형으로 한 번 더 맞춘다 (경계 열은 공유).
                segs = []
                # 순환 회차는 한 변형이 절반 이하만 덮을 수 있어 첫 구간은 0.3부터 받고, 전체 덮은 비율로 채택을 정한다
                main_seg = match(timed, 0.3) if len(timed) >= 2 else None
                if main_seg:
                    segs.append(main_seg)
                    c_lo, c_hi = main_seg[3][0][2], main_seg[3][-1][2]
                    before = [i for i in timed if i <= c_lo]
                    after = [i for i in timed if i >= c_hi]
                    for sub, pos in ((before, 0), (after, None)):
                        if len(sub) >= 3 or (len(sub) == 2 and sub not in ([c_lo], [c_hi])):
                            s2 = match(sub)
                            if s2 and s2[1] != main_seg[1]:
                                segs.insert(0, s2) if pos == 0 else segs.append(s2)
                covered = {p[2] for s in segs for p in s[3]}
                ratio = len(covered) / max(len(timed), 1)
                winter = 1 if "동절기" in trip["route"] or "(동절기)" in trip["label"] else 0
                replaces = last_regular.get(re.sub(r"\(동절기\)", "", trip["label"])) if winter else None
                if not winter:
                    last_regular[trip["label"]] = trip_id
                rid = " ".join(s[1] for s in segs) if segs and ratio >= 0.5 else None
                tm = [t for t in times if t is not None]
                trip_rows.append([trip_id, table_id, trip["label"], rnum or ",".join(nums), winter, replaces,
                                  trip["note"], json.dumps(trip["cells"], ensure_ascii=False),
                                  json.dumps(times), rid, round(ratio, 3), min(tm) if tm else None,
                                  max(tm) if tm else None, None, None])
                if not rid:
                    continue
                matched_here += 1
                for seg_no, (_, srid, _, good) in enumerate(segs):
                    used_routes[srid] += 1
                    path = paths[srid]
                    fixed = {j: t for j, t, _ in good}
                    seg_id = trip_id if seg_no == 0 else f"{trip_id}#{seg_no}"
                    for a, b in zip(good, good[1:]):
                        (ja, ta, _), (jb, tb, _) = a, b
                        da, db = path[ja]["dist"], path[jb]["dist"]
                        for j in range(ja, jb + (1 if b is good[-1] else 0)):
                            if j in fixed:
                                st_rows.append((seg_id, srid, path[j]["ord"], path[j]["station_id"], fixed[j], 0))
                            else:
                                frac = (path[j]["dist"] - da) / (db - da) if db > da else 0
                                st_rows.append((seg_id, srid, path[j]["ord"], path[j]["station_id"],
                                                round(ta + (tb - ta) * frac), 1))
            n_season += apply_season_rules(trip_rows, sh["stops"], " · ".join(notes))
            con.executemany("INSERT INTO tt_trips VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", trip_rows)
            con.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?)", st_rows)
            con.execute("INSERT INTO tt_tables VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (table_id, m["gschedule_id"], m["routes"], int(m["groute_type"]), m["file"], sh["title"],
                         sh["route_label"], json.dumps(nums, ensure_ascii=False), dt, T.service_type(sh, m["routes"]),
                         " · ".join(notes), sh["effective_date"], sh["direction_title"], sh["path"],
                         sh["service_info"], json.dumps(sh["stops"], ensure_ascii=False), len(trip_rows), matched_here))
            n_trips += len(trip_rows)
            n_matched += matched_here
            n_st += len(st_rows)
            report.append({"file": m["file"], "sheet": sh["title"], "table_id": table_id, "routes": ",".join(nums),
                           "day_type": dt, "trips": len(trip_rows), "matched": matched_here,
                           "bis_routes": " ".join(f"{route_num_of[r]}:{r}×{c}" for r, c in used_routes.items()),
                           "status": "ok" if matched_here == len(trip_rows) else (
                               "일부" if matched_here else ("BIS 노선 없음" if not any(by_num.get(n) for n in nums) else "맞춤 실패"))})

    con.executescript(INDEXES)
    con.executemany("INSERT INTO meta VALUES (?,?)", [
        ("built_at", time.strftime("%Y-%m-%d %H:%M:%S")),
        ("bis_manifest", (BIS / "manifest.json").read_text(encoding="utf-8")),
        ("timetable_files", str(len(manifest))),
    ])
    con.commit()
    con.close()
    with REPORT.open("w", newline="", encoding="utf-8-sig") as f:
        fields = ["file", "sheet", "table_id", "routes", "day_type", "trips", "matched", "bis_routes", "status"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(report)
    tables = sum(1 for r in report if r.get("table_id"))
    print(f"시간표 파일 {len(manifest)} · 표 {tables} · 회차 {n_trips:,} · 경로에 맞춘 회차 {n_matched:,} "
          f"({n_matched / max(n_trips, 1):.1%}) · 정류장별 시각 {n_st:,}행 · 계절 조건 회차 {n_season}")
    from collections import Counter
    print("표 상태:", dict(Counter(r["status"] for r in report)))
    print(f"→ {DB} ({DB.stat().st_size / 1e6:.1f} MB), 보고서 {REPORT} · {time.perf_counter() - t0:.0f}초")
    return 0


if __name__ == "__main__":
    sys.exit(main())
