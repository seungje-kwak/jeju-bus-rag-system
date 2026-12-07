"""공식 이용 안내 검색 (DESIGN_v2.1.md 3-7, 할 일 A4) — bus_info 도구의 본체.

data/info/docs.json(scripts/collect_info.py가 만든 제주버스정보시스템 요금 안내·공항 리무진·공지 조각과
data/info/tips.json에서 온 외국인 이용 팁 조각)에서
질문 핵심어와 가장 잘 맞는 조각을 찾는다. 임베딩 없이 글자 2-gram BM25 (조각이 수십 개뿐이고,
Gemini 호출이나 큰 모델 없이 이미지·비용을 그대로 두기 위해).

확인:  python -I -X utf8 scripts/businfo.py 환승 할인 시간
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "data" / "info" / "docs.json"
K1, B = 1.2, 0.75
TITLE_W = 2           # 제목은 두 번 센다
PAST_W = 0.6          # 끝난 임시 공지는 덜 앞에
TEXT_CHARS = 900
STOP = {"버스", "제주", "제주버스", "알림", "안내", "관련", "정보", "어떻게", "무엇", "얼마", "있나요", "되나요", "알려줘"}


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", " ", str(s).lower()).strip()


def tokens(s: str) -> list[str]:
    """단어(2글자 이상) + 단어 안의 글자 2-gram. 숫자(노선 번호)는 통째로."""
    out = []
    for w in _norm(s).split():
        if w in STOP:
            continue
        if w.isdigit() or re.fullmatch(r"\d+[a-z가-힣]*", w):
            out.append(re.match(r"\d+", w).group(0))
            w = re.sub(r"^\d+", "", w)
        if len(w) >= 2:
            out.append(w)
            out += [w[i:i + 2] for i in range(len(w) - 1)] if len(w) > 2 else []
        elif w:
            out.append(w)
    return out


def _passages(d: dict, size: int = 700) -> list[dict]:
    """긴 조각(환승 할인 안내 + 예시 표 + 다인승 등)은 줄 단위로 size자 안팎씩 나눈다 — 질문에 맞는 부분이 잘리지 않게."""
    if len(d["text"]) <= size:
        return [d]
    parts, buf = [], []
    for line in d["text"].split("\n"):
        if buf and sum(len(x) + 1 for x in buf) + len(line) > size:
            parts.append("\n".join(buf))
            buf = []
        buf.append(line)
    if buf:
        parts.append("\n".join(buf))
    return [{**d, "text": t, "part": f"{k}/{len(parts)}"} for k, t in enumerate(parts, 1)]


class InfoIndex:
    def __init__(self, path: Path = DOCS):
        self.path = path
        self.ok = path.exists()
        data = json.loads(path.read_text(encoding="utf-8")) if self.ok else {"docs": []}
        self.collected_at = data.get("collected_at")
        self.docs = [p for d in data["docs"] for p in _passages(d)]
        self.tf = []
        for d in self.docs:
            c = Counter(tokens(d["text"]))
            for t in tokens(d["title"]):
                c[t] += TITLE_W
            for t in tokens(d.get("keywords", "")):  # 이용 팁: 사람이 붙인 찾는 말 (외국인이 쓰는 표현 포함)
                c[t] += 1
            self.tf.append(c)
        self.n = len(self.docs)
        self.avg = sum(sum(c.values()) for c in self.tf) / max(1, self.n)
        df = Counter(t for c in self.tf for t in c)
        self.idf = {t: math.log(1 + (self.n - v + 0.5) / (v + 0.5)) for t, v in df.items()}

    def _score(self, q: list[str], i: int) -> float:
        c, ln = self.tf[i], sum(self.tf[i].values())
        s = 0.0
        for t in set(q):
            f = c.get(t, 0)
            if f:
                s += self.idf.get(t, 0) * f * (K1 + 1) / (f + K1 * (1 - B + B * ln / self.avg))
        return s

    def search(self, query: str, k: int = 3, today: date | None = None, kind: str | None = None) -> dict:
        if not self.ok:
            return {"error": "이용 정보 자료가 없음 (scripts/collect_info.py로 수집해야 함)"}
        today = today or date.today()
        q = tokens(query)
        scored = []
        for i, d in enumerate(self.docs):
            if kind and d["kind"] != kind:
                continue
            s = self._score(q, i)
            past = bool(d.get("effective_to") and d["effective_to"] < today.isoformat())
            if past:
                s *= PAST_W
            if s > 0:
                scored.append((s, i, past))
        scored.sort(reverse=True)
        res = []
        for s, i, past in scored[:k]:
            d = self.docs[i]
            item = {"title": d["title"], "kind": d["kind"], "date": f"{d['date']} ({d['date_kind']})",
                    "text": d["text"][:TEXT_CHARS] + ("…" if len(d["text"]) > TEXT_CHARS else ""), "url": d["url"]}
            if d.get("effective_from") or d.get("effective_to"):
                item["effective"] = f"{d.get('effective_from', '')}~{d.get('effective_to', '')}"
            if past:
                item["past"] = True  # 이미 끝난 임시 변경
            if d.get("part"):
                item["part"] = d["part"]
            if d.get("attachments"):
                item["attachments"] = d["attachments"]
            if d.get("sources"):  # 이용 팁: 출처마다 이름·날짜·주소(운영자 경험은 kind=경험, 주소 없음), 공식 안내가 아닌 출처가 섞이면 official=false
                item["sources"] = [{k: x[k] for k in ("name", "kind", "date", "url") if x.get(k)} for x in d["sources"]]
                item["official"] = bool(d.get("official"))
            res.append(item)
        out = {"query": query, "results": res,
               "source": "제주버스정보시스템(bus.jeju.go.kr) 공식 안내. kind가 '이용 팁'인 조각은 사람이 출처를 확인해 쓴 팁이고 출처는 sources",
               "collected_at": self.collected_at}
        if not res:
            out["note"] = "맞는 공식 안내를 찾지 못함 → 자료에 없다고 답할 것"
        return out


def main() -> int:
    q = " ".join(sys.argv[1:]) or "환승 할인"
    print(json.dumps(InfoIndex().search(q), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
