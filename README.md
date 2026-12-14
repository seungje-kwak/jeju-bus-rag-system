# 제주 버스 길찾기

"제대병원 옆 식당인데 공항 가려면?"처럼 말로 물으면 버스 노선·시각·환승을 알려 주는 웹 서비스입니다.
Gemini가 질문을 읽고 도구를 고르면, 시간표 DB(`data/bus.db`)가 경로와 시각을 계산합니다. 노선·시각은 도구 결과에서만 답하고, 지어내지 않습니다.

- 시간표 기준 경로 찾기 (걷기·탑승·환승·도착 시각), 정류장 다음 차, 노선 첫차·막차
- 출발·도착 칸으로 바로 길찾기 (Gemini를 쓰지 않음), 지도를 꾹 누르면 주소, 걷는 거리는 실제 길(OpenStreetMap) 기준
- 카카오 장소 검색과 지도
- 연구용 저장: 모든 질문과 답, 화면 사용 기록(길찾기·정류장·주소 카드)을 저장 (화면에 안내, 이름·IP·좌표·주소·검색어 없이, 전화번호·이메일은 가림, Supabase)
- 실시간 버스 (제주버스정보시스템): 경로 카드의 실제 도착 예정·환승 경고, 버스를 기다리는 동안 지도의 버스 위치, 탄 뒤의 내릴 시각, 정류장 카드, "지금 언제 와?" 질문. 값은 예측이고 버스 위치는 정류장 단위라 1분쯤 늦을 수 있습니다. `BUS_REALTIME=1`일 때만 켜지고, 받지 못하면 시간표로 답합니다

## 구조

| 경로 | 내용 |
|---|---|
| `scripts/server.py` | FastAPI 서버: 화면과 API, 저장, 횟수 제한 |
| `scripts/agent.py` | Gemini 함수 호출 에이전트 |
| `scripts/busdb.py` · `planner.py` | 도구: 정류장 찾기, 다음 차, 노선 정보, 경로 탐색 |
| `scripts/build_db.py` · `ttparse.py` | 정류장 이름 비교 (DB를 만들 때 쓴 코드) |
| `scripts/kakao.py` · `storage.py` | 카카오 장소 검색·주소, Supabase 저장 |
| `scripts/realtime.py` | 실시간 도착·버스 위치 받기 (20초 캐시, 실패하면 쉼, 번호판은 밖으로 내보내지 않음) |
| `scripts/webapi.py` | 화면 기능 API (주소, 이름 검색, 바로 길찾기) 계산 |
| `scripts/walknet.py` · `build_walk.py` | 걷기 도로망 읽기·최단 거리, 도로망 만들기 |
| `web/index.html` | 채팅 + 카카오 지도 화면 |
| `data/bus.db` | 정류소·노선·시간표 SQLite (2026-12-01 기준) |
| `data/walk.db` | 걷기 도로망 SQLite (OpenStreetMap, ODbL — 아래 '자료') |
| `supabase/schema.sql` | 저장 표 |
| `tests/` | 시험 (Gemini·카카오·Supabase를 부르지 않음) |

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
- 걷기 도로망 `data/walk.db`: © OpenStreetMap 기여자. [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/)로 쓸 수 있으며, 이 파일도 같은 ODbL을 따릅니다. 제주 범위의 길(`highway`)을 Overpass API로 받아 `scripts/build_walk.py`로 만들었습니다 (받은 날짜·조건은 파일 안 `meta` 표). 시간표 DB(`data/bus.db`)와는 따로 둔 별개 자료입니다.
