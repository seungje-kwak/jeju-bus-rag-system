# 제주 버스 길찾기

"제대병원 옆 식당인데 공항 가려면?"처럼 말로 물으면 버스 노선·시각·환승을 알려 주는 웹 서비스입니다.
Gemini가 질문을 읽고 도구를 고르면, 시간표 DB(`data/bus.db`)가 경로와 시각을 계산합니다. 노선·시각은 도구 결과에서만 답하고, 지어내지 않습니다.

- 시간표 기준 경로 찾기 (걷기·탑승·환승·도착 시각), 정류장 다음 차, 노선 첫차·막차
- 카카오 장소 검색과 지도
- 연구용 저장: 모든 질문과 답을 저장 (화면에 안내, 이름·IP·좌표 없이, 전화번호·이메일은 가림, Supabase)
- 실시간 도착 정보는 없습니다 (시간표 기준)

## 구조

| 경로 | 내용 |
|---|---|
| `scripts/server.py` | FastAPI 서버: 화면과 API, 저장, 횟수 제한 |
| `scripts/agent.py` | Gemini 함수 호출 에이전트 |
| `scripts/busdb.py` · `planner.py` | 도구: 정류장 찾기, 다음 차, 노선 정보, 경로 탐색 |
| `scripts/build_db.py` · `ttparse.py` | 정류장 이름 비교 (DB를 만들 때 쓴 코드) |
| `scripts/kakao.py` · `storage.py` | 카카오 장소 검색, Supabase 저장 |
| `web/index.html` | 채팅 + 카카오 지도 화면 |
| `data/bus.db` | 정류소·노선·시간표 SQLite (2026-12-01 기준) |
| `supabase/schema.sql` | 저장 표 |
| `tests/test_server.py` | 서버 시험 (Gemini·카카오·Supabase를 부르지 않음) |

## 내 컴퓨터에서 실행

Python 3.11 이상. `.env.example`을 `.env`로 복사해 키를 채웁니다.

```powershell
python -m pip install -r requirements.txt pytest httpx
```

```powershell
python -m pytest tests -q
```

```powershell
python -m uvicorn server:app --app-dir scripts --host 127.0.0.1 --port 8780
```

## 배포

Cloud Run(서울) + Supabase. 순서는 [DEPLOY.md](DEPLOY.md).

## 자료

- 정류소·노선·경유 정류소: 제주 버스정보 공공 오픈API (busopen.jeju.go.kr)
- 시간표: 제주버스정보시스템 노선별 시간표 엑셀 199개 묶음
