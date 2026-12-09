"""정류장·장소 이름을 영어·중국어(간체)·일본어로 (v2.3.2 tasks/prd-nearest-stop-lang-v2.3.2.md 4-6 ~ 4-8).

LLM·네트워크 없이 사전(data/names_dict.json)과 규칙만 쓴다. 관광정보 API로 받은 장소 목록(data/names_tour.json,
scripts/collect_tour.py가 만듦)이 있으면 검색에 함께 쓴다.

- romanize(ko): 국어의 로마자 표기법(2000) 기본 규칙 (받침 이어 읽기, 비음화, 유음화)
- kana(ko): 한국어 → 가타카나 (간단 규칙)
- translate(ko, lang): {"t": 번역 이름, "k": 방향을 뺀 한국어 이름, "d": 번역 방향 | None}
- Names: 정류장 이름 표(서버가 켜질 때 한 번)와 외국어 검색
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DICT = ROOT / "data" / "names_dict.json"
TOUR = ROOT / "data" / "names_tour.json"
LANGS = ("en", "zh", "ja")

HANGUL = re.compile(r"[가-힣]+")
DIR = re.compile(r"\(\s*([^()]*?)\s*(방면|방향)\s*\)")
TOWARD = {"en": "toward {x}", "zh": "{x}方向", "ja": "{x}方面"}

# ---------- 소리 (자모) ----------
INIT = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
VOWEL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"]
FINAL = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ", "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ",
         "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]
SIMPLE_FINAL = {"ㄳ": "ㄱ", "ㄵ": "ㄴ", "ㄶ": "ㄴ", "ㄺ": "ㄱ", "ㄻ": "ㅁ", "ㄼ": "ㄹ", "ㄽ": "ㄹ", "ㄾ": "ㄹ", "ㄿ": "ㅂ", "ㅀ": "ㄹ", "ㅄ": "ㅂ"}
R_INIT = {"ㄱ": "g", "ㄲ": "kk", "ㄴ": "n", "ㄷ": "d", "ㄸ": "tt", "ㄹ": "r", "ㅁ": "m", "ㅂ": "b", "ㅃ": "pp", "ㅅ": "s", "ㅆ": "ss",
          "ㅇ": "", "ㅈ": "j", "ㅉ": "jj", "ㅊ": "ch", "ㅋ": "k", "ㅌ": "t", "ㅍ": "p", "ㅎ": "h"}
R_FINAL = {"": "", "ㄱ": "k", "ㄲ": "k", "ㅋ": "k", "ㄴ": "n", "ㄷ": "t", "ㅅ": "t", "ㅆ": "t", "ㅈ": "t", "ㅊ": "t", "ㅌ": "t", "ㅎ": "t",
           "ㄹ": "l", "ㅁ": "m", "ㅂ": "p", "ㅍ": "p", "ㅇ": "ng"}
VELAR, DENTAL, LABIAL = {"ㄱ", "ㄲ", "ㅋ"}, {"ㄷ", "ㅅ", "ㅆ", "ㅈ", "ㅊ", "ㅌ", "ㅎ"}, {"ㅂ", "ㅍ"}
ASPIRATE = {"ㄱ": "ㅋ", "ㄷ": "ㅌ", "ㅈ": "ㅊ", "ㅂ": "ㅍ"}


def _syllables(ko: str) -> list[list[str]]:
    """한글 글자 줄 → [[첫소리, 모음 번호, 받침], ...] 에 소리 바뀜(이어 읽기·비음화·유음화)을 적용한 것."""
    syl = []
    for ch in ko:
        c = ord(ch) - 0xAC00
        f = FINAL[c % 28]
        syl.append([INIT[c // 588], (c % 588) // 28, SIMPLE_FINAL.get(f, f)])
    for a, b in zip(syl, syl[1:]):
        f, i = a[2], b[0]
        if not f:
            continue
        if i == "ㅇ":  # 이어 읽기
            if f == "ㅇ":
                continue
            a[2] = ""
            if f != "ㅎ":
                b[0] = f
        elif f == "ㅎ" and i in ASPIRATE:
            a[2], b[0] = "", ASPIRATE[i]
        elif i in ("ㄴ", "ㅁ") and f in VELAR | DENTAL | LABIAL:
            a[2] = "ㅇ" if f in VELAR else "ㄴ" if f in DENTAL else "ㅁ"
        elif f == "ㄴ" and i == "ㄹ":
            a[2] = "ㄹ"
        elif f == "ㄹ" and i == "ㄴ":
            b[0] = "ㄹ"
        elif i == "ㄹ" and f in ("ㅁ", "ㅇ"):
            b[0] = "ㄴ"
        elif i == "ㄹ" and f in VELAR:
            a[2], b[0] = "ㅇ", "ㄴ"
        elif i == "ㄹ" and f in LABIAL:
            a[2], b[0] = "ㅁ", "ㄴ"
    return syl


def romanize(ko: str) -> str:
    """한글 덩어리 → 로마자 (첫 글자만 대문자, 하이픈 없음). 한글이 아닌 글자는 그대로."""
    out = []
    for run in re.split(r"([가-힣]+)", ko):
        if not run or not HANGUL.fullmatch(run):
            out.append(run)
            continue
        s, prev_l = [], False
        for ini, v, fin in _syllables(run):
            s.append(("l" if ini == "ㄹ" and prev_l else R_INIT[ini]) + VOWEL[v] + R_FINAL[fin])
            prev_l = fin == "ㄹ"
        w = "".join(s)
        out.append(w[:1].upper() + w[1:])
    return "".join(out)


# 가타카나: 자음 줄 × 모음(a i u e o)
_ROWS = {
    "": "アイウエオ", "k": "カキクケコ", "g": "ガギグゲゴ", "s": "サシスセソ", "n": "ナニヌネノ", "h": "ハヒフヘホ",
    "p": "パピプペポ", "b": "バビブベボ", "m": "マミムメモ", "r": "ラリルレロ",
}
_SPECIAL = {"t": ["タ", "ティ", "トゥ", "テ", "ト"], "d": ["ダ", "ディ", "ドゥ", "デ", "ド"],
            "ch": ["チャ", "チ", "チュ", "チェ", "チョ"], "j": ["ジャ", "ジ", "ジュ", "ジェ", "ジョ"]}
_GLIDE = {"a": ("", "a"), "ae": ("", "e"), "ya": ("y", "a"), "yae": ("y", "e"), "eo": ("", "o"), "e": ("", "e"),
          "yeo": ("y", "o"), "ye": ("y", "e"), "o": ("", "o"), "wa": ("w", "a"), "wae": ("w", "e"), "oe": ("w", "e"),
          "yo": ("y", "o"), "u": ("", "u"), "wo": ("w", "o"), "we": ("w", "e"), "wi": ("w", "i"), "yu": ("y", "u"),
          "eu": ("", "u"), "ui": ("w", "i"), "i": ("", "i")}
_SMALL_Y = {"a": "ャ", "u": "ュ", "o": "ョ", "e": "ェ"}
_SMALL_W = {"a": "ァ", "i": "ィ", "e": "ェ", "o": "ォ"}
_IDX = {"a": 0, "i": 1, "u": 2, "e": 3, "o": 4}
_K_FINAL = {"ㅇ": "ン", "ㄴ": "ン", "ㅁ": "ム", "ㄹ": "ル", "ㄱ": "ク", "ㄲ": "ク", "ㅋ": "ク", "ㅂ": "プ", "ㅍ": "プ"}
_OBSTRUENT = VELAR | DENTAL | LABIAL


def _kana_cv(c: str, glide: str, v: str) -> str:
    row = _SPECIAL.get(c) or _ROWS[c]
    base = lambda x: row[_IDX[x]]  # noqa: E731
    if glide == "y":
        if c == "":
            return {"a": "ヤ", "u": "ユ", "o": "ヨ", "e": "イェ"}.get(v, "イ")
        if c in ("ch", "j"):
            return base(v)
        if c in ("t", "d"):
            return base("e") + _SMALL_Y.get(v, "")
        return base("i") + _SMALL_Y.get(v, "")
    if glide == "w":
        if c == "":
            return {"a": "ワ", "i": "ウィ", "e": "ウェ", "o": "ウォ"}.get(v, "ウ")
        return base("u") + _SMALL_W.get(v, "")
    return base(v)


def kana(ko: str) -> str:
    """한글 덩어리 → 가타카나. 덩어리 첫 ㄱㄷㅂㅈ과 막히는 받침 뒤는 맑은소리, 그 밖은 흐린소리."""
    out = []
    for run in re.split(r"([가-힣]+)", ko):
        if not run or not HANGUL.fullmatch(run):
            out.append(run)
            continue
        syl = _syllables(run)
        for n, (ini, v, fin) in enumerate(syl):
            hard = n == 0 or syl[n - 1][2] in _OBSTRUENT
            c = {"ㄱ": "k" if hard else "g", "ㄲ": "k", "ㅋ": "k", "ㄴ": "n", "ㄷ": "t" if hard else "d", "ㄸ": "t", "ㅌ": "t",
                 "ㄹ": "r", "ㅁ": "m", "ㅂ": "p" if hard else "b", "ㅃ": "p", "ㅍ": "p", "ㅅ": "s", "ㅆ": "s", "ㅇ": "",
                 "ㅈ": "ch" if hard else "j", "ㅉ": "ch", "ㅊ": "ch", "ㅎ": "h"}[ini]
            glide, core = _GLIDE[VOWEL[v]]
            out.append(_kana_cv(c, glide, core) + (_K_FINAL.get(fin, "ッ") if fin else ""))
    return "".join(out)


# ---------- 사전 ----------
@lru_cache(maxsize=1)
def load() -> dict:
    d = json.loads(DICT.read_text(encoding="utf-8"))
    words = [w for w in d["words"]]
    d["_end"] = sorted([w for w in words if w.get("at", "end") == "end"], key=lambda w: -len(w["ko"]))
    d["_start"] = sorted([w for w in words if w.get("at") == "start"], key=lambda w: -len(w["ko"]))
    d["_full"] = {w["ko"]: w for w in words if w.get("at") == "full"}
    d["_roots"] = {r["ko"]: r for r in d["roots"]}
    d["_places"] = {p["ko"]: p for p in d["places"]}
    d["tour"] = json.loads(TOUR.read_text(encoding="utf-8")) if TOUR.exists() else []
    return d


def version() -> str:
    h = hashlib.sha256(DICT.read_bytes() + (TOUR.read_bytes() if TOUR.exists() else b"")).hexdigest()
    return h[:8]


def _translit(ko: str, lang: str) -> str:
    return kana(ko) if lang == "ja" else romanize(ko)


def _ordinal(c: str, lang: str) -> str:
    """'2차' → 2nd / 2期 / 2次 (아파트 단지 차수)."""
    n = int(c[:-1])
    return {"en": f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}",
            "zh": f"{n}期", "ja": f"{n}次"}[lang]


def _core(c: str, lang: str) -> str:
    """고유 이름 부분: roots 그대로 / roots로 남김없이 나뉨 / 음역. 숫자·영문은 그대로."""
    D = load()
    out = []
    for run in re.split(r"(\d+차|[가-힣]+)", c):
        if not run:
            continue
        if re.fullmatch(r"\d+차", run):
            out.append(_ordinal(run, lang))
            continue
        if not HANGUL.fullmatch(run):
            out.append(run)
            continue
        r = D["_roots"].get(run)
        if r and r.get(lang):
            out.append(r[lang])
            continue
        parts, i = [], 0  # roots 이어 붙이기 (가장 긴 것부터)
        while i < len(run):
            for j in range(len(run), i, -1):
                rr = D["_roots"].get(run[i:j])
                if rr and rr.get(lang) and j - i >= 2:
                    parts.append(rr[lang])
                    i = j
                    break
            else:
                parts = None
                break
        if parts:
            out.append((" " if lang == "en" else "").join(parts))
        else:
            out.append(_translit(run, lang))
    return _join(out, lang, space_digits=True)


def _join(parts: list[str], lang: str, space_digits: bool = False) -> str:
    """en은 띄어 쓰고, zh·ja는 붙여 쓰되 로마자 덩어리 앞뒤만 띄운다."""
    parts = [p for p in parts if p]
    if not parts:
        return ""
    s = parts[0]
    for p in parts[1:]:
        if lang == "en":
            joint = " "
        else:
            joint = " " if (s[-1:].isascii() and s[-1:].isalpha()) or (p[:1].isascii() and p[:1].isalpha()) else ""
        s += joint + p
    return s


def chunk(c: str, lang: str) -> str:
    """띄어쓰기 없는 덩어리 하나: 앞 낱말(start) → 고유 이름 → 끝 낱말(end), 하이픈 낱말(hy)은 앞말에 붙인다."""
    D = load()
    c = c.strip()
    if not c:
        return ""
    if c in D["_full"]:
        return D["_full"][c][lang]
    hand = D["stops"].get(c) or D["_places"].get(c)
    if hand and hand.get(lang):
        return hand[lang]
    m = re.fullmatch(r"제(\d+)(\D*)", c)  # 제1청사 → Government Building 1 / 第1办公楼
    if m:
        rest = chunk(m.group(2), lang) if m.group(2) else ""
        return (f"{rest} {m.group(1)}" if rest else f"No. {m.group(1)}") if lang == "en" else f"第{m.group(1)}{rest}"
    m = re.fullmatch(r"(\D+?)(\d+)", c)  # 제주국제공항3 → Jeju International Airport 3
    if m:
        return _join([chunk(m.group(1), lang), m.group(2)], lang)
    if re.fullmatch(r"\d+차", c):
        return _ordinal(c, lang)
    pre = []
    changed = True
    while changed:
        changed = False
        for w in D["_start"]:
            if c.startswith(w["ko"]) and len(c) > len(w["ko"]):
                pre.append(w)
                c = c[len(w["ko"]):]
                changed = True
                break
    suf = []
    changed = True
    while changed and c:
        changed = False
        r = D["_roots"].get(c)
        if r and r.get(lang) and suf:  # 남은 것이 지명이면 멈춤
            break
        for w in D["_end"]:
            if c.endswith(w["ko"]) and len(c) - len(w["ko"]) >= w.get("min", 0):
                if len(c) == len(w["ko"]) and suf and w.get("hy"):
                    continue
                suf.insert(0, w)
                c = c[:-len(w["ko"])]
                changed = True
                break
    core = _core(c, lang) if c else ""
    out = [w[lang] for w in pre]
    s = _join(out + ([core] if core else []), lang)
    for w in suf:
        if lang == "en" and w.get("en_pre"):
            s = _join([w["en"], s], lang)
        elif lang == "en" and w.get("hy"):
            s += w["en"]
        else:
            s = _join([s, w[lang]], lang)
    return s


def phrase(s: str, lang: str) -> str:
    """띄어쓰기·쉼표로 나뉜 글. 괄호 '(X)'는 안을 번역해 괄호째 둔다."""
    out = []
    for m in re.finditer(r"\(([^()]*)\)|([^()]+)", s):
        if m.group(1) is not None:
            k = re.fullmatch(r"\s*정류장\s*(\d+)\s*곳\s*", m.group(1))  # 묶은 정류장 수 (plan_trip 끝점 이름)
            if k:
                n = int(k.group(1))
                out.append({"en": f"({n} stops)", "zh": f"({n}个站)", "ja": f"(停留所{n}か所)"}[lang])
                continue
            out.append("(" + _commas(m.group(1), lang) + ")")
            continue
        words = []
        for w in re.split(r"\s+", m.group(2).strip()):
            if not w:
                continue
            pre = next((x for x in load()["_end"] if x["ko"] == w and x.get("en_pre")), None)
            if pre and lang == "en" and words:  # '후문 앞' → Front of … Back Gate
                words = [pre["en"], _join(words, lang)]
            else:
                words.append(chunk(w, lang))
        out.append(_join(words, lang, space_digits=True))
    res = ""
    for p in out:
        if not p:
            continue
        if p.startswith("(") and res:
            res += " " + p if lang == "en" else p
        else:
            res = _join([res, p], lang) if res else p
    return res


def _commas(s: str, lang: str) -> str:
    return (", " if lang == "en" else "、").join(phrase(x.strip(), lang) for x in s.split(",") if x.strip())


@lru_cache(maxsize=20000)
def translate(ko: str, lang: str) -> dict:
    """정류장·장소 이름 → {"t", "k", "d"}. lang: en | zh | ja."""
    D = load()
    ko = re.sub(r"\s+", " ", (ko or "").strip())
    d = None
    names_t, names_k = [], []
    for part in [p.strip() for p in re.split(r"\s*/\s*", ko) if p.strip()]:
        m = DIR.search(part)
        if m:
            if d is None:
                d = TOWARD[lang].format(x=_commas(m.group(1), lang))
            part = (part[:m.start()] + part[m.end():]).strip()
        names_k.append(part)
        hand = D["stops"].get(part) or D["_places"].get(part)
        if hand and hand.get(lang):
            names_t.append(hand[lang])
        else:
            names_t.append(_commas(part, lang) if "," in part and "(" not in part else phrase(part, lang))
    return {"t": " / ".join(names_t), "k": " / ".join(names_k), "d": d}


# ---------- 검색 ----------
def norm_latin(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())


def norm_han(s: str) -> str:
    han = load()["han"]
    s = "".join(han.get(ch, ch) for ch in (s or ""))
    return re.sub(r"[\s·・.,、()（）\[\]\-]", "", s).lower()


def norm(s: str, script: str) -> str:
    return norm_latin(s) if script == "en" else norm_han(s)


def score(q: str, name: str) -> float:
    """같으면 1, 한쪽이 다른 쪽을 품으면 0.9 ~ 0.95, 아니면 비슷함 (difflib, 길이가 많이 다르면 0)."""
    if not q or not name:
        return 0.0
    if q == name:
        return 1.0
    if q in name:
        return 0.9 + 0.05 * len(q) / len(name)
    if name in q and len(name) >= 3:
        return 0.85 * len(name) / len(q) + 0.05
    lq, ln = len(q), len(name)
    if 2 * min(lq, ln) / (lq + ln) < 0.8:
        return 0.0
    sm = difflib.SequenceMatcher(None, q, name)
    if sm.quick_ratio() < 0.8:
        return 0.0
    return sm.ratio()


def words_score(q: str, name: str) -> float:
    """영어 낱말: 검색어 낱말이 모두 이름 낱말의 앞부분이면 0.88 ('iho beach' → 'Iho Tewoo Beach')."""
    qw, nw = re.findall(r"[0-9a-z]+", q.lower()), re.findall(r"[0-9a-z]+", name.lower())
    if len(qw) < 2 or not nw:
        return 0.0
    return 0.88 if all(any(w.startswith(x) for w in nw) for x in qw) else 0.0


def _hav(a_lat, a_lon, b_lat, b_lon) -> float:
    import math
    x = math.radians(b_lon - a_lon) * math.cos(math.radians((a_lat + b_lat) / 2))
    return 6371000 * math.hypot(x, math.radians(b_lat - a_lat))


def ko_key(s: str) -> str:
    return re.sub(r"[\s·()\[\]\-.,（）]", "", s or "")


class Names:
    """정류장 이름 표 × 3언어와 외국어 검색. 서버가 켜질 때 한 번 만든다 (shared)."""

    def __init__(self, stop_names):
        self.stop_names = sorted(set(stop_names))
        self.table = {lang: {n: translate(n, lang) for n in self.stop_names} for lang in LANGS}
        self.by_k: dict[str, list[str]] = {}  # 방향 뺀 이름 → 정류장 이름들
        for n in self.stop_names:
            self.by_k.setdefault(self.table["en"][n]["k"], []).append(n)
        D = load()
        # 장소: 손 목록(사전) 먼저, 관광정보 목록 (한국어 이름이 같으면 손 목록)
        seen, self.places = set(), []
        for p in D["places"] + D["tour"]:
            if ko_key(p["ko"]) in seen or p.get("lat") is None:
                continue
            seen.add(ko_key(p["ko"]))
            self.places.append(p)
        self.place_by_ko = {p["ko"]: p for p in self.places}
        self.v = version()
        # 검색 색인 (정규화한 이름 → 항목): 장소는 en(+로마자)·zh·ja, 정류장은 언어별 t (+en은 로마자)
        # (script, 정규화한 이름, 원래 이름, 무게, 항목) — 덧이름(aka)·로마자는 조금 낮게
        self.place_keys = []
        for p in self.places:
            aka = p.get("aka") or {}
            ks = [("en", p.get("en"), 1.0)] + [("en", x, 0.97) for x in aka.get("en", [])] + [("en", romanize(p["ko"]), 0.97)]
            for lang in ("zh", "ja"):
                ks += [("han", p.get(lang), 1.0)] + [("han", x, 0.97) for x in aka.get(lang, [])]
            self.place_keys += [(sc, norm_latin(x) if sc == "en" else norm_han(x), x, w, p) for sc, x, w in ks if x]
        self.stop_keys = []
        for k, full in self.by_k.items():
            n = full[0]
            ks = [("en", self.table["en"][n]["t"], 1.0), ("en", romanize(k), 0.97)]
            ks += [("han", self.table[lang][n]["t"], 1.0) for lang in ("zh", "ja")]
            self.stop_keys += [(sc, norm_latin(x) if sc == "en" else norm_han(x), x, w, k) for sc, x, w in ks if x]
        self.place_keys = [x for x in self.place_keys if len(x[1]) >= 2]
        self.stop_keys = [x for x in self.stop_keys if len(x[1]) >= 2]

    def names_of(self, ko: str) -> dict:
        """{en: {t,k,d}, zh: ..., ja: ...} — 정류장 표에 있으면 그것, 장소 목록에 있으면 그 이름, 아니면 규칙."""
        out = {}
        place = self.place_by_ko.get(ko)
        for lang in LANGS:
            if ko in self.table[lang]:
                out[lang] = self.table[lang][ko]
            elif place and place.get(lang):
                out[lang] = {"t": place[lang], "k": ko, "d": None}
            else:
                out[lang] = translate(ko, lang)
        return out

    def export(self, lang: str) -> dict:
        """/api/names: {한국어 정류장 이름: [t, k, d]}."""
        return {n: [r["t"], r["k"], r["d"]] for n, r in self.table[lang].items()}

    @staticmethod
    def _best(q: str, nq: str, keys, cut: float = 0.8) -> dict:
        best: dict = {}
        for sc, key, raw, w, item in keys:
            s = score(nq, key)
            if sc == "en" and s < 0.88:
                s = max(s, words_score(q, raw))
            s *= w
            if s >= cut * w and s >= 0.78:
                i = id(item) if isinstance(item, dict) else item
                if s > best.get(i, (0, None))[0]:
                    best[i] = (s, item)
        return best

    def search(self, q: str, script: str, limit: int = 5) -> dict:
        """외국어 검색어 → {"places": [(점수, 장소)], "stops": [(점수, 방향 뺀 한국어 정류장 이름)]}. script: en | zh | ja."""
        sc = "en" if script == "en" else "han"
        nq = norm_latin(q) if sc == "en" else norm_han(q)
        if len(nq) < 2:
            return {"places": [], "stops": []}
        kind_rank = {"airport": 0, "port": 0, "terminal": 0, "public": 1, "hospital": 1, "school": 1, "market": 1}
        pl = self._best(q, nq, [x for x in self.place_keys if x[0] == sc]).values()
        pl = sorted(pl, key=lambda t: (-t[0], kind_rank.get(t[1]["kind"], 2), len(t[1]["ko"])))
        st = self._best(q, nq, [x for x in self.stop_keys if x[0] == sc]).values()
        st = sorted(st, key=lambda t: (-t[0], len(t[1])))
        return {"places": pl[:limit], "stops": st[:limit]}


_SHARED: dict = {}


def shared(stop_names=None) -> "Names":
    """서버 하나에 하나 (BusDB 복사본끼리 함께 씀)."""
    if "n" not in _SHARED:
        _SHARED["n"] = Names(stop_names or [])
    return _SHARED["n"]


def script_of(q: str, ui: str | None = None) -> str:
    """검색어 글자 → ko | ja | zh | en (FR-31)."""
    if HANGUL.search(q or ""):
        return "ko"
    if re.search(r"[぀-ゟ゠-ヿ]", q or ""):
        return "ja"
    if re.search(r"[㐀-䶿一-鿿]", q or ""):
        return "ja" if ui == "ja" else "zh"
    return "en"
