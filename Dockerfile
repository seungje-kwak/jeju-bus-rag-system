# 공개용 서버 (Cloud Run). 시간표 DB(data/bus.db)는 읽기만 하므로 이미지에 함께 넣는다
FROM python:3.13-slim

# 한국 시간 (시간대 자료가 없어도 되는 표기). server.py가 켜질 때 다시 확인한다
ENV TZ=KST-9 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# server.py가 쓰는 것만 (build_db·ttparse는 이름 비교 함수 때문에 필요)
COPY scripts/agent.py scripts/build_db.py scripts/busdb.py scripts/businfo.py scripts/fares.py scripts/kakao.py scripts/lang.py scripts/planner.py \
     scripts/names.py scripts/realtime.py scripts/server.py scripts/storage.py scripts/ttparse.py scripts/walknet.py scripts/webapi.py scripts/
COPY web/index.html web/i18n.json web/
COPY data/bus.db data/
# v2.1: 공식 이용 안내 (scripts/collect_info.py가 만듦)
COPY data/info/docs.json data/info/
# v2.2: 걷기 도로망 (OpenStreetMap, ODbL — scripts/build_walk.py가 만듦). 없으면 서버는 직선 거리로 계산
COPY data/walk.db data/
# v2.3.2: 외국어 이름 — 번역 사전(손으로 씀)과 관광지 이름(한국관광공사 TourAPI, scripts/collect_tour.py가 만듦)
COPY data/names_dict.json data/names_tour.json data/

RUN useradd --create-home --uid 10001 app
USER app

# --no-access-log: 접속 주소를 우리 기록에 남기지 않음. Cloud Run이 PORT를 정해 준다
CMD exec uvicorn server:app --app-dir scripts --host 0.0.0.0 --port ${PORT:-8080} --no-access-log
