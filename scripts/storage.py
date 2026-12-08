"""공개 서비스의 저장: Supabase(Postgres)의 REST API로 질문·답·의견과 하루 사용량을 남긴다 (DESIGN_v2.md 10-10).
v2.2부터 질문 없이 쓴 길찾기·정류장 카드·주소 카드 사용도 events 표에 (좌표·주소 없이).

- 표와 권한은 supabase/schema.sql. 서버만 쓰는 비밀 키(SUPABASE_SECRET_KEY)로 접근하고, 브라우저는 Supabase에 직접 붙지 않는다.
- SUPABASE_URL이 없으면(내 컴퓨터에서 개발할 때) data/logs/survey.jsonl 파일에 남긴다.
- 저장에 실패해도 답은 그대로 보여준다 (저장 실패 → False).
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / "data" / "logs" / "survey.jsonl"
TIMEOUT = (4, 6)


class Store:
    def __init__(self, url: str | None = None, key: str | None = None, local: Path = LOCAL):
        self.url = (url if url is not None else os.getenv("SUPABASE_URL", "")).strip().rstrip("/")
        self.key = (key if key is not None else os.getenv("SUPABASE_SECRET_KEY", "")).strip()
        if bool(self.url) != bool(self.key):
            raise RuntimeError("SUPABASE_URL과 SUPABASE_SECRET_KEY는 함께 있어야 합니다")
        self.remote = bool(self.url)
        self.local = local
        self._lock = threading.Lock()
        self._local_ids: set[str] = set()
        self._local_rated: set[str] = set()

    def _post(self, path: str, body: dict) -> requests.Response:
        headers = {"apikey": self.key, "Content-Type": "application/json", "Prefer": "return=minimal"}
        if not self.key.startswith("sb_"):  # 예전 형식(JWT service_role 키)은 Authorization에도 넣어야 함
            headers["Authorization"] = f"Bearer {self.key}"
        return requests.post(f"{self.url}/rest/v1/{path}", json=body, headers=headers, timeout=TIMEOUT)

    def _append(self, row: dict) -> None:
        self.local.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.local.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def save_qa(self, row: dict) -> bool:
        if not self.remote:
            try:
                self._append({"kind": "qa", "created_at": datetime.now().isoformat(timespec="seconds"), **row})
            except OSError as e:  # 컨테이너처럼 쓸 수 없는 곳: 저장만 건너뛰고 답은 보여준다
                print(f"저장 실패: {type(e).__name__}", flush=True)
                return False
            self._local_ids.add(row["id"])
            return True
        try:
            r = self._post("qa", row)
        except requests.RequestException as e:
            print(f"저장 실패: {type(e).__name__}", flush=True)
            return False
        if r.status_code >= 300:
            print(f"저장 실패: HTTP {r.status_code}", flush=True)  # 본문에는 질문이 들어 있을 수 있어 찍지 않음
        return r.status_code < 300

    def save_event(self, row: dict) -> bool:
        """웹 사용 기록 한 줄 (v2.2 events 표: 길찾기·정류장 카드·주소 카드, tasks/prd-origin-dest-walk-v2.2.md 4-13).
        좌표·주소·검색어·IP는 부르는 쪽이 넣지 않는다. 실패해도 False만 돌려준다 (응답은 이미 나감)."""
        if not self.remote:
            try:
                self._append({"kind": "event", "created_at": datetime.now().isoformat(timespec="seconds"), "event": row["kind"],
                              **{k: v for k, v in row.items() if k != "kind"}})
            except OSError as e:
                print(f"사용 기록 저장 실패: {type(e).__name__}", flush=True)
                return False
            return True
        try:
            r = self._post("events", row)
        except requests.RequestException as e:
            print(f"사용 기록 저장 실패: {type(e).__name__}", flush=True)
            return False
        if r.status_code >= 300:
            print(f"사용 기록 저장 실패: HTTP {r.status_code}", flush=True)
        return r.status_code < 300

    def save_feedback(self, qa_id: str, rating: str, comment: str) -> str:
        """'ok' | 'missing'(그 답이 없음) | 'dup'(이미 의견을 냄) | 'error'"""
        row = {"qa_id": qa_id, "rating": rating, "comment": comment or None}
        if not self.remote:
            if qa_id not in self._local_ids:
                return "missing"
            if qa_id in self._local_rated:
                return "dup"
            self._local_rated.add(qa_id)
            self._append({"kind": "feedback", "created_at": datetime.now().isoformat(timespec="seconds"), **row})
            return "ok"
        try:
            r = self._post("feedback", row)
        except requests.RequestException as e:
            print(f"의견 저장 실패: {type(e).__name__}", flush=True)
            return "error"
        if r.status_code < 300:
            return "ok"
        try:
            code = r.json().get("code")
        except ValueError:
            code = None
        return {"23503": "missing", "23505": "dup"}.get(code, "error")  # Postgres: 외래 키 없음 / 이미 있음

    def take_quota(self, cap: int) -> bool | None:
        """오늘(한국 날짜) 질문 하나를 쓴다. 한도를 넘으면 False, 확인할 수 없으면 None."""
        if not self.remote:
            return None
        try:
            r = self._post("rpc/take_quota", {"p_cap": cap})
            return bool(r.json()) if r.status_code < 300 else None
        except (requests.RequestException, ValueError):
            return None
