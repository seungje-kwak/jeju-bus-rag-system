"""공개용 서버 시험 (Gemini·카카오·Supabase를 부르지 않음).

실행: python -m pytest tests -q   (requirements.txt + pytest + httpx 필요)
"""

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
for k in ("GEMINI_API_KEY", "KAKAO_REST_API_KEY", "KAKAO_JAVASCRIPT_KEY"):
    os.environ[k] = "test"
os.environ.update(SUPABASE_URL="", SUPABASE_SECRET_KEY="", SURVEY_SALT="s", GEMINI_PAID="0")

from fastapi.testclient import TestClient  # noqa: E402

import agent as A  # noqa: E402
import server as S  # noqa: E402
from storage import Store  # noqa: E402

SEEN = []
REAL_ASK = A.Agent.ask


def fake_ask(self, q, lang_hint=None, when=None):  # v2.2.2: 화면에서 정한 시각(when)도 받는다
    SEEN.append({"q": q, "history": [(h.role, h.parts[0].text) for h in self.history], "location": self.location, "hint": lang_hint,
                 "when": when})
    self.when = when
    self._context()  # 실제처럼 기준 시각·위치를 DB 사본에 적음
    if q == "느린 질문":
        time.sleep(0.5)
    if q == "터지는 질문":
        raise RuntimeError("비밀 내용")
    assert self.db.location == self.location  # 다른 질문의 위치와 섞이지 않아야 함
    return {"answer": f"답: {q}", "now": "2026-12-03 10:00", "sec": 0.1, "usage": {"llm_calls": 1, "cost_usd": 0.0}, "turn": 1,
            "model": "m", "guard_rejected": None, "map": [], "ts": "t",
            "tool_calls": [{"tool": "nearby_stations", "args": {"lat": 33.46911, "lon": 126.54739}},
                           {"tool": "plan_trip", "args": {"origin": "33.46911,126.54739", "destination": "공항"}}]}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(A.Agent, "ask", fake_ask)
    monkeypatch.setattr(S, "PER_MIN", 100)
    S.HITS.clear()
    S.TOTAL.clear()
    SEEN.clear()
    with TestClient(S.app) as c:
        S.STATE["store"] = Store("", "", tmp_path / "survey.jsonl")
        c.survey = tmp_path / "survey.jsonl"
        yield c


def rows(c):
    return [json.loads(x) for x in c.survey.read_text(encoding="utf-8").splitlines()] if c.survey.exists() else []


def test_page_and_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "const PUBLIC = true" in r.text and not any(k in r.text for k in ("{{KAKAO", "{{PUBLIC", "{{REALTIME", "{{I18N"))
    assert 'id="consent"' not in r.text and "저장됩니다" in r.text  # 동의 체크 없이 안내만
    assert r.headers["x-frame-options"] == "DENY"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404
    assert client.get("/api/config").json() == {"gemini_paid": False, "contact": ""}


def test_every_question_is_saved(client):
    """2026-12-04부터 동의 확인 없이 모든 질문을 저장한다 (화면에는 안내만). 예전 화면이 보내는 consent 값은 무시."""
    d = client.post("/api/chat", json={"session": "a", "message": "안녕"}).json()
    assert d["answer"] == "답: 안녕" and d["answer_id"] == rows(client)[0]["id"]
    d = client.post("/api/chat", json={"session": "a", "message": "또", "consent": False}).json()
    assert d["answer_id"] is not None and len(rows(client)) == 2


def test_phone_and_email_are_masked(client):
    d = client.post("/api/chat", json={"session": "a", "message": "010-1234-5678 a.b@x.co.kr 365번 07:30"}).json()
    row = rows(client)[0]
    assert "5678" in d["answer"]  # 화면에 보이는 답은 그대로
    assert row["question"] == "[전화번호] [이메일] 365번 07:30" and "5678" not in row["answer"] and "x.co.kr" not in row["answer"]


def test_saves_without_coordinates(client):
    d = client.post("/api/chat", json={"session": "my-session", "message": "여기서 공항", "lat": 33.46911, "lon": 126.54739}).json()
    text = client.survey.read_text(encoding="utf-8")
    row = rows(client)[0]
    assert d["answer_id"] == row["id"] and row["has_location"] is True
    assert "33.469" not in text and "126.547" not in text and "my-session" not in text and "testclient" not in text


def test_saved_usage_has_revision(client, monkeypatch):
    """v2.1: E3 질문을 코드 버전별로 나누도록 Cloud Run 리비전을 함께 저장 (DESIGN_v2.1.md C3)."""
    monkeypatch.setenv("K_REVISION", "jeju-bus-00009-abc")
    client.post("/api/chat", json={"session": "a", "message": "질문"})
    assert rows(client)[0]["usage"]["revision"] == "jeju-bus-00009-abc"


def test_feedback(client):
    i = client.post("/api/chat", json={"session": "a", "message": "질문"}).json()["answer_id"]
    assert client.post("/api/feedback", json={"id": i, "rating": "bad", "comment": "틀림"}).json() == {"ok": True}
    client.post("/api/feedback", json={"id": i, "rating": "good"})
    assert [r["rating"] for r in rows(client) if r["kind"] == "feedback"] == ["bad"]  # 하나만
    assert client.post("/api/feedback", json={"id": "0" * 32, "rating": "bad"}).status_code == 400
    assert client.post("/api/feedback", json={"id": i, "rating": "maybe"}).status_code == 400


def test_history_is_rebuilt(client):
    client.post("/api/chat", json={"message": "그럼 막차는?", "history": [{"q": "365번 첫차", "a": "06:00"}]})
    assert SEEN[-1]["history"] == [("user", "365번 첫차"), ("model", "06:00")]


def test_bad_requests(client):
    assert client.post("/api/chat", json={"message": ""}).status_code == 400
    assert client.post("/api/chat", json={"message": "  "}).status_code == 400
    assert client.post("/api/chat", json={"message": "x" * 501}).status_code == 400
    assert client.post("/api/chat", json={"message": "x", "history": [{"q": "a", "a": "b"}] * 5}).status_code == 400
    assert client.post("/api/chat", content=b"{" + b" " * 50000).status_code == 413
    assert client.post("/api/chat", content=iter([b'{"message":"x"}'])).status_code == 413  # 길이를 알 수 없는 요청


def test_error_hides_detail(client):
    r = client.post("/api/chat", json={"message": "터지는 질문"})
    assert r.status_code == 500 and "비밀" not in r.text
    assert client.post("/api/chat", json={"message": "다음 질문"}).status_code == 200  # 자리(SLOTS)를 돌려줌


def test_out_of_jeju_location_is_ignored(client):
    client.post("/api/chat", json={"message": "여기", "lat": 37.5, "lon": 127.0})
    assert SEEN[-1]["location"] is None


def test_limits(client, monkeypatch):
    monkeypatch.setattr(S, "PER_MIN", 2)
    codes = [client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "9.9.9.9, 1.1.1.1"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    # 앞쪽 값을 지어내도 같은 사람(맨 뒤 주소)이면 막힘, 다른 사람은 됨
    assert client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "8.8.8.8, 1.1.1.1"}).status_code == 429
    assert client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "2.2.2.2"}).status_code == 200
    monkeypatch.setattr(S, "DAILY_CAP", 3)
    assert client.post("/api/chat", json={"message": "q"}, headers={"x-forwarded-for": "3.3.3.3"}).status_code == 429


def test_durable_quota(client, monkeypatch):
    monkeypatch.setattr(S.STATE["store"], "take_quota", lambda cap: False)
    assert client.post("/api/chat", json={"message": "q"}).status_code == 429
    monkeypatch.setattr(S.STATE["store"], "take_quota", lambda cap: None)  # 확인할 수 없으면 메모리 한도만
    assert client.post("/api/chat", json={"message": "q"}).status_code == 200


def test_parallel_questions_do_not_mix(client):
    out = {}

    def one(i):
        out[i] = client.post("/api/chat", json={"message": "느린 질문", "lat": 33.4 + i / 100, "lon": 126.5}).status_code
    t0 = time.time()
    ts = [threading.Thread(target=one, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(out.values()) == {200}
    assert time.time() - t0 < 2.0  # 하나씩 처리하면 3초
    assert sorted(x["location"][0] for x in SEEN) == sorted(33.4 + i / 100 for i in range(6))


def test_store_needs_both_settings():
    with pytest.raises(RuntimeError):
        Store("https://x.supabase.co", "")


def test_supabase_calls(monkeypatch):
    import storage
    sent = []

    class R:
        def __init__(self, code, body=None):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    reply = {"v": R(201)}
    monkeypatch.setattr(storage.requests, "post", lambda url, json, headers, timeout: (sent.append((url, json, headers)), reply["v"])[1])
    st = Store("https://x.supabase.co/", "sb_secret_abc")
    assert st.save_qa({"id": "1"}) and sent[-1][0] == "https://x.supabase.co/rest/v1/qa" and "Authorization" not in sent[-1][2]
    reply["v"] = R(409, {"code": "23505"})
    assert st.save_feedback("1", "good", "") == "dup"
    reply["v"] = R(409, {"code": "23503"})
    assert st.save_feedback("1", "good", "") == "missing"
    reply["v"] = R(200, False)
    assert st.take_quota(10) is False
    reply["v"] = R(500, {})
    assert st.take_quota(10) is None and st.save_qa({"id": "1"}) is False
    assert "Authorization" in (Store("https://x.supabase.co", "eyJold").save_qa({"id": "1"}), sent[-1][2])[1]


def test_real_agent_with_fake_gemini(client, monkeypatch):
    """지금 시스템의 Agent.ask를 그대로 (Gemini만 가짜): 도구가 질문용 DB 사본으로 돌고, 15초 제한이 붙고, 실행 기록을 남기지 않음."""
    from types import SimpleNamespace

    from google.genai import types as T

    calls = []
    usage = SimpleNamespace(prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0)

    def generate_content(model, contents, config):
        calls.append((list(contents), config))
        if len(calls) == 1:  # 처음에는 도구를 부름
            fc = T.FunctionCall(name="find_stations", args={"name": "제주대학교"})
            return SimpleNamespace(usage_metadata=usage, function_calls=[fc], text=None,
                                   candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(function_call=fc)]))])
        return SimpleNamespace(usage_metadata=usage, function_calls=None, text="정류장을 찾았습니다.",
                               candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(text="정류장을 찾았습니다.")]))])

    monkeypatch.setattr(A.Agent, "ask", REAL_ASK)
    monkeypatch.setattr("google.genai.Client", lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    d = client.post("/api/chat", json={"message": "제주대 정류장", "history": [{"q": "안녕", "a": "네"}]}).json()
    assert d["answer"] == "정류장을 찾았습니다." and d["tools"] == [{"tool": "find_stations"}]
    assert d["map"][0]["result"] and "error" not in json.dumps(d["map"][0]["result"], ensure_ascii=False)[:20]
    assert calls[0][0][0].parts[0].text == "안녕" and calls[0][1].http_options.timeout == 15_000
    assert A.LOG == Path(os.devnull)


def test_unwritable_disk_still_answers(client, tmp_path):
    (tmp_path / "f").write_text("")
    S.STATE["store"] = Store("", "", tmp_path / "f" / "survey.jsonl")  # 파일 아래 폴더라 쓸 수 없음
    d = client.post("/api/chat", json={"message": "질문"})
    assert d.status_code == 200 and d.json()["answer_id"] is None


def _fake_gemini(monkeypatch, down: set):
    """down에 든 모델은 503(붐빔), 나머지는 바로 답하는 가짜 Gemini. 부른 모델 이름을 차례로 돌려준다."""
    from types import SimpleNamespace

    from google.genai import errors
    from google.genai import types as T

    called = []
    usage = SimpleNamespace(prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0)

    def generate_content(model, contents, config):
        called.append(model)
        if model in down:
            raise errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
        return SimpleNamespace(usage_metadata=usage, function_calls=None, text="안녕하세요.",
                               candidates=[SimpleNamespace(content=T.Content(role="model", parts=[T.Part(text="안녕하세요.")]))])

    monkeypatch.setattr(A.Agent, "ask", REAL_ASK)
    monkeypatch.setattr("google.genai.Client", lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr(S.WebAgent, "primary_down_until", 0.0)
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    return called


def test_fallback_model_when_primary_is_busy(client, monkeypatch):
    """2026-12-08: 기본 모델이 503만 돌려주어 모든 질문이 실패했다. 예비 모델로 바로 넘어가 답하고, 잠시 동안은 새 질문도 예비 모델로."""
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "spare-model")
    called = _fake_gemini(monkeypatch, down={"main-model"})
    r = client.post("/api/chat", json={"message": "안녕"})
    d = r.json()
    assert r.status_code == 200 and d["answer"] == "안녕하세요."
    assert called == ["main-model", "spare-model"]  # 기다리지 않고 바로 넘어감
    assert d["usage"]["fallback_from"] == "main-model" and rows(client)[-1]["model"] == "spare-model"
    called.clear()
    assert client.post("/api/chat", json={"message": "또"}).status_code == 200
    assert called == ["spare-model"]  # 쉬는 동안은 기본 모델을 다시 부르지 않음
    S.WebAgent.primary_down_until = 0.0  # 쉬는 시간이 끝나면 다시 기본 모델부터
    called.clear()
    d = client.post("/api/chat", json={"message": "또또"}).json()
    assert called == ["main-model", "spare-model"] and d["answer"] == "안녕하세요."


def test_primary_model_used_when_healthy(client, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "spare-model")
    called = _fake_gemini(monkeypatch, down=set())
    d = client.post("/api/chat", json={"message": "안녕"}).json()
    assert called == ["main-model"] and "fallback_from" not in d["usage"] and rows(client)[-1]["model"] == "main-model"


def test_both_models_down_fails_cleanly(client, monkeypatch, capsys):
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "spare-model")
    called = _fake_gemini(monkeypatch, down={"main-model", "spare-model"})
    r = client.post("/api/chat", json={"message": "안녕"})
    assert r.status_code == 500 and r.json()["code"] == "failed"
    assert called == ["main-model"] + ["spare-model"] * 4  # 넘어간 뒤 1·2·4초 간격으로 세 번 더
    assert "ServerError 503 UNAVAILABLE" in capsys.readouterr().out  # 서버 기록에 상태 번호가 남음


def test_fallback_can_be_turned_off(client, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "main-model")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "")
    called = _fake_gemini(monkeypatch, down={"main-model"})
    assert client.post("/api/chat", json={"message": "안녕"}).status_code == 500
    assert called == ["main-model"] * 4
