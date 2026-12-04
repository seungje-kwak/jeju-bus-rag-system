"""시간표 엑셀 시트 읽기 (v1 05_bus_rag/scripts/build_chunks.py의 read_sheet 계열을 옮겨 온 것).

v1에서 검증한 규칙(DESIGN.md 5-5·5-6)을 그대로 쓴다.
- 7행 근처의 '구분' 행이 머리글. 그 위는 노선 이름·경유 정류소·방향 제목·운행 정보·시행일.
- '구분' 칸이 병합된 행(43번 '동절기')은 위 회차의 변형 운행.
- 시각이 하나도 없는 열은 정류장이 아닌 정보 열.
- 한 회차 안에서 정류장 순서와 맞지 않는 시각은 이상값으로 표시.
v2에서 바뀐 점: 회차마다 열별 (정류장 이름, 분, 원문)을 그대로 돌려준다 (정류장 DB 연결·보간용).
"""

from __future__ import annotations

import hashlib
import json
import re

TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")
WEEKDAY_ONLY_RE = re.compile(r"토[\s,.·]*(?:공휴일?|휴일)[^\n]{0,15}?(?:운행|운영)\s*안\s*함")
VACATION_OFF_RE = re.compile(r"방학기간[^\n]{0,10}?(?:운행|운영)\s*안\s*함")
WINTER_RE = re.compile(r"동절기\([^)]*\)[^\n※]*")


def clean_text(v) -> str:
    if v is None:
        return ""
    return re.sub(r"\s+", " ", str(v)).strip()


def clean_header(v) -> str:
    """정류장 이름: 짧은 줄바꿈은 붙이고 긴 것은 띄움, '함  덕' → '함덕'."""
    if v is None:
        return ""
    parts = [p.strip() for p in str(v).split("\n") if p.strip()]
    s = ""
    for p in parts:
        glue = "" if (not s or p.startswith("(") or len(s) + len(p) <= 10) else " "
        s = s + glue + p
    toks = s.split()
    if len(toks) > 1 and all(len(t) == 1 for t in toks):
        s = "".join(toks)
    return re.sub(r"\s+", " ", s).strip()


def iso_date(s: str) -> str:
    nums = re.findall(r"\d+", s)
    if len(nums) < 3:
        return ""
    y, mo, d = nums[:3]
    return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"


def out_of_order(times: list[int | None]) -> set[int]:
    idx = [i for i, t in enumerate(times) if t is not None]
    bad = set()
    for a, b in zip(idx, idx[1:]):
        if times[b] < times[a]:
            nxt = next((times[j] for j in idx if j > b), None)
            bad.add(a if nxt is None or times[a] > nxt else b)
    return bad


def clean_cell(v) -> str:
    if v is None:
        return ""
    if hasattr(v, "hour") and hasattr(v, "minute"):  # 엑셀 시각 형식 셀(datetime.time)
        return f"{v.hour:02d}:{v.minute:02d}"
    s = str(v).strip()
    if re.match(r"\d{1,2}:\d{2}", s):
        s = re.sub(r"\s*\n\s*", "", s)
        s = re.sub(r"^(\d):", r"0\1:", s)
    else:
        s = re.sub(r"\s+", " ", s)
    return s.replace("|", "/")


def to_min(s: str) -> int | None:
    m = TIME_RE.search(s or "")
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def hhmm(m) -> str:
    if m is None:
        return ""
    m = int(m)
    return f"{m // 60:02d}:{m % 60:02d}"


def route_no(s: str) -> str:
    """'800-1(심야)' → '800-1', '302번' → '302'"""
    return re.sub(r"\s+|\(.*?\)", "", s.replace("번", ""))


def read_sheet(ws) -> dict:
    grid = [list(r) for r in ws.iter_rows(values_only=True)]
    merged_fill = {}
    for rng in ws.merged_cells.ranges:
        top = ws.cell(rng.min_row, rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                if (r, c) != (rng.min_row, rng.min_col):
                    merged_fill[(r, c)] = top

    hdr_i = next((i for i, r in enumerate(grid) if any(clean_header(v) == "구분" for v in r)), None)
    if hdr_i is None:
        raise ValueError("'구분' 머리글 행이 없음")
    raw_hdr = [clean_header(v) for v in grid[hdr_i]]
    last = max(i for i, h in enumerate(raw_hdr) if h)
    hdr = raw_hdr[: last + 1]
    c_gu = hdr.index("구분")
    c_route = hdr.index("노선번호") if "노선번호" in hdr else None
    c_note = next((i for i, h in enumerate(hdr) if h.replace(" ", "").startswith("비고")), None)
    cand = [i for i in range(c_gu + 1, len(hdr)) if i not in (c_route, c_note) and hdr[i]]

    def has_time(c):
        return any(TIME_RE.search(clean_cell(r[c]) if c < len(r) else "") for r in grid[hdr_i + 1:])

    stop_cols = [c for c in cand if has_time(c)]
    info_cols = [c for c in cand if not has_time(c)]

    top_rows = grid[:hdr_i]

    def row_texts(i):
        return [clean_text(v) for v in (top_rows[i] if i < len(top_rows) else []) if clean_text(v)]

    r2, r3, r5 = row_texts(1), row_texts(2), row_texts(4)
    top_all = "\n".join(str(v) for r in top_rows for v in r if v)
    eff = re.search(r"시행일\s*:\s*([0-9][0-9.\s]*[0-9])", re.sub(r"\s+", " ", top_all))
    service_info = next((t for t in r5 if "시행일" not in t), "")

    trips, anomalies, notes_rows = [], [], []
    for ri in range(hdr_i + 1, len(grid)):
        row = grid[ri][: last + 1] + [None] * (last + 1 - len(grid[ri][: last + 1]))
        gu = row[c_gu]
        is_variant = False
        if gu is None and (ri + 1, c_gu + 1) in merged_fill:
            gu = merged_fill[(ri + 1, c_gu + 1)]
            is_variant = True
        cells = [clean_cell(v) for v in row]
        if not any(TIME_RE.search(cells[c]) for c in stop_cols):
            continue
        timed_cells = [cells[c] for c in stop_cols if TIME_RE.search(cells[c])]
        if len(timed_cells) == 1 and len(TIME_RE.findall(timed_cells[0])) >= 2:
            # '14:00 ~ 20:30 (실시간 호출형) 수요응답 호출운행' 같은 안내 행 → 회차가 아니라 표 메모
            parts = [c for c in cells if c and c != clean_text(gu)]
            note = ""
            for p in parts:  # 한 글자씩 칸에 나눠 쓴 글('수','요','응','답')은 붙인다
                note += p if (len(p) == 1 and note and not note.endswith(" ")) else (" " + p + ("" if len(p) == 1 else " "))
            note = re.sub(r"\s+", " ", note).strip()
            notes_rows.append(re.sub(r"\b([가-힣]) (?=[가-힣]\b)", r"\1", note))  # '수 요 응 답' → '수요응답'
            continue
        gu_s = clean_text(gu)
        if re.fullmatch(r"\d+(\.0)?", gu_s):
            gu_s = str(int(float(gu_s)))
        route = cells[c_route] if c_route is not None else ""
        if is_variant and route == "동절기" and trips:
            route = f"{trips[-1]['route']} 동절기".strip()
            label = f"{gu_s}(동절기)"
        else:
            label = gu_s or "-"
        col_times = [to_min(cells[c]) for c in stop_cols]
        bad = out_of_order(col_times)
        for i in sorted(bad):
            anomalies.append({"sheet": ws.title, "trip": label, "stop": hdr[stop_cols[i]], "value": cells[stop_cols[i]]})
        trips.append({
            "label": label, "route": route, "variant": is_variant,
            "info": [cells[c] for c in info_cols],
            "cells": [cells[c] for c in stop_cols],
            "times": [None if i in bad else t for i, t in enumerate(col_times)],
            "note": cells[c_note] if c_note is not None else "",
        })

    body_sig = json.dumps([hdr] + [[clean_cell(v) for v in (r[: last + 1])] for r in grid[hdr_i:]], ensure_ascii=False)
    return {
        "title": ws.title, "header": hdr, "anomalies": anomalies,
        "info_headers": [hdr[c] for c in info_cols],
        "stops": [hdr[c] for c in stop_cols], "has_route_col": c_route is not None,
        "route_label": r2[0] if r2 else "", "path": r2[-1] if len(r2) > 1 else "",
        "direction_title": r3[0] if r3 else "", "service_info": service_info,
        "effective_date": iso_date(eff.group(1)) if eff else "",
        "top_text": top_all, "trips": trips, "note_rows": notes_rows,
        "table_hash": hashlib.sha256(body_sig.encode()).hexdigest()[:16],
    }


def day_type(sheet: dict) -> str:
    t = sheet["title"]
    if "(평일)" in t or t.endswith("평일"):
        return "평일"
    if "(휴일)" in t or "(주말)" in t or t.endswith("휴일"):
        return "토·공휴일"
    if WEEKDAY_ONLY_RE.search(sheet["top_text"]):
        return "평일"
    return "매일"


def service_type(sheet: dict, group_name: str = "") -> str:
    if "수요맞춤형" in sheet["route_label"] or "수요맞춤형" in group_name:
        return "수요맞춤형"
    if "새벽심야" in group_name or "심야" in sheet["title"]:
        return "새벽심야"
    if "임시운행" in sheet["title"]:
        return "임시운행"
    if "(등교)" in sheet["title"] or "(등하교)" in sheet["title"]:
        return "등하교"
    if "입항일" in sheet["top_text"]:
        return "크루즈 입항일 운행"
    return "일반"


def service_notes(sheet: dict) -> list[str]:
    notes = []
    if VACATION_OFF_RE.search(sheet["top_text"]):
        notes.append("방학기간 운행 안함")
    if "입항일" in sheet["top_text"]:
        notes.append("크루즈 입항일만 운행")
    m = WINTER_RE.search(sheet["top_text"])
    if m:
        notes.append(clean_text(m.group(0)))
    notes += [re.sub(r"\s+", " ", n)[:80] for n in sheet.get("note_rows", [])]
    return notes


def sheet_route(sheet: dict) -> str:
    """시트 이름 앞의 노선 번호 ('302(평일)' → '302', '43-1번' → '43-1')."""
    m = re.match(r"\s*(\d+(?:-\d+)?)", sheet["title"])
    return m.group(1) if m else ""
