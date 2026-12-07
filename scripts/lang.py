"""질문 언어 판정과 답 언어 확인 (DESIGN_v2.1.1.md 3-1, 3-3). 코드만, LLM 없이.

- detect(text, hint): 질문이 어느 언어인지. 화면 언어(ko·en·zh·ja)와 LLM에 알릴 언어 이름을 준다.
- answer_ok(answer, target): 답이 목표 언어로 나왔는지 (한국어로 흘렀는지만 본다).

외국어 문장 안의 한국어 고유명사("How do I get to 성산일출봉?")에 끌려가지 않도록 글자 수가 아니라 낱말 수로 겨룬다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

UI = ("ko", "en", "zh", "ja")
KANA = re.compile(r"[぀-ゟ゠-ヿㇰ-ㇿｦ-ﾟ]")
HANGUL = re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]")
HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ]")
LATIN_EXT = re.compile(r"[À-ÖØ-öø-ɏḀ-ỿ]")  # é·ñ·ư 같은 글자 → 영어가 아님
OTHER = re.compile(r"[Ͱ-ϿЀ-ӿ֐-׿؀-ۿऀ-ॿ฀-๿က-႟]")

SAME = "질문과 같은 언어"
NAMES = {"ko": "한국어", "en": "English", "zh": "中文(질문과 같은 간체·번체)", "ja": "日本語"}
# 답 언어 확인에서 빼는 것: 괄호 안 글(한국어 원문 병기)과 근거 줄
PAREN = re.compile(r"\([^()]*\)|（[^（）]*）|\[[^\[\]]*\]")
SOURCE_LINE = re.compile(r"^\s*[*_>\-]*\s*(?:근거|출처|sources?|references?|来源|來源|依据|出典|根拠|参照)\s*[:：]", re.I)


def _norm_hint(hint: str | None) -> str | None:
    h = (hint or "").strip().lower()[:2]
    return h if h in UI else None


def detect(text: str, hint: str | None = None) -> dict:
    """{"lang": 화면 언어 ko|en|zh|ja, "name": LLM에 알릴 언어 이름, "exact": 화면 언어와 답 언어가 같은지}."""
    hint = _norm_hint(hint)
    text = text or ""
    if KANA.search(text):
        return {"lang": "ja", "name": NAMES["ja"], "exact": True}
    words = text.split()
    score = {
        "ko": sum(1 for w in words if HANGUL.search(w)),
        "en": sum(1 for w in words if len(LATIN.findall(w)) >= 2),
        "zh": len(HAN.findall(text)) / 2,
        "other": sum(1 for w in words if OTHER.search(w)),
    }
    best = max(score.values())
    if best == 0:  # 글자가 없는 질문("365", "?")
        lang = hint or "ko"
        return {"lang": lang, "name": NAMES[lang], "exact": True}
    tied = [k for k in ("ko", "en", "zh", "other") if score[k] == best]
    lang = hint if hint in tied else tied[0]
    if lang == "other":  # 키릴·태국·아랍 문자 등: 화면은 English, 답은 질문과 같은 언어
        return {"lang": "en", "name": SAME, "exact": False}
    if lang == "en" and LATIN_EXT.search(text):  # 베트남어·프랑스어 등
        return {"lang": "en", "name": SAME + "(라틴 문자)", "exact": False}
    return {"lang": lang, "name": NAMES[lang], "exact": True}


def memo(det: dict) -> str:
    """한국어가 아닌 질문 뒤에 붙이는 메모 (3-2). 한국어 질문이면 빈 글."""
    if det["lang"] == "ko" and det["exact"]:
        return ""
    n = det["name"]
    return (f"\n\n[답할 언어] {n} — 답 전체(근거 줄 포함)를 {n}로 쓴다. 정류장·노선·장소 이름은 처음 나올 때"
            " 한국어 원문을 괄호에 함께 적는다. 도구 인자는 계속 한국어 정식 이름.")


def hangul_share(answer: str) -> float:
    """괄호 안 글과 근거 줄을 뺀 나머지 글자 중 한글의 비율."""
    lines = [ln for ln in (answer or "").splitlines() if not SOURCE_LINE.match(ln)]
    body = "\n".join(lines)
    for _ in range(3):  # 겹친 괄호
        body = PAREN.sub(" ", body)
    ko = len(HANGUL.findall(body))
    total = ko + len(LATIN.findall(body)) + len(HAN.findall(body)) + len(KANA.findall(body)) + len(OTHER.findall(body))
    return ko / total if total else 0.0


def answer_ok(answer: str, det: dict) -> bool:
    """목표가 한국어가 아닌데 답의 절반 넘게 한글이면 False (3-3)."""
    if det["lang"] == "ko" and det["exact"]:
        return True
    return hangul_share(answer) <= 0.5


def retry_memo(det: dict) -> str:
    return f"[메모] 답이 한국어로 나왔습니다. 같은 내용을 {det['name']}로 다시 쓰세요. 도구는 다시 부르지 마세요."


STOP = {"ko": "(도구 호출이 너무 많아 멈춤)", "en": "(Stopped: too many tool calls)",
        "zh": "（工具调用过多，已停止）", "ja": "（ツール呼び出しが多すぎるため停止しました）"}


I18N_FILE = Path(__file__).resolve().parent.parent / "web" / "i18n.json"


def i18n_js() -> str:
    """index.html의 {{I18N}} 자리에 넣을 화면 글 사전 (3-6). '</'가 스크립트를 끝내지 않게 바꾼다."""
    d = json.loads(I18N_FILE.read_text(encoding="utf-8"))
    d.pop("_about", None)
    return json.dumps(d, ensure_ascii=False).replace("</", "<\\/")
