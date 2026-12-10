"""v2.1.1 시험: 질문 언어 판정, 답 언어 가드, 구조화된 경로·요금 값, 화면 사전 (DESIGN_v2.1.1.md 4장).

Gemini·카카오·Supabase를 부르지 않는다 (Gemini는 가짜).
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent as A  # noqa: E402
import lang as LG  # noqa: E402
import server as S  # noqa: E402
from test_server import REAL_ASK, SEEN, client, rows  # noqa: E402,F401 — client는 pytest 준비물


# ---------- 3-1 언어 판정 ----------

@pytest.mark.parametrize("q,hint,lang,exact", [
    ("How do I get to 성산일출봉?", None, "en", True),        # 한국어 고유명사에 끌려가지 않음
    ("Bus from Jeju airport to 중문", None, "en", True),
    ("성산일출봉 가는 버스 알려줘", None, "ko", True),
    ("제주공항에서 Seongsan 가는 법", None, "ko", True),
    ("bus 365 첫차", None, "ko", True),                       # 같으면 화면 언어, 없으면 한국어
    ("bus 365 첫차", "en", "en", True),
    ("我想从济州机场去城山日出峰", None, "zh", True),
    ("臺灣人想去機場", None, "zh", True),                      # 번체도 zh
    ("空港から城山日出峰まで", None, "ja", True),
    ("済州空港 バス", None, "ja", True),                       # 가나가 있으면 일본어
    ("365", None, "ko", True), ("365", "ja", "ja", True), ("?", "zh", "zh", True), ("365", "xx", "ko", True),
    ("Làm sao đi từ sân bay đến Seongsan?", None, "en", False),  # 베트남어: 화면 en, 답은 그 언어
    ("Comment aller à l'aéroport ?", None, "en", False),
    ("Как доехать до аэропорта?", None, "en", False),
    ("ไปสนามบินยังไง", None, "en", False),
])
def test_detect(q, hint, lang, exact):
    d = LG.detect(q, hint)
    assert (d["lang"], d["exact"]) == (lang, exact)
    if not exact:
        assert d["name"].startswith(LG.SAME)


def test_memo_only_for_foreign_questions():
    assert LG.memo(LG.detect("공항 가는 법")) == ""
    m = LG.memo(LG.detect("How do I get to the airport?"))
    assert "[답할 언어] English" in m and "한국어 원문" in m and "도구 인자는 계속 한국어" in m
    assert "질문과 같은 언어(라틴 문자)로" in LG.memo(LG.detect("Đi sân bay thế nào?"))
    assert "[답할 언어]" in A.SYSTEM.splitlines()[0]


@pytest.mark.parametrize("answer,ok", [
    ("Take bus 600 (600번) from Jeju International Airport (제주국제공항) at 17:20.\n근거: plan_trip 결과", True),
    ("Bus 365 (365번) leaves Jeju National University Hospital (제주대학교병원) at 07:30.", True),
    ("제주국제공항에서 600번을 17:20에 타세요.\nSources: plan_trip", False),
    ("Take 365번 at 07:30 from 제주대학교병원 정류장 방면.", False),  # 이름을 괄호 없이 한국어로만
    ("", True), ("17:20 → 18:15", True),
])
def test_answer_ok(answer, ok):
    assert LG.answer_ok(answer, LG.detect("How do I get there?")) is ok


def test_korean_target_is_never_retried():
    assert LG.answer_ok("Take bus 600.", LG.detect("공항 가는 법"))


def test_stop_text_in_each_language():
    assert set(LG.STOP) == set(LG.UI) and LG.STOP["ko"] == "(도구 호출이 너무 많아 멈춤)"


# ---------- 3-3 답 언어 가드 (지금 Agent.ask 그대로, Gemini만 가짜) ----------

def fake_gemini(monkeypatch, texts):
    from google.genai import types as T

    calls = []
    usage = SimpleNamespace(prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0)

    def generate_content(model, contents, config):
        calls.append(list(contents))
        if len(calls) == 1:  # 처음에는 도구를 부름
            fc = T.FunctionCall(name="find_stations", args={"name": "제주대학교"})
            return SimpleNamespace(usage_metadata=usage, function_calls=[fc], text=None,
                                   candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(function_call=fc)]))])
        t = texts[len(calls) - 2]
        return SimpleNamespace(usage_metadata=usage, function_calls=None, text=t,
                               candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(text=t)]))])

    monkeypatch.setattr(A.Agent, "ask", REAL_ASK)
    monkeypatch.setattr("google.genai.Client", lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    return calls


def first_user_text(contents):
    return next(c.parts[0].text for c in contents if c.role == "user" and c.parts[0].text)


def test_english_question_gets_memo_and_rewrite(client, monkeypatch):
    calls = fake_gemini(monkeypatch, ["정류장을 찾았습니다.", "I found the stop: Jeju National University (제주대학교)."])
    d = client.post("/api/chat", json={"message": "Where is the bus stop for Jeju National University?"}).json()
    assert d["answer"].startswith("I found the stop") and d["lang"] == "en" and len(calls) == 3
    assert "[답할 언어] English" in first_user_text(calls[0])
    assert calls[2][-1].parts[0].text.startswith("[메모] 답이 한국어로 나왔습니다") and "English로" in calls[2][-1].parts[0].text
    u = rows(client)[0]["usage"]
    assert u["lang"] == "en" and u["lang_retry"] is True and u["llm_calls"] == 3


def test_korean_question_unchanged(client, monkeypatch):
    calls = fake_gemini(monkeypatch, ["정류장을 찾았습니다."])
    d = client.post("/api/chat", json={"message": "제주대 정류장 어디야?", "lang_hint": "en"}).json()
    assert d["answer"] == "정류장을 찾았습니다." and d["lang"] == "ko" and len(calls) == 2
    assert first_user_text(calls[0]) == "제주대 정류장 어디야?"  # 한국어 질문에는 메모가 붙지 않음
    u = rows(client)[0]["usage"]
    assert u["lang"] == "ko" and u["lang_retry"] is False


def test_rewrite_still_korean_keeps_first_answer(client, monkeypatch):
    calls = fake_gemini(monkeypatch, ["정류장을 찾았습니다.", "다시 써도 한국어입니다."])
    d = client.post("/api/chat", json={"message": "Where is the stop?"}).json()
    assert d["answer"] == "정류장을 찾았습니다." and len(calls) == 3 and rows(client)[0]["usage"]["lang_retry"] is True


def test_rewrite_memo_not_left_in_history(client, monkeypatch):
    fake_gemini(monkeypatch, ["정류장을 찾았습니다.", "Found it (제주대학교)."])
    db = S.request_db()
    try:
        ag = S.make_agent(db, None, [])
        rec = ag.ask("Where is the stop?")
    finally:
        db.con.close()
    texts = [p.text for h in ag.history for p in h.parts if p.text]
    assert rec["lang_retry"] and rec["answer"] == "Found it (제주대학교)."
    assert texts[-1] == "Found it (제주대학교)." and not any("[메모] 답이 한국어로" in t for t in texts)
    assert "정류장을 찾았습니다." not in texts


def test_lang_hint_reaches_agent(client):
    client.post("/api/chat", json={"message": "365", "lang_hint": "ja"})
    assert SEEN[-1]["hint"] == "ja"


# ---------- 3-4·3-5 경로 카드와 요금 줄의 구조화된 값 ----------

import json  # noqa: E402
import re  # noqa: E402
from datetime import datetime  # noqa: E402

import busdb  # noqa: E402
import fares as F  # noqa: E402


@pytest.fixture(scope="module")
def db():
    return busdb.BusDB(now=datetime(2026, 12, 1, 14, 0))


def won_text(v):
    """_card_won 값 → v2.1 한국어 요금 글 (같은 숫자인지 맞춰 보려고)."""
    return F.won(None if v is None else (v, v) if isinstance(v, int) else tuple(v))


@pytest.mark.parametrize("a,b", [("제주대학교병원", "제주국제공항"), ("함덕해수욕장", "중문")])
def test_legs_match_korean_steps(db, a, b):
    r = db.plan_trip(a, b)
    assert r["options"]
    for o in r["options"]:
        legs = o["_legs"]
        assert len(legs) == len(o["steps"])  # 한국어 단계와 하나씩 맞음
        buses = [g for g in legs if g["kind"] == "bus"]
        assert [g["route"] for g in buses] == o["routes"]
        assert buses[0]["board_time"] <= buses[-1]["alight_time"] and buses[-1]["alight_time"] <= o["arrive_at"]
        for g, s in zip(legs, o["steps"]):
            if g["kind"] == "bus":  # 같은 정류장·시각·정류장 수를 말함
                assert s.startswith(f"{g['route']}번 탑승 {g['board']} {g['board_time']}")
                assert f"→ {g['alight']} {g['alight_time']}" in s and f"{g['stops']}개 정류장" in s
            else:
                assert f"{g['min']}분({g['m']}m)" in s
        f = o["fare"]
        assert {k: won_text(v) for k, v in f["_card_won"].items()} == f["card"]  # 숫자 = 한국어 요금 글
        if o["transfers"]:
            assert [x["code"] for x in f["_transfers"]] and len(f["_transfers"]) == len(f["transfer_discount"])
            for x, txt in zip(f["_transfers"], f["transfer_discount"]):
                assert (x["code"] in ("ok", "pair")) == ("할인됨" in txt)


def test_private_values_do_not_reach_llm(db):
    r = A.strip_private(db.plan_trip("함덕해수욕장", "중문"))
    s = json.dumps(r, ensure_ascii=False, default=str)
    assert "_legs" not in s and "_card_won" not in s and "_transfers" not in s and len(s) < A.RESULT_CHARS


@pytest.mark.parametrize("rides,pay,code", [
    ([("303", 600, 630), ("182", 643, 700)], F.CARD, "ok"),
    ([("303", 600, 630), ("182", 700, 720)], F.CARD, "over_40"),
    ([("365", 600, 630), ("365", 640, 700)], F.CARD, "same_route"),
    ([("101", 600, 630), ("600", 640, 700)], F.CARD, "pair"),
    ([("303", 600, 630), ("182", 643, 700)], F.CASH, "cash"),
    ([("201", 600, 630), ("201-1", 640, 700)], F.CARD, None),  # 읍면지선 주 번호 같음 → same_main (아니면 ok)
])
def test_transfer_codes(rides, pay, code):
    rs = [{"route": r, "board_time": b, "alight_time": a} for r, b, a in rides]
    got = F.journey_fare(rs, "일반", pay)["transfers"][0]["code"]
    if code is None:
        assert got == ("same_main" if F.route_type("201") == F.route_type("201-1") == "읍면지선" else "ok")
    else:
        assert got == code


def test_third_transfer_code():
    rs = [{"route": r, "board_time": 600 + 30 * k, "alight_time": 620 + 30 * k} for k, r in enumerate(["303", "182", "301", "302"])]
    assert [x["code"] for x in F.journey_fare(rs)["transfers"]][-1] == "max_transfers"


# ---------- 3-6 화면 글 사전, 3-7 오류 코드 ----------

I18N = json.loads((ROOT / "web" / "i18n.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
SLOTS = re.compile(r"\{(\w+)\}")


def test_dictionary_has_same_keys_and_slots():
    ko = I18N["ko"]
    for lang in ("en", "zh", "ja"):
        d = I18N[lang]
        assert set(d) == set(ko), lang
        for k, v in ko.items():
            if isinstance(v, str):
                assert set(SLOTS.findall(d[k])) == set(SLOTS.findall(v)), (lang, k)
            else:
                assert len(d[k]) == len(v), (lang, k)


def test_page_keys_exist_in_dictionary():
    used = set(re.findall(r'data-i18n(?:-ph|-title)?="(\w+)"', PAGE)) | set(re.findall(r'\bt\("(\w+)"\s*[,)]', PAGE))
    assert used and not used - set(I18N["ko"])
    dynamic = ({"leg_" + k for k in ("walk_access", "walk_transfer", "walk_egress", "bus")}
               | {"tr_" + c for c in ("ok", "pair", "same_route", "same_main", "over_40", "max_transfers", "cash", "unknown_fare")}
               | {"err_" + c for c in S.ERRORS} | {"how_map", "how_gps"})
    assert not dynamic - set(I18N["ko"])


def test_korean_dictionary_keeps_v21_wording():
    ko = I18N["ko"]
    assert ko["map_board"].format(route="600", time="17:20") == "600번 17:20 탑승"
    assert ko["card_head"].format(leave="17:17", arrive="18:27", min=70, tr=ko["no_transfer"]) == "17:17 출발 → 18:27 도착 · 70분 · 환승 없음"
    assert {k[4:]: ko[k] for k in ko if k.startswith("err_") and k != "err_prefix"} == S.ERRORS
    assert I18N["en"]["money"].format(n="4,500") == "₩4,500" and I18N["ja"]["money"].format(n="4,500") == "4,500ウォン"


def test_page_gets_dictionary(client):
    html = client.get("/").text
    assert "{{I18N" not in html and '"en": {' in html and "Bus RAG System" in html  # v2.4.2: 제목을 '버스 RAG 시스템'으로
    m = re.search(r"const I18N = (\{.*?\});\s*// 서버가 채움", html, re.S)
    assert json.loads(m.group(1))["ja"]["send"] == "送信"  # '<\/'는 JSON에서도 '</'로 읽힘


def test_error_codes(client, monkeypatch):
    d = client.post("/api/chat", json={"message": "  "})
    assert d.status_code == 400 and d.json()["code"] == "empty" and d.json()["error"] == "질문이 비었습니다"
    assert client.post("/api/chat", json={"message": 3}).json()["code"] == "bad_request"
    monkeypatch.setattr(S, "PER_MIN", 1)
    client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "7.7.7.7"})
    assert client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "7.7.7.7"}).json()["code"] == "too_fast"
    monkeypatch.setattr(S, "PER_MIN", 100)
    monkeypatch.setattr(S, "PER_DAY", 0)
    d = client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "6.6.6.6"}).json()
    assert d["code"] == "per_person" and d["n"] == 0 and "0개" in d["error"]
    monkeypatch.setattr(S, "PER_DAY", 100)
    monkeypatch.setattr(S.STATE["store"], "take_quota", lambda cap: False)
    assert client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "5.5.5.5"}).json()["code"] == "daily_all"
    monkeypatch.undo()


def test_failed_answer_has_code(client):
    d = client.post("/api/chat", json={"message": "터지는 질문"})
    assert d.status_code == 500 and d.json()["code"] == "failed" and "비밀" not in d.text
