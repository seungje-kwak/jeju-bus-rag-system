# 공개 배포 안내 (Cloud Run 서울 + Supabase + GitHub)

FastAPI 하나가 화면과 API를 함께 맡습니다. 순서대로 하면 됩니다. **계정·결제·비밀 키 입력은 직접** 해야 합니다.

- Google Cloud 프로젝트: `jeju-bus-rag-system` (명령마다 `--project jeju-bus-rag-system`)
- Supabase 프로젝트 URL: `https://yonzmcblognowtmirusu.supabase.co`
- 답을 만드는 코드는 **지금 시스템**(발표·평가한 agent.py·busdb.py·planner.py) 그대로입니다. 실시간(v2.6.1)은 `BUS_REALTIME=1`일 때만 켜지고, 아니면 답은 시간표 기준입니다. `scripts/server.py`가 공개에 필요한 것(저장·횟수 제한·동시 처리)만 맞춥니다.

| 순서 | 할 일 | 누가 |
|---|---|---|
| 1 | GitHub 비공개 저장소 만들고 올리기 | 직접 (명령은 아래) |
| 2 | Supabase 프로젝트 만들고 표 만들기 | 직접 |
| 3 | Google Cloud 프로젝트·결제·예산 알림 | 직접 |
| 4 | 비밀 값 넣기 | 직접 |
| 5 | Cloud Run 배포 | 명령 한 번 |
| 6 | 카카오 사이트 도메인 등록 | 직접 |
| 7 | 공개 전 점검 | 아래 목록 |

## 1. GitHub

- 저장소: https://github.com/seungje-kwak/jeju-bus-rag-system (**공개**). 비밀 값은 Secret Manager와 `.env`에만 두고 파일에 적지 않습니다.
- `.gitignore`는 **올릴 파일만 적은 목록**입니다. 웹에 필요한 파일만 올라가고, `.env`·질문 기록·원자료·평가·발표·백업은 이 컴퓨터에만 남습니다. 새 파일을 올리려면 `.gitignore`에 `!/경로`를 더합니다.
- 올리기 전에 `git status`로 `.env`가 목록에 없는지 꼭 확인합니다.

## 2. Supabase

1. 새 프로젝트 (리전: Seoul)
2. SQL Editor에서 `supabase/schema.sql` 전체를 한 번 실행
3. Project Settings → API Keys에서 **Secret key**(`sb_secret_…`)와 Project URL을 확인. Secret key는 서버에만 넣고 화면·코드에 적지 않습니다.
- 무료 프로젝트는 7일 동안 활동이 적으면 멈춥니다. 설문 기간 전에 켜져 있는지 확인하세요.

## 3. Google Cloud

1. 프로젝트 만들기, 결제 계정 연결 (카드 필요)
2. **예산 알림** 만들기 (예: 월 5,000원). 알림만 오고 자동으로 멈추지는 않습니다. 비용 상한은 아래 `--max-instances 1`과 `BUS_DAILY_CAP`이 맡습니다.

## 4. 비밀 값

Secret Manager에 아래 이름으로 만듭니다 (콘솔 → 보안 → Secret Manager).

`GEMINI_API_KEY` · `KAKAO_REST_API_KEY` · `KAKAO_JAVASCRIPT_KEY` · `SUPABASE_SECRET_KEY` · `SURVEY_SALT`(아무 긴 글자)

Cloud Run이 쓰는 서비스 계정에 이 비밀들의 **Secret Accessor** 권한을 줍니다.

## 5. 배포

```powershell
gcloud run deploy jeju-bus --source . --project jeju-bus-rag-system --region asia-northeast3 --allow-unauthenticated --memory 512Mi --cpu 1 --min-instances 0 --max-instances 1 --concurrency 20 --timeout 180 --set-env-vars "BUS_DAILY_CAP=150,BUS_REALTIME=1,GEMINI_PAID=0,LLM_MODEL=gemini-3.1-flash-lite,SUPABASE_URL=https://yonzmcblognowtmirusu.supabase.co" --set-secrets "GEMINI_API_KEY=GEMINI_API_KEY:latest,KAKAO_REST_API_KEY=KAKAO_REST_API_KEY:latest,KAKAO_JAVASCRIPT_KEY=KAKAO_JAVASCRIPT_KEY:latest,SUPABASE_SECRET_KEY=SUPABASE_SECRET_KEY:latest,SURVEY_SALT=SURVEY_SALT:latest"
```

- 올라가는 파일은 `.gcloudignore`가 정합니다 (`.env`·질문 기록은 빠짐). 확인: `gcloud meta list-files-for-upload .`

- `--max-instances 1`: 비용 상한이자, 한 사람 횟수 제한이 메모리에 있어서 꼭 1이어야 합니다.
- 기본 모델(`LLM_MODEL`)이 오류(503 붐빔·429 한도 등)를 내면 서버는 예비 모델로 바로 넘어갑니다. 예비 모델은 `LLM_FALLBACK_MODEL`로 바꾸고 (없으면 `gemini-3.5-flash-lite`), 빈 값으로 두면 쓰지 않습니다. 어느 모델이 답했는지는 저장 기록의 `model`, 예비 모델을 썼으면 `usage.fallback_from`에 남습니다.
- Gemini를 유료로 바꾸면 `GEMINI_PAID=1`로 (저장 안내문이 바뀝니다). 유료가 아닌데 1로 두면 안 됩니다.
- 문의처를 보이려면 `CONTACT=이메일`을 더합니다.
- 실시간 버스는 `BUS_REALTIME=1` (v2.6.1). 서버가 제주버스정보시스템(`busopen.jeju.go.kr`, http, 키 없음)을 부르므로 Cloud Run에서 그 주소가 열려야 합니다. 배포 뒤 `/api/health`의 `realtime.state`가 `ok`인지 봅니다. `fail`이면 화면은 시간표로 그대로 동작하고, 끄려면 `BUS_REALTIME=0`.
- GitHub에 올릴 때마다 자동 배포하려면 Cloud Run 화면의 "저장소 연결"에서 Dockerfile 빌드를 고릅니다.

### v2.6.1을 처음 올릴 때 (한 번만)

- Supabase SQL Editor에서 사용 기록 종류를 늘립니다 (v2.5.2의 `alert`를 아직 안 넣었어도 이것 하나로 됩니다). 안 해도 화면은 그대로이고 그 기록만 저장되지 않습니다.

```sql
alter table public.events drop constraint if exists events_kind_check;
alter table public.events add constraint events_kind_check check (kind in ('route', 'stop', 'address', 'alert', 'live'));
```

### v2.2를 처음 올릴 때 (한 번만)

- **배포 전에** Supabase SQL Editor에서 `supabase/schema.sql`의 `events` 표 부분(`create table if not exists public.events` ~ `grant … on public.events`)을 실행합니다. 표가 없으면 사용 기록 저장만 실패하고(서버 기록에 `사용 기록 저장 실패: HTTP 404`), 화면은 그대로 동작합니다.
- 카카오 REST 키의 '좌표 → 주소 변환'은 장소 검색과 같은 키로 됩니다 (따로 켤 것 없음).
- 걷기 도로망(`data/walk.db`, 약 9MB)이 이미지에 들어가 메모리가 약 20MB 늘어납니다 (로컬 측정, tasks/prd-origin-dest-walk-v2.2.md 10절). 512Mi에서 메모리 부족이 나면 `--memory 1Gi`로.

## 6. 카카오

Kakao Developers → 앱 → 플랫폼 → Web → 사이트 도메인에 Cloud Run 주소(`https://jeju-bus-….run.app`)를 추가합니다.

## 7. 공개 전 점검

- [ ] `https://…/api/health` 가 `"ok":true`, 실시간을 켰으면 `"realtime":{"state":"ok",…}`
- [ ] 화면에 지도가 보임
- [ ] "365번 첫차 몇 시야?" → 시간표 답, 이어서 "그럼 막차는?" → 앞 질문을 이어받은 답
- [ ] "지금 제주시청에서 제주대 가는 버스 몇 분 남았어?" → `BUS_REALTIME=1`이면 "약 N분 뒤(실시간)", 지금 오는 차가 없거나 꺼져 있으면 그렇게 말하고 시간표로 답함
- [ ] (v2.6.1) 길찾기 카드에 초록 "실시간 …번 N분 뒤" 줄, '이 경로로 가기'를 누르면 카드에 "…번 버스 도착 · N정류장 전", 지도에 "… 가는 중" 버스와 탈 곳까지의 점선, 버스를 탄 뒤(탈 곳을 지난 뒤)에는 지도의 버스가 사라지고 "…번 타는 중 · HH:MM 하차"
- [ ] 화면에 저장 안내가 보이고 동의 체크박스는 없음 (2026-12-04부터 동의 확인 없이 모두 저장)
- [ ] 질문 → Supabase `qa`에 한 줄 (전화번호·이메일은 가려짐), 👍 → `feedback`에 한 줄
- [ ] (v2.2) 출발·도착을 정하면 경로 카드가 바로 뜸 (질문 횟수에 세지 않음), 지도를 꾹 누르면 주소 카드, 지도 오른쪽 아래 © OpenStreetMap 표시
- [ ] (v2.2) 길찾기·정류장 카드·주소 카드 → Supabase `events`에 한 줄씩 (좌표·주소·검색어 없음)
- [ ] 저장 안내문을 지도교수·학교 기준에 맞게 확인 (연구윤리 심의가 필요한지 포함)

## 내 컴퓨터에서 시험

requirements.txt의 FastAPI는 Python 3.11 이상이 필요합니다 (서버 이미지는 3.13). 이 컴퓨터의 Python 3.10에서는 `fastapi==0.162.5`로 시험했습니다.

```powershell
python -m pip install -r requirements.txt pytest httpx
```

```powershell
python -m pytest tests -q
```

```powershell
python -m uvicorn server:app --app-dir scripts --host 127.0.0.1 --port 8780
```
