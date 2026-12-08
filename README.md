# MAO 보드 서버

멀티 에이전트 오케스트레이션용 Workflow 보드 서버 (FastAPI + SQLite).
기본(`MAO_AUTH=off`)은 인증 없이 호스트 루프백(`127.0.0.1`)에서만 동작한다. `MAO_AUTH=on`이면 bearer 토큰을 요구한다(아래 "인증").

보드는 **Project → Workflow → Task → Event** 계층을 관리한다. 사람은 보통 Workflow까지만 보고, Task와 Event는 에이전트 계층이다. 전체 설계는 Multi-Agent-Orchestration `docs/design/workflow.md`, 이 서버의 데이터 모델과 API 명세는 [`docs/design/workflow-model.md`](docs/design/workflow-model.md)다. 에이전트 쪽(최상위 세션, Workflow 리드 세션, MCP 래퍼 `mao_mcp`)은 [Multi-Agent-Orchestration](https://github.com/devjhwan/Multi-Agent-Orchestration) 저장소에 있다.

```
MAO-server (이 저장소)                         Multi-Agent-Orchestration (호스트의 Claude 세션)
mao-server ── /data (SQLite) ◀── HTTP ──────── 최상위 세션 (사람과 대화) ─▶ Workflow 리드 세션들 ─▶ 리뷰어
                                     └──────── 대시보드 (MAO-dashboard, 사람 토큰으로 승인)
```

## 실행

```powershell
docker compose up -d --build     # http://127.0.0.1:8000, API 문서: /docs
docker compose logs -f
docker compose down              # 데이터 유지
docker compose down -v           # 데이터(볼륨)까지 삭제
```

- 호스트의 `127.0.0.1`에만 포트를 연다 (기본은 인증이 없으므로 외부 노출 금지). 포트 변경: `$env:MAO_PORT=9000; docker compose up -d`
- DB는 named volume `mao-data`(컨테이너 `/data/mao.db`)에 저장되어 재시작·재빌드 후에도 유지된다.

환경 변수: `MAO_DB_PATH`(기본: MAO-server 폴더의 부모 폴더의 `data/mao.db`, 컨테이너에서는 `/data/mao.db`), `MAO_HOST`, `MAO_PORT`, `MAO_AUTH`(기본 `off`, `on`/`off` 외 값이면 기동 실패), `MAO_ADMIN_TOKEN`(부트스트랩 admin 토큰, DB에 저장 안 함, 32자 이상; 빈 값은 없음과 같다), `MAO_CORS_ORIGINS`(기본 빈 값, 아래 "CORS"), `MAO_MAX_ACTIVE_WORKFLOWS`(기본 3), `MAO_MAX_ACTIVE_PER_REPO`(기본 1), `MAO_STALE_SECONDS`(기본 3600), `MAO_LEAD_LOST_SECONDS`(기본 300), `MAO_TOOL_EVENT_RETENTION_DAYS`(기본 30), `MAO_SWEEP_SECONDS`(정리 작업 주기, 기본 3600). 이미지 진입점만 읽는 `LITESTREAM_*`는 아래 "클라우드 배포".
DB는 SQLite 파일이며 별도 DB 서버가 필요 없다. 시작할 때 옛 DB를 지금 형식으로 맞춘다(아래 "마이그레이션과 업그레이드").

### 인증

설계: `docs/design/deploy.md` 5.2-5.5, `docs/design/workflow-model.md` 10. 코드: `board/auth/`.

- `MAO_AUTH=off`(기본): 검사 없음. `Authorization` 헤더는 무시한다. 사람 전용 동작도 검사하지 않는다(개발 환경).
- `MAO_AUTH=on`: 모든 요청에 `Authorization: Bearer <토큰>`이 필요하다. 공개 경로: `GET /health`, `/docs`, `/redoc`, `/openapi.json`, 모든 `OPTIONS`.
- 토큰 범위: `admin` ⊃ `write` ⊃ `read`. 필요 범위: `/auth/tokens*` 전부 `admin`, `GET /auth/whoami` `read`, 그 밖 `GET`/`HEAD` `read`, `POST`/`PATCH`/`PUT`/`DELETE` `write`.
- **토큰 종류** `kind`: `human` | `agent`(기본). 사람 전용 동작(종료 기준 변경 승인, 최종 검증, Workflow 중단, Project 목표·전략·피드백 변경)은 `human` 토큰만 할 수 있다(아니면 403 `HUMAN_REQUIRED`). 대시보드 토큰은 `kind: "human"`으로 발급한다. `MAO_ADMIN_TOKEN`은 `human`.
- 토큰은 `api_tokens` 테이블에 SHA-256 해시로만 저장한다. 토큰 문자열은 `mao_` + 43자, id는 `tok_` + 8 hex, 이름은 회수 뒤에도 재사용 불가. `last_used_at`은 토큰마다 60초에 한 번만 갱신한다. 회수된 토큰은 다음 요청부터 401.
- `MAO_ADMIN_TOKEN`과 같은 토큰은 주체 이름 `admin-env`, 범위 `admin`.
- 통과한 요청의 주체(`name`, `scope`, `kind`)는 `request.state.principal`과 contextvar `board.auth.context.principal`에 있다. `X-Actor`는 그대로 자기 신고 이름이다.
- 실패 응답(헤더 `WWW-Authenticate: Bearer`): 헤더 없음·형식 틀림 401 `"missing bearer token"`, 모르는·회수된 토큰 401 `"invalid token"`, 범위 부족 403 `FORBIDDEN` `"needs scope write"`(또는 `admin`).
- 기동 실패(`RuntimeError`): `MAO_AUTH must be on or off`; `MAO_ADMIN_TOKEN must be at least 32 characters`; `MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token`.

### CORS

설계: `docs/design/deploy.md` 5.6. 코드: `board/core/config.py` `cors_origins`, `board/main.py` `create_app`.

- `MAO_CORS_ORIGINS`: 쉼표로 구분한 정확한 출처(예: `https://board.example.com`, 끝 `/`는 뗀다). 비어 있으면(기본) CORS 미들웨어를 달지 않는다.
- 값이 있으면 Starlette `CORSMiddleware`: 메서드 `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, 헤더 `Authorization`, `Content-Type`, `X-Actor`, `allow_credentials=False`, `max_age=600`.
- 인증 미들웨어 바깥에 있어서 preflight(`OPTIONS`)는 토큰 없이 답하고, 401/403 응답에도 CORS 헤더가 붙는다.
- `*`가 들어 있으면 기동 실패: `RuntimeError("MAO_CORS_ORIGINS must list exact origins, not *")`.

### 마이그레이션과 업그레이드

`PRAGMA user_version`으로 스키마 번호를 매긴다. 새 DB는 바로 `2`로 만든다. 서버는 시작할 때 `board/core/migrations.py`로 옛 DB를 올린 뒤 예약 프로젝트 `inbox`를 보장한다.

`1 -> 2` (태스크 보드 → Workflow, 한 번만, 명세 `docs/design/workflow-model.md` 11):

- 옛 테이블(`tasks`, `task_depends`, `task_events`, `projects`, `statuses`, `transitions`)은 지우지 않고 `v1_` 접두로 이름만 바꿔 남긴다.
- 프로젝트를 새 테이블로 옮기고, `repo_path`가 있으면 저장소 하나(`name` = 경로 마지막 폴더의 slug)로 옮긴다.
- 태스크가 있는 프로젝트마다 완료 상태의 legacy Workflow `<KEY>-W1`("Legacy tasks")을 만들고 태스크를 넣는다. 옛 상태의 kind가 `done`이면 `done`, 아니면 `cancelled`(이유 `legacy: was <상태>`). `goal` → `title`, `input_files` → `inputs`, 나머지 옛 필드는 Task의 `legacy` JSON에 남는다. 태스크 ID와 별칭(`former_ids`)은 그대로다.
- 옛 이력은 id를 유지한 채 `events`(`subject = task`)로 복사한다. `api_tokens`에 `kind` 열(기존 토큰은 `agent`)을 더한다.
- 하나의 쓰기 트랜잭션이다. 실패하면 전부 롤백되고 서버가 시작하지 않는다(DB는 옛 상태 그대로).
- `user_version 0`(TK- ID 시절)의 DB는 이전 서버 릴리스로 먼저 열어 1로 올려야 한다(시작 시 `RuntimeError`).

업그레이드 절차: 진행 중 작업을 멈추고, 서버를 멈추고 DB를 복사해 둔 뒤(`scripts/backup_db.py`) 새 서버를 띄운다. 로그의 `workflow migration: ...` 줄을 확인한다. 대시보드용 `human` 토큰을 새로 발급한다. MCP 래퍼와 대시보드는 새 API를 쓰는 버전으로 바꾼다.

### 테스트

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
.venv\Scripts\python -m pytest
```

바뀐 도메인의 테스트만 돌리기:

```powershell
.venv\Scripts\python scripts/test_changed.py             # main 대비 바뀐 도메인만 pytest
.venv\Scripts\python scripts/test_changed.py --dry-run   # 고른 테스트 경로만 출력
.venv\Scripts\python scripts/test_changed.py --base origin/main -- -x -q   # 기준 브랜치, pytest 인자
```

- 바뀐 파일 = `--base`(기본 `main`)와 HEAD의 merge base 대비 diff (커밋·스테이지·작업 중 변경) + untracked 파일.
- `board/<도메인>/` 또는 `tests/<도메인>/`이 바뀌면 그 도메인과, 그 도메인을 (직·간접) import하는 도메인의 `tests/<도메인>/`을 돌린다. 의존 관계는 `board/` 소스의 import를 읽어 계산한다 (현재: auth → 전부 / events → events, projects, tasks, workflows / projects → projects, tasks, workflows / tasks ↔ workflows).
- `board/core/`, `board/main.py` 같은 도메인 밖 파일, `tests/` 루트 파일, `pyproject.toml`, `Dockerfile`, 문서, 그 밖의 경로가 하나라도 바뀌면 전체 suite를 돌린다.
- 바뀐 파일이 없으면 그렇게 알리고 exit 0. 종료 코드는 pytest의 것이다.

### 코드 구조

```
board/                 도메인별 패키지 (각각 api.py: HTTP 라우트, models.py: 요청/응답 모델, service.py: 로직)
  main.py              앱 생성, 에러 응답, 정리 백그라운드 작업 (오래된 도구 Event 삭제)
  auth/                bearer 토큰 인증 (MAO_AUTH=on), 토큰 종류 human/agent, require_human
  core/                공용 기반
    config.py          포트·경로·인증 설정·필드 제한값·동시 실행 상한·위험 신호 기준
    db.py              SQLite 스키마 (user_version 2), 트랜잭션
    migrations.py      시작 시 마이그레이션 (태스크 보드 v1 -> Workflow v2)
    errors.py, fields.py, models.py, clock.py, helpers.py, deps.py
  events/              활동 기록 (record, 목록, hooks의 도구 호출, 보관 기한 정리)
  projects/            프로젝트, 저장소 목록, 목표·전략·피드백, 예약 프로젝트 inbox
  workflows/           Workflow
    state.py           상태 전환, 동시 실행 상한, 선행 Workflow, 사람 대기 자동 전환
    service.py         생성·조회·수정·전환, 종료 기준(claim/review), 리드 세션, 위험 신호
    requests.py        사람에게 가는 요청 (수신함), 해결 권한, 승인 효과
  tasks/               Task (Workflow 안의 순차 체크리스트)
    ids.py             Task ID 발급 (<KEY>-<n>, 키별 카운터), 해석 (대소문자, 옛 ID 별칭)
    queries.py         조회
    service.py         생성·수정·상태 변경
tests/                 pytest, 도메인별 폴더 (auth/, core/, events/, projects/, tasks/, workflows/)
  helpers.py           공용 HTTP 헬퍼
  board_fixtures.py    fixture (client, server_url, clock)
  core/v1_schema.sql   마이그레이션 테스트용 옛 스키마
scripts/
  test_changed.py      바뀐 도메인의 테스트만 실행
  backup_db.py         실행 중에도 안전한 SQLite 복사본 (sqlite3 backup API)
deploy/
  entrypoint.sh        이미지 진입점 (LITESTREAM_REPLICA_URL이 있으면 Litestream 아래에서 실행)
  litestream.yml       Litestream 설정 (값은 모두 env)
.github/workflows/ci.yml  PR·main push 테스트 (배포는 Render가 한다)
render.yaml            Render Blueprint
Dockerfile             보드 이미지 (board, deploy, 버전 고정 Litestream)
docker-compose.yml     mao-server (127.0.0.1:8000, mao-data 볼륨)
```

테스트의 `clock` fixture는 서버 시계 `board.core.clock.utcnow`를 바꿔 끼운다. 서버 코드는 시계를 `clock.utcnow()`처럼 모듈을 거쳐 불러야 이 교체가 먹힌다.

### API 호환성

에이전트 팀과 대시보드는 HTTP API만 쓴다. 엔드포인트·필드·에러 코드를 바꾸면 Multi-Agent-Orchestration의 `mao_mcp/`와 MAO-dashboard를 함께 고친다. 1 → 2 전환에서 태스크 보드 API(`/board`, `/tasks/claim-next`, `/tasks/{id}/status`, `/tasks/{id}/heartbeat`, `DELETE /tasks/{id}`, `/statuses*`, `/transitions*`)는 없어졌다.

시작 승인 단계도 없어졌다("추가만" 규칙의 예외): 전환 `submit`, 상태 `awaiting_approval`, 요청 `interpretation`, 에러 `APPROVAL_REQUIRED`. `start`가 draft를 바로 시작한다. `small` 필드는 계속 받지만 시작 조건에 쓰지 않는다. 옛 DB에 남은 `awaiting_approval`(`held_from` 포함)은 서버 시작 때 `draft`가 되고, 열린 `interpretation` 요청은 `withdrawn`이 된다.

## 클라우드 배포

설계: `docs/design/deploy.md` 5.1, 5.8-5.12. 코드: `render.yaml`, `Dockerfile`, `deploy/` (`entrypoint.sh`, `litestream.yml`), `scripts/backup_db.py`, `.github/workflows/ci.yml`. 로컬 compose는 그대로다.

### 구성

```
에이전트 팀/디스패처/MCP ──HTTPS + Bearer──▶ [Render, TLS 종료] ─HTTP─▶ mao-server (1개) ── /data/mao.db (디스크)
브라우저(대시보드, 정적 출처) ──HTTPS + Bearer + CORS──┘                                 └─ Litestream ─▶ Cloudflare R2
```

- 인스턴스는 정확히 1개. 배포는 "멈춘 뒤 시작"(두 컨테이너가 같은 DB를 쓰지 않게).
- `/health`는 인증 없이 열려 있어 헬스체크가 쓴다.
- 에이전트 팀(오케스트레이터·디스패처)은 지금처럼 로컬에서 돌고 `MAO_URL`만 클라우드 주소로 바꾼다.

### 이미지와 Litestream 복제

이미지 진입점 `deploy/entrypoint.sh`:

- 컨테이너는 root로 시작한다. 진입점이 `MAO_DB_PATH`의 디렉터리(기본 `/data`, Render 디스크처럼 root 소유여도)를 만들고 그 안에서 `mao`(uid 1000) 소유가 아닌 것만 `mao`로 바꾼다(심볼릭 링크는 따라가지 않는다). 이렇게 만들고 바꾸는 것은 그 디렉터리의 실제 경로(심볼릭 링크·`..`를 푼 경로)가 `/data`이거나 그 아래일 때뿐이다. 아니면 경고만 찍고 아무것도 만들거나 바꾸지 않는다. 그 뒤 아래 명령(보드, Litestream, 인자로 준 명령)을 모두 `setpriv`로 `mao` 권한으로 실행한다. `-u 1000`처럼 처음부터 root가 아닌 사용자로 띄우면 소유권 변경·권한 낮추기 없이 그대로 실행한다.
- `LITESTREAM_REPLICA_URL`이 없거나 비면 `exec python -m board`(지금과 같음, 로컬 compose는 이 경우).
- 있으면 `litestream restore -if-db-not-exists -if-replica-exists`로 빈 볼륨에 복제본을 되살린 뒤 `litestream replicate -exec "python -m board"`로 보드를 띄우고 WAL 변경을 버킷으로 계속 보낸다.
- 인자를 주면 그 명령을 대신 실행한다(`docker run --rm -it <이미지> sh`).

Litestream은 `Dockerfile`에서 버전을 고정한다(`litestream/litestream:0.3.13`). 환경 변수(값은 모두 실행 환경에서, 파일에 넣지 않는다):

| 이름 | 예 / 기본 | 의미 |
|---|---|---|
| `LITESTREAM_REPLICA_URL` | `s3://mao-backup/mao.db` | R2 버킷과 경로. 없으면 복제 안 함 |
| `LITESTREAM_ENDPOINT` | `https://<account id>.r2.cloudflarestorage.com` | R2 S3 API 엔드포인트 |
| `LITESTREAM_REGION` | 기본 `auto` | R2는 `auto` |
| `LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY` | 비밀 | R2 API 토큰(해당 버킷 Object Read & Write) |

수동 백업(실행 중에도 안전, 표준 라이브러리만 씀): `python scripts/backup_db.py SRC DST`. 결과는 WAL 없는 단일 파일이고 `integrity_check`를 통과해야 저장된다. 배포·롤백 전에 복사본을 남긴다.

### Render (`render.yaml`)

서버는 Render의 유료 웹 서비스 하나로 돈다: `render.yaml` Blueprint, 런타임 Docker(이 저장소의 `Dockerfile`을 Render가 빌드), 요금제 `starter`(0.5 CPU, 512MB), 지역 `frankfurt`, 영구 디스크 1GB(`/data`, SQLite `MAO_DB_PATH=/data/mao.db`). TLS는 Render가 끝낸다(`https://<서비스>.onrender.com` 또는 연결한 도메인). 디스크가 붙은 서비스는 인스턴스가 1개뿐이고 새 배포는 옛 인스턴스를 멈춘 뒤 시작하므로 두 서버가 같은 DB를 쓰지 않는다. 헬스체크는 `/health`(인증 없음). `MAO_AUTH`는 `on`으로 고정되어 `MAO_ADMIN_TOKEN`(또는 DB의 admin 토큰)이 없으면 열린 채로 뜨지 않고 기동에 실패한다. 이미지는 `MAO_PORT=8000`에서 듣고 `PORT=8000`이 Render에 그 포트를 알린다.

처음 한 번:

1. R2 버킷과 API 토큰(해당 버킷 Object Read & Write)을 만든다(위 "이미지와 Litestream 복제").
2. 로컬 보드를 옮겨 오려면 서비스를 만들기 전에 아래 "로컬 보드 데이터 옮기기"를 한다(빈 디스크일 때만 복제본을 되살리기 때문).
3. Render 대시보드: New -> Blueprint -> GitHub 저장소 `devjhwan/MAO-server` 연결. Render가 `render.yaml`을 읽고 `sync: false` 비밀 값을 묻는다(아래 표). 값은 Render에만 둔다.
4. 생성(Apply)하면 첫 빌드·배포가 된다. 확인: `curl https://<서비스>.onrender.com/health` -> `{"status":"ok"}`. 로그에 Litestream restore/replicate와 마이그레이션·시드 결과가 보인다.
5. 에이전트 팀·디스패처의 `MAO_URL`을 그 주소로, 대시보드 출처를 `MAO_CORS_ORIGINS`에 넣는다.

Render 비밀(`render.yaml`의 `sync: false`, Render 대시보드 Environment에서 입력·변경):

| 이름 | 값 |
|---|---|
| `MAO_ADMIN_TOKEN` | 부트스트랩 admin 토큰, 32자 이상 |
| `MAO_CORS_ORIGINS` | 대시보드 출처(쉼표 구분, 예: `https://dash.example.com`). 없으면 빈 값 |
| `LITESTREAM_REPLICA_URL` | `s3://<버킷>/<경로>`, 예: `s3://mao-backup/mao.db` |
| `LITESTREAM_ENDPOINT` | `https://<account id>.r2.cloudflarestorage.com` |
| `LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY` | R2 API 토큰 키 |

`render.yaml`에 값이 있는 env(`PORT`, `MAO_AUTH`, `MAO_DB_PATH`)는 Blueprint를 고쳐 바꾼다.

### CI/CD (`.github/workflows/ci.yml`, Render 자동 배포)

- `test`: PR과 `main` push에서 `pip install -e .[dev]` + `pytest -q`. 워크플로에는 배포 작업도 GitHub secret도 없다.
- 배포: Render가 `main`을 직접 빌드·배포한다. `autoDeployTrigger: checksPass`라 그 커밋의 GitHub 검사(위 `test`)가 통과한 뒤에만 배포한다. PR, 다른 브랜치는 배포하지 않는다.
- 롤백: Render 대시보드 Events에서 이전 배포를 Rollback. DB 마이그레이션은 앞으로만 가므로, 옛 DB가 필요하면 R2의 Litestream 복제본에서 배포 전 시점으로 되살린다(`litestream restore -timestamp <시각>`, 아래 "로컬 보드 데이터 옮기기"의 이미지 명령과 같은 env).

### 비밀 관리

| 비밀 | 어디에 |
|---|---|
| `MAO_ADMIN_TOKEN`, `MAO_CORS_ORIGINS`, Litestream 키 | Render 서비스 Environment(`render.yaml`의 `sync: false`). 저장소·이미지·GitHub에 넣지 않음 |
| 팀/디스패처 `MAO_TOKEN` (write) | 실행 기계의 사용자 env 또는 CI secret. `.mcp.json`에는 `${MAO_TOKEN:-}` 참조만 |
| 대시보드 read 토큰 | 사용자 브라우저 저장소. 빌드에 넣지 않음 |
| 배포 자격 | 없음. Render가 GitHub 앱 연결로 저장소를 읽는다 |

토큰은 팀마다 하나(`name`=팀 이름)로 발급해 회수 단위를 작게 한다. 부트스트랩 후 `POST /auth/tokens`로 admin 토큰을 만들면 `MAO_ADMIN_TOKEN`은 지워도 된다.

### 로컬 보드 데이터 옮기기

1. 진행 중 작업(lease가 있는 태스크)을 끝내거나 돌려놓고 MCP 세션·디스패처를 멈춘다.
2. `docker compose stop` 후 볼륨에서 DB를 꺼낸다. `scripts/backup_db.py`를 빈 로컬 폴더에 복사하고 그 폴더에서:
   ```powershell
   docker run --rm -v mao-server_mao-data:/data -v "${PWD}:/out" python:3.13-slim python /out/backup_db.py /data/mao.db /out/mao.db
   ```
3. `mao.db`를 Litestream으로 R2에 올린다. Render 디스크에 파일을 직접 복사하지 않고, 빈 디스크로 처음 뜰 때 진입점이 `litestream restore -if-db-not-exists`로 이 복제본을 내려받는다. 같은 폴더에서 이미지를 빌드해 `litestream replicate`만 돌린다(인자를 주면 진입점이 그 명령을 실행한다). 값은 Render에 넣을 것과 같다:
   ```powershell
   docker build -t mao-server <MAO-server 체크아웃>
   docker run --rm -v "${PWD}:/data" -e MAO_DB_PATH=/data/mao.db -e LITESTREAM_REGION=auto `
     -e LITESTREAM_REPLICA_URL -e LITESTREAM_ENDPOINT -e LITESTREAM_ACCESS_KEY_ID -e LITESTREAM_SECRET_ACCESS_KEY `
     mao-server litestream replicate -config /app/deploy/litestream.yml
   ```
   (`-e 이름`만 쓰면 현재 셸의 `$env:LITESTREAM_...` 값을 넘긴다. `-u 0`은 필요 없다: 진입점이 `/data`를 `mao` 소유로 바꾼 뒤 `mao`로 실행한다.) 로그에 snapshot을 썼다는 줄이 나오면 Ctrl+C. 확인: 같은 `docker run`에서 마지막 줄을 `mao-server litestream snapshots -config /app/deploy/litestream.yml /data/mao.db`로 바꿔 snapshot이 보이면 된다.
4. 그다음 Render 서비스를 만든다(위 "Render" 3번, 같은 `LITESTREAM_REPLICA_URL`). 이미 빈 DB로 띄웠다면 디스크에 `mao.db`가 있어 되살리지 않는다: 3번을 새 경로(`LITESTREAM_REPLICA_URL`)로 하고, Render Shell에서 `rm -f /data/mao.db /data/mao.db-wal /data/mao.db-shm && rm -rf /data/.mao.db-litestream` 한 뒤 서비스 env의 `LITESTREAM_REPLICA_URL`을 새 경로로 바꿔 재배포한다(옛 경로 객체는 지운다).
5. `MAO_AUTH=on`, `MAO_ADMIN_TOKEN`으로 기동하고 로그에서 마이그레이션 결과를 확인한 뒤 `GET /workflows?include_legacy=true`가 로컬과 같은지 비교한다.
6. 토큰 발급: 에이전트 세션마다 write(`kind: agent`), 대시보드 사용자마다 write(`kind: human`, 승인 버튼용).
7. 로컬 compose는 지우지 않고 멈춰 둔다(되돌릴 곳).

프로젝트 저장소 경로(`repos[].path`)는 바꾸지 않는다. 에이전트 팀이 로컬에서 돌므로 로컬 경로가 그대로 맞다.

## API

명세의 자세한 규칙(상태 전환표, 요청 종류, 권한, 위험 신호)은 [`docs/design/workflow-model.md`](docs/design/workflow-model.md). 요청 본문은 알 수 없는 필드를 거부한다(422). 쓰기 요청의 `X-Actor` 헤더는 Event의 `actor`가 된다.

### Project

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/projects` | `{id, key, name, context?, conventions?, repos?, goal?, strategy?, feedback?}` → 201. `repos`: `[{name, path, default_branch?, setup?, test_command?}]` |
| GET | `/projects`, `/projects/{id}` | 목록·조회. `workflows`에 상태별 Workflow 수 |
| PATCH | `/projects/{id}` | 부분 수정, `repos`는 전체 교체. `goal`·`strategy`·`feedback` 변경은 사람 전용 |
| DELETE | `/projects/{id}?expected_version=` | Workflow가 있으면 409 `PROJECT_HAS_WORKFLOWS` |

- `key`: `^[A-Z][A-Z0-9]{1,5}$`, 소문자는 대문자로, 보드 안에서 유일, 바꿀 수 없음, `TK` 예약. Workflow ID `<KEY>-W<n>`과 Task ID `<KEY>-<n>`에 쓰인다.
- 예약 프로젝트 `inbox`(키 `INBOX`): 저장소 없음, 수정·삭제 불가.

### Workflow

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/workflows` | `{project_id, title, intent, goal?, interpretation?, small?, depends?, repos?, criteria?}` → 201, 상태 `draft`. `intent`는 사람의 말 그대로이며 바꿀 수 없다 |
| GET | `/workflows?project_id=&state=&include_legacy=` | 요약 목록 (Task 목록 없음, `task_counts`). legacy는 기본 제외 |
| GET | `/workflows/{id}` | 전체: 종료 기준, `progress`, `tasks`(실행 순), `open_requests`, `risks`, `lead` |
| PATCH | `/workflows/{id}` | `title`, `goal`, `interpretation`, `small`(draft에서만), `depends`, `lead_risks` |
| POST | `/workflows/{id}/transition` | `{action, reason?, evidence?, reviewer?}`. action: `start`(draft → in_progress, 사람의 승인 없이. 기준 3~7개, 선행 완료, 상한. `small`과 무관), `hold`, `resume`, `submit_verification`(`evidence`와 통합 리뷰어 `reviewer` 필수), `abandon`(사람 전용) |
| PUT | `/workflows/{id}/criteria` | `{criteria: [...]}` draft에서만, 전체 교체 |
| POST | `/workflows/{id}/criteria/{n}/claim` | `{evidence}` unmet → in_review |
| POST | `/workflows/{id}/criteria/{n}/review` | `{verdict: approve\|reject, notes?, reviewer}` in_review → met / unmet. `reviewer`는 리뷰어 서브에이전트의 agent id. claim 뒤에 그 Workflow의 hook이 `reviewer/<id>` 도구 호출을 기록하지 않았으면 422 `REVIEWER_NOT_SEEN`. 기준의 `reviewed_by`에 남는다 |
| POST | `/workflows/{id}/lead` | `{session_id}` 리드 세션(앱 세션) 등록·교체. `lead.hook_session_id`를 비운다 |
| POST | `/workflows/{id}/heartbeat` | `{session_id}` 앱 세션이나 hook 세션이면 받는다. hook 세션이 비어 있으면 첫 heartbeat가 묶는다(Event `session/hook_bound`). 그 밖에는 409 `LEAD_MISMATCH` |
| PATCH | `/workflows/{id}/repos/{name}` | `{branch, base, worktree?}` 리드 홈을 준비할 때 기록. 이미 Workflow에 있는 저장소만(없으면 404 `REPO_NOT_FOUND`), 완료·중단 전에만 |
| POST | `/workflows/{id}/repos/{name}/merged` | `{commit, base}` 최종 머지 기록. `done`일 때만(아니면 409 `NOT_DONE`). `merged_commit`·`merged_at`, Event `workflow/merged` |
| GET | `/workflows/{id}/events?after=&limit=` | 그 Workflow의 Event |

상태: `draft`, `in_progress`, `awaiting_human`, `awaiting_verification`, `done`, `on_hold`, `abandoned`. 종료 기준은 3~7개. 활성(`in_progress`, `awaiting_human`, `awaiting_verification`) Workflow 수와 저장소별 활성 수에 상한이 있다(409 `CAPACITY`).

### Task

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/workflows/{id}/tasks` | `{title, constraints?, inputs?, criteria?, after?, reason?}` → 201. 계획이 시작된 뒤(어떤 Task든 시작된 뒤)에는 `reason` 필수, `planned: false` |
| GET | `/tasks?workflow_id=&project_id=&state=` | 목록 |
| GET | `/tasks/{id}` | 조회 (대소문자 무시, 옛 ID 별칭) |
| PATCH | `/tasks/{id}` | `title`, `constraints`, `inputs`, `criteria`, `artifacts`, `after`(이동). 계획 시작 뒤 내용 변경은 `reason` 필수, `edited: true` |
| POST | `/tasks/{id}/state` | `{to, note?, concern?, reason?, request_id?, artifacts?}`. 한 Workflow에서 진행 중 Task는 하나. done은 `note`, blocked·cancelled는 `reason` 필수 |
| GET | `/tasks/{id}/history` | 그 Task의 Event |

Task 상태: `waiting`, `in_progress`, `done`, `blocked`, `cancelled`. 삭제는 없다.

### 요청 (수신함)

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/workflows/{id}/requests` | `{kind: question\|repo\|criteria_change, blocking?, task_id?, question?, repo?, changes?, reason?}` → 201 |
| GET | `/requests?state=&workflow_id=&project_id=` | 목록. `state=open`이 수신함 |
| GET | `/requests/{id}` | 조회 |
| POST | `/requests/{id}/resolve` | `{decision: approve\|reject\|answer\|withdraw, answer?, verbatim?}` |

`verification`(`submit_verification`이 만듦)도 요청이다. `criteria_change`·`verification`은 사람 전용, 나머지는 사람 토큰이 아니면 `verbatim`(사람의 말 그대로)이 필요하다. 막는 요청이 열리면 Workflow는 `awaiting_human`으로 바뀌고, 모두 닫히면 돌아온다.

### Event

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/events?after=&workflow_id=&task_id=&subject=&project_id=&limit=` | 오름차순, `limit` ≤ 500 |
| POST | `/events/tool` | `{workflow_id, session_id, agent_id?, tool, target?, ok, duration_ms?, transcript_path?}` → 201. Claude Code hooks가 도구 호출마다 보낸다. 출력 본문은 보내지 않는다 |

Event 필드: `id`, `project_id`, `workflow_id`, `subject`(`project`, `workflow`, `criterion`, `task`, `request`, `session`, `tool`), `subject_id`, `type`, `actor`, `token`(인증 토큰 이름, `MAO_AUTH=off`나 시스템 작업이면 null), `version`, `changes`(`{필드: [이전, 이후]}`), `meta`, `at`.

### 인증 토큰

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/auth/tokens` | `{name, scope, kind?}` → 201, 평문 `token`은 이 응답에만 |
| GET | `/auth/tokens` | 목록 (평문·해시 없음) |
| DELETE | `/auth/tokens/{id}` | 회수 |
| GET | `/auth/whoami` | `{auth, name, scope, kind}` |

### 에러 형식

```json
{ "error": { "code": "CAPACITY", "message": "repo server is already used by active workflow(s) MAO-W2", "repo": "server", "workflows": ["MAO-W2"] } }
```

## MCP 래퍼

이 API를 MCP 도구로 감싼 stdio 서버(`mao_mcp`)는 Multi-Agent-Orchestration의 `mao_mcp/`에 있다. Workflow API로 옮기는 작업은 그쪽 재설계 2단계다.
