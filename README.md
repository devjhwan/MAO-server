# MAO 보드 서버

멀티 에이전트 오케스트레이션용 태스크 보드 서버 (FastAPI + SQLite).
기본(`MAO_AUTH=off`)은 인증 없이 호스트 루프백(`127.0.0.1`)에서만 동작한다. `MAO_AUTH=on`이면 bearer 토큰을 요구한다(아래 "인증").

보드 하나를 여러 에이전트 팀이 함께 쓴다. 에이전트 쪽(오케스트레이터, coder·reviewer 서브에이전트, MCP 래퍼 `mao_mcp`)은 [Multi-Agent-Orchestration](https://github.com/devjhwan/Multi-Agent-Orchestration) 저장소에 있다. 오케스트레이터 세션 하나가 팀 하나이고, 태스크를 claim하면 그 세션이 살아 있는 동안 lease를 쥔다.

```
MAO-server (이 저장소, Docker)                 Multi-Agent-Orchestration (호스트의 Claude 세션)
mao-server ── /data (SQLite) ◀── 127.0.0.1:8000 ── 오케스트레이터 (팀 A) ─▶ coder·reviewer 서브에이전트
                                              └── 오케스트레이터 (팀 B) ...
```

## 실행

```powershell
docker compose up -d --build     # http://127.0.0.1:8000, API 문서: /docs
docker compose logs -f
docker compose down              # 데이터 유지
docker compose down -v           # 데이터(볼륨)까지 삭제
```

- 호스트의 `127.0.0.1`에만 포트를 연다 (기본은 인증이 없으므로 외부 노출 금지). 포트 변경: `$env:MAO_PORT=9000; docker compose up -d`
- DB는 named volume `mao-data`(컨테이너 `/data/mao.db`)에 저장되어 재시작·재빌드 후에도 유지된다. compose 프로젝트 이름을 `mao-server`로 고정해 예전 볼륨을 그대로 쓴다.

환경 변수: `MAO_DB_PATH`(기본 `data/mao.db`), `MAO_HOST`, `MAO_PORT`, `MAO_LEASE_SWEEP_SECONDS`(기본 5), `MAO_REVIEW_MAX_REJECTIONS`(기본 3, 0이면 끔), `MAO_ESCALATION_ASSIGNEE`(기본 `human`), `MAO_PROJECT_KEYS`(기존 프로젝트의 키, 아래 "Project" 참고), `MAO_STATUS_DEFAULTS`(상태·전이 기본값 파일, 기본 `board/statuses/defaults.json`), `MAO_AUTH`(기본 `off`, `on`/`off` 외 값이면 기동 실패), `MAO_ADMIN_TOKEN`(부트스트랩 admin 토큰, DB에 저장 안 함, 32자 이상; 빈 값은 없음과 같다), `MAO_CORS_ORIGINS`(기본 빈 값, 아래 "CORS"). 이미지 진입점만 읽는 `LITESTREAM_*`는 아래 "클라우드 배포"(없으면 지금과 같이 동작).
DB는 SQLite 파일이며 별도 DB 서버가 필요 없다. 시작할 때 옛 DB를 지금 형식으로 맞춘다(아래 "마이그레이션과 업그레이드").

### 인증

설계: `docs/design/deploy.md` 5.2-5.5. 코드: `board/auth/`.

- `MAO_AUTH=off`(기본): 검사 없음. `Authorization` 헤더는 무시한다(지금까지와 같음).
- `MAO_AUTH=on`: 모든 요청에 `Authorization: Bearer <토큰>`이 필요하다. 공개 경로: `GET /health`, `/docs`, `/redoc`, `/openapi.json`, 모든 `OPTIONS`.
- 토큰 범위: `admin` ⊃ `write` ⊃ `read`. 필요 범위: `/auth/tokens*` 전부 `admin`, `GET /auth/whoami` `read`, `/statuses*`·`/transitions*`의 쓰기 메서드 `admin`, 그 밖 `GET`/`HEAD` `read`, `POST`/`PATCH`/`PUT`/`DELETE` `write`.
- 토큰은 `api_tokens` 테이블에 SHA-256 해시로만 저장한다(평문 저장 안 함). 토큰 문자열은 `mao_` + 43자, id는 `tok_` + 8 hex, 이름은 회수 뒤에도 재사용 불가. `last_used_at`은 토큰마다 60초에 한 번만 갱신한다. 발급·목록·회수는 `/auth/tokens`(아래 "API"), 회수된 토큰은 다음 요청부터 401.
- `MAO_ADMIN_TOKEN`과 같은 토큰은 주체 이름 `admin-env`, 범위 `admin`.
- 통과한 요청의 주체(`name`, `scope`)는 `request.state.principal`과 contextvar `board.auth.context.principal`에 있다. `X-Actor`는 그대로 자기 신고 이름이다.
- 실패 응답(헤더 `WWW-Authenticate: Bearer`):
  - 헤더 없음·형식 틀림: 401 `UNAUTHORIZED`, `"missing bearer token"`
  - 모르는·회수된 토큰: 401 `UNAUTHORIZED`, `"invalid token"`
  - 범위 부족: 403 `FORBIDDEN`, `"needs scope write"`(또는 `admin`)
- 기동 실패(`RuntimeError`): `MAO_AUTH must be on or off`; `MAO_ADMIN_TOKEN must be at least 32 characters`; `MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token`(on인데 `MAO_ADMIN_TOKEN`도, 회수 안 된 admin 토큰도 없을 때).

### CORS

설계: `docs/design/deploy.md` 5.6. 코드: `board/core/config.py` `cors_origins`, `board/main.py` `create_app`.

- `MAO_CORS_ORIGINS`: 쉼표로 구분한 정확한 출처(예: `https://board.example.com`, 끝 `/`는 뗀다). 비어 있으면(기본) CORS 미들웨어를 달지 않는다(지금까지와 같음).
- 값이 있으면 Starlette `CORSMiddleware`: 메서드 `GET`, `POST`, `PATCH`, `DELETE`, 헤더 `Authorization`, `Content-Type`, `X-Actor`, `allow_credentials=False`(쿠키 없음), `max_age=600`. 목록에 없는 출처에는 `Access-Control-Allow-Origin`을 붙이지 않는다.
- 인증 미들웨어 바깥에 있어서 preflight(`OPTIONS`)는 토큰 없이 답하고, 401/403 응답에도 CORS 헤더가 붙는다.
- `*`가 들어 있으면 기동 실패: `RuntimeError("MAO_CORS_ORIGINS must list exact origins, not *")`.

### 마이그레이션과 업그레이드

서버는 시작할 때마다 이 순서로 DB를 맞춘다: 스키마(`CREATE TABLE IF NOT EXISTS`, 없으면 `projects.key` 컬럼·유일 인덱스 추가) -> 예약 프로젝트 `inbox` 보장 -> 키 없는 프로젝트의 키 채우기(아래 "Project") -> 데이터 마이그레이션(`board/core/migrations.py`) -> 상태·전이 시드와 검사 -> WAITING 규칙 재정리.

상태·전이 시드: `statuses` 테이블이 비어 있을 때만(새 DB, 이 기능 이전의 DB) `MAO_STATUS_DEFAULTS` 파일의 상태 6개·전이 9개를 넣는다. 그 뒤로는 파일을 다시 읽지 않는다 (`transitions`만 비어 있어도 다시 넣지 않는다). 파일이 잘못되었으면(kind 누락, 한 kind에 기본 상태 둘, 규칙과 kind 불일치 ...) `RuntimeError("invalid status defaults ...")`로 서버가 뜨지 않는다. 태스크가 `statuses`에 없는 상태를 쓰고 있어도(`tasks use unknown statuses: ...`) 서버가 뜨지 않는다. 설계: `docs/design/statuses.md`. 상태·전이는 `/statuses`, `/transitions` API로 고칠 수 있다 (아래 "상태와 전이 정의"). 태스크 생성·의존성 동기화·목록 필터·보드는 DB의 상태와 kind를 따르고, 상태 변경·claim-next·lease·리뷰는 아직 고정된 6개 상태 그대로다.

데이터 마이그레이션은 `PRAGMA user_version`으로 번호를 매긴다. `0` = 옛 형식, `1` = 태스크 ID 전환 완료. 이후 스키마 변경도 이 번호를 이어 쓴다. 새 DB는 옮길 것이 없어 `user_version = 1`만 쓴다.

`0 -> 1` (태스크 ID 전환, 한 번만):

- `TK-<nnnn>` 형식의 모든 태스크를 `num` 순으로 자기 프로젝트의 `<KEY>-<n>`으로 바꾼다. 프로젝트가 없던 태스크는 `inbox`로 옮겨 `INBOX-<n>`이 된다. `num`(생성 순서)은 그대로이고, 다음 새 태스크는 프로젝트마다 이어서 번호를 받는다.
- 함께 바뀌는 것: `depends`, 그 태스크의 이력(옛 이벤트가 새 ID 아래로 모인다), 옛 ID -> 새 ID 별칭(`former_ids`, 옛 ID로 조회 가능), 태스크 `version` +1·`updated_at`.
- 태스크마다 이력 항목 하나: type `id_changed`, actor `system`, `changes = {"id": [옛, 새]}`, 프로젝트가 바뀌었으면 `"project_id": [null, "inbox"]`도. `meta`는 null.
- 바꾸지 않는 것: 지운 태스크의 이벤트(옛 ID 그대로, 그 ID로 이력 조회 가능), 옛 이벤트의 `changes`·`meta` 안 ID, goal·context 같은 자유 텍스트, `artifacts`(브랜치 URI 포함), 상태, lease. 기존 `mao/tk-*` 브랜치 이름도 그대로다.
- lease가 걸린 태스크가 있으면 그 ID들을 `WARNING` 로그로 남긴다(막지는 않는다).
- 하나의 쓰기 트랜잭션이다. 중간에 실패하면 전부 롤백되고 서버가 시작하지 않는다(DB는 옛 상태 그대로). 서버 두 개가 동시에 떠도 한 번만 실행된다.

업그레이드 절차 (TK- ID를 쓰던 보드):

1. 진행 중 작업(IN_PROGRESS, lease가 있는 REVIEW)을 끝내거나 돌려놓는다. MCP 세션을 닫는다.
2. 서버를 멈추고 DB 파일을 복사해 둔다.
3. `MAO_PROJECT_KEYS=mao-server=MS,multi-agent-orchestration=MAO`를 설정하고 새 서버를 띄운다. 시작 로그에서 키와 마이그레이션 결과(`task id migration: renamed N TK- tasks`)를 확인한다.
4. MCP(Multi-Agent-Orchestration)를 프로젝트 `key`·`project_id`를 요구하는 버전으로 바꾼다.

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
- `board/<도메인>/` 또는 `tests/<도메인>/`이 바뀌면 그 도메인과, 그 도메인을 (직·간접) import하는 도메인의 `tests/<도메인>/`을 돌린다. 의존 관계는 `board/` 소스의 import를 읽어 계산하므로 따로 관리할 표가 없다 (현재: auth → auth, tasks, workflow / projects → projects, tasks, workflow / statuses → statuses / tasks → tasks, workflow / workflow → workflow).
- `board/core/`, `board/main.py` 같은 도메인 밖 파일, `tests/` 루트 파일(helpers, fixture, conftest), `pyproject.toml`, `Dockerfile`, 문서, 그 밖의 경로가 하나라도 바뀌면 전체 suite를 돌린다.
- 바뀐 파일이 없으면 그렇게 알리고 exit 0. 종료 코드는 pytest의 것이다. 표준 라이브러리와 `git`만 쓴다.

### 코드 구조

```
board/                 도메인별 패키지 (각각 api.py: HTTP 라우트, models.py: 요청/응답 모델, service.py: 로직)
  main.py              앱 생성, 에러 응답, lease 정리 백그라운드 작업
  auth/                bearer 토큰 인증 (MAO_AUTH=on)
    middleware.py      공개 경로, 범위 표, 401/403
    service.py         토큰 생성·해시·조회, last_used_at, 기동 검사
    context.py         요청 주체 (Principal, contextvar)
    api.py             /auth/tokens 발급·목록·회수, /auth/whoami
    models.py          TokenCreate, TokenInfo, TokenCreated, WhoAmI
  core/                공용 기반
    config.py          포트·경로·인증 설정·필드 제한값
    db.py              SQLite 스키마 (api_tokens 포함), 트랜잭션
    errors.py          ApiError (에러 응답 형식)
    fields.py          검증되는 필드 타입 (바이트 제한, 한 줄, 절대경로 ...)
    models.py          요청 모델 기반 클래스 (알 수 없는 필드 거부, 부분 수정)
    clock.py           서버 시계 (utcnow, 시각 형식)
    helpers.py         공용 헬퍼 (버전 검사, 컬럼 갱신 ...)
    deps.py            요청 의존성: 읽기/쓰기 트랜잭션, X-Actor
    migrations.py      시작 시 데이터 마이그레이션 (PRAGMA user_version, TK- ID 전환)
  projects/            프로젝트 (api, models, service)
    keys.py            기존 프로젝트의 키 채우기 (MAO_PROJECT_KEYS, 키 유도)
    inbox.py           예약 프로젝트 inbox (시작 시 생성, 읽기 전용)
  statuses/            태스크 상태와 전이 (DB 테이블, 시작 시 시드, /statuses·/transitions API)
    api.py             /statuses, /transitions 라우트
    models.py          kind·규칙 enum, 상태·전이 요청/응답 모델
    service.py         정의 검사, StatusSet (kind 조회), CRUD, 시드, 시작 시 태스크 상태 검사
    defaults.json      기본 상태 6개·전이 9개 (MAO_STATUS_DEFAULTS)
  tasks/               태스크
    api.py             태스크 CRUD, 이력, /events, /board 라우트
    models.py          Status·Priority, 태스크·보드·이벤트 모델
    service.py         태스크 생성·수정·삭제
    ids.py             태스크 ID 발급 (<KEY>-<n>, 키별 카운터), 해석 (대소문자, 옛 ID 별칭)
    queries.py         조회 (실효 priority, 보드)
    graph.py           행 쓰기, 의존성 검증, WAITING/PAUSED 규칙
    events.py          변경 이력 기록·조회
  workflow/            상태 전이, 리뷰, 차단기, claim, lease, heartbeat (api, models, service)
tests/                 pytest, 도메인별 폴더 (auth/, core/, projects/, statuses/, tasks/, workflow/)
  helpers.py           공용 HTTP 헬퍼
  board_fixtures.py    fixture (client, server_url, clock)
  scripts/             scripts/ 테스트
scripts/
  test_changed.py      바뀐 도메인의 테스트만 실행
  backup_db.py         실행 중에도 안전한 SQLite 복사본 (sqlite3 backup API)
deploy/
  entrypoint.sh        이미지 진입점 (LITESTREAM_REPLICA_URL이 있으면 Litestream 아래에서 실행)
  litestream.yml       Litestream 설정 (값은 모두 env)
  compose.vm.yml       Oracle VM의 보드 (GHCR 이미지 1개, 127.0.0.1:8000, mao-data 볼륨, MAO_AUTH=on, .env)
  vm-deploy.sh         VM에서 실행: pull, DB 백업, 멈춘 뒤 시작, 헬스 대기 (CI 배포·롤백)
  Caddyfile            VM의 Caddy: Let's Encrypt TLS, 127.0.0.1:8000으로 프록시
.github/workflows/
  ci.yml               PR·main push 테스트, main push에서 GHCR 이미지 + VM 배포 + /health 확인
Dockerfile             보드 이미지 (board, deploy, 버전 고정 Litestream)
docker-compose.yml     mao-server (127.0.0.1:8000, mao-data 볼륨)
```

테스트의 `clock` fixture는 서버 시계 `board.core.clock.utcnow`를 바꿔 끼운다 (예전 경로: `board.service.common.utcnow`). Multi-Agent-Orchestration이 가진 `board_fixtures.py` 사본도 이 경로로 맞춰야 한다. 서버 코드는 시계를 `clock.utcnow()`처럼 모듈을 거쳐 불러야 이 교체가 먹힌다.

### API 호환성

에이전트 팀은 HTTP API만 쓴다. 엔드포인트·필드·에러 코드를 바꾸면 Multi-Agent-Orchestration의 `mao_mcp/`(MCP 래퍼)를 함께 고치고, 그쪽 `tests/integration`을 이 체크아웃에 대고 돌린다. 여러 팀이 보드를 공유하므로, 필드는 지우기보다 추가하는 쪽으로 바꾼다.

## 클라우드 배포

설계: `docs/design/deploy.md` 5.1, 5.8-5.12. 코드: `Dockerfile`, `deploy/` (`entrypoint.sh`, `litestream.yml`, `compose.vm.yml`, `vm-deploy.sh`, `Caddyfile`), `scripts/backup_db.py`, `.github/workflows/ci.yml`. 로컬 compose는 그대로다.

### 구성

```
에이전트 팀/디스패처/MCP ──HTTPS + Bearer──▶ [Caddy, TLS 종료] ─HTTP─▶ mao-server (1개) ── /data/mao.db (볼륨)
브라우저(대시보드, 정적 출처) ──HTTPS + Bearer + CORS──┘                                 └─ Litestream ─▶ Cloudflare R2
```

- 인스턴스는 정확히 1개. 배포는 "멈춘 뒤 시작"(두 컨테이너가 같은 DB를 쓰지 않게).
- `/health`는 인증 없이 열려 있어 헬스체크가 쓴다.
- 에이전트 팀(오케스트레이터·디스패처)은 지금처럼 로컬에서 돌고 `MAO_URL`만 클라우드 주소로 바꾼다.

### 이미지와 Litestream 복제

이미지 진입점 `deploy/entrypoint.sh`:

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

### Oracle Always Free VM + Caddy (TLS)

서버는 Oracle Cloud Always Free VM(Ampere A1, ARM) 한 대에서 Docker로 돈다. 이미지는 CI가 GHCR에 올린 `ghcr.io/devjhwan/mao-server`(linux/amd64 + linux/arm64)이고 `deploy/compose.vm.yml`이 컨테이너 1개를 `127.0.0.1:8000`에만 묶는다. 공개 입구는 Caddy(80, 443)뿐이다. `compose.vm.yml`은 `MAO_AUTH=on`을 고정하므로 `MAO_ADMIN_TOKEN`(또는 DB의 admin 토큰)이 없으면 서버가 열린 채로 뜨지 않고 기동에 실패한다.

VM 준비(한 번):

1. VM(Ampere A1, Ubuntu)을 만들고 VCN security list에서 TCP 22, 80, 443만 연다. 8000은 열지 않는다. Ubuntu 이미지의 iptables에도 80, 443을 허용한다:
   ```sh
   sudo iptables -I INPUT 6 -p tcp -m multiport --dports 80,443 -j ACCEPT && sudo netfilter-persistent save
   ```
2. Docker(compose 플러그인 포함)와 Caddy를 설치하고 배포 사용자를 `docker` 그룹에 넣는다: `sudo usermod -aG docker $USER` (다시 로그인).
3. 배포 폴더와 비밀 파일(저장소 밖, VM에만):
   ```sh
   mkdir -p ~/mao && touch ~/mao/.env && chmod 600 ~/mao/.env
   ```
   `~/mao/.env`에 `MAO_ADMIN_TOKEN`(32자 이상), `MAO_CORS_ORIGINS`(대시보드 출처), `LITESTREAM_REPLICA_URL`, `LITESTREAM_ENDPOINT`, `LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY`를 적는다(`MAO_AUTH`는 compose가 `on`으로 정한다). 이 파일이 없으면 `vm-deploy.sh`가 배포를 멈춘다.
4. CI 전용 SSH 키: 로컬에서 `ssh-keygen -t ed25519 -f mao-deploy -N ""`, 공개 키 `mao-deploy.pub`을 VM의 `~/.ssh/authorized_keys`에 추가, 개인 키는 GitHub secret `VM_SSH_KEY`로만 둔다. `ssh-keyscan -t ed25519 <VM 공인 IP>` 출력은 `VM_SSH_KNOWN_HOSTS`로.
5. DNS A 레코드(`board.example.com`)를 VM 공인 IP로. 저장소의 `deploy/Caddyfile`을 `/etc/caddy/Caddyfile`로 복사하고 도메인을 Caddy 환경에 넣는다:
   ```sh
   sudo systemctl edit caddy     # [Service] 아래에 Environment=MAO_DOMAIN=board.example.com
   sudo systemctl restart caddy
   ```
   Caddy가 Let's Encrypt 인증서를 받고 HTTP를 HTTPS로 돌린다.
6. 로컬 보드를 옮겨 오려면 첫 배포 전에 아래 "로컬 보드 데이터 옮기기" 3번(볼륨 `mao-data`)을 한다.
7. GitHub 저장소에 아래 secrets와 variable을 넣고 `main`에 push하면 첫 배포가 된다. 확인: `curl https://board.example.com/health` -> `{"status":"ok"}`.

### CI/CD (`.github/workflows/ci.yml`)

- `test`: PR과 `main` push에서 `pip install -e .[dev]` + `pytest -q`.
- `image`: `main` push에서만. QEMU + buildx로 linux/amd64, linux/arm64 이미지를 `ghcr.io/<owner>/mao-server:<sha>`와 `:latest`로 GHCR에 푸시(`GITHUB_TOKEN`).
- `deploy`: `main` push에서만, 환경 `production`, 한 번에 하나(중간 취소 없음). SSH로 `deploy/compose.vm.yml`, `deploy/vm-deploy.sh`, `scripts/backup_db.py`를 VM `~/mao/`에 복사하고, 작업 토큰으로 VM에서 `docker login ghcr.io`(끝나면 logout) 후 `sh ~/mao/vm-deploy.sh ghcr.io/<owner>/mao-server:<sha>` 실행. 스크립트는 이미지 pull -> `~/mao/backups/`에 DB 백업(최근 10개 유지) -> `docker compose down`(멈춤) -> `up -d`(시작) -> 컨테이너 헬스 대기. 마지막으로 러너가 `https://<MAO_DOMAIN>/health`를 확인한다.
- PR, 다른 브랜치, 포크에서는 배포하지 않는다.
- 롤백: VM에서 `sh ~/mao/vm-deploy.sh ghcr.io/devjhwan/mao-server:<이전 sha>` (먼저 `docker login ghcr.io`, 패키지가 비공개면 `read:packages` PAT로). DB 마이그레이션은 앞으로만 가므로 필요하면 `~/mao/backups/`의 복사본을 볼륨에 되돌린다.

GitHub 설정(Settings -> Secrets and variables -> Actions). 저장소에는 비밀을 넣지 않는다:

| 이름 | 종류 | 값 |
|---|---|---|
| `VM_HOST` | secret | VM 공인 IP 또는 호스트 이름 |
| `VM_USER` | secret | SSH 사용자(예: `ubuntu`), `docker` 그룹 |
| `VM_SSH_KEY` | secret | CI 전용 SSH 개인 키(전체, `-----BEGIN ...`부터) |
| `VM_SSH_KNOWN_HOSTS` | secret | `ssh-keyscan -t ed25519 <VM_HOST>` 출력(호스트 키 고정) |
| `MAO_DOMAIN` | variable | Caddy 도메인(예: `board.example.com`), 헬스 확인 주소 |
| `GITHUB_TOKEN` | 자동 | GHCR 푸시(`packages: write`)와 VM의 pull. 따로 만들지 않음 |

서버 비밀(`MAO_ADMIN_TOKEN`, `LITESTREAM_*`)은 GitHub에 두지 않고 VM의 `~/mao/.env`에만 둔다.

### 비밀 관리

| 비밀 | 어디에 |
|---|---|
| `MAO_ADMIN_TOKEN`, Litestream 키 | VM의 `~/mao/.env`(`chmod 600`). 저장소·이미지·GitHub에 넣지 않음 |
| 팀/디스패처 `MAO_TOKEN` (write) | 실행 기계의 사용자 env 또는 CI secret. `.mcp.json`에는 `${MAO_TOKEN:-}` 참조만 |
| 대시보드 read 토큰 | 사용자 브라우저 저장소. 빌드에 넣지 않음 |
| 배포 자격(VM SSH 키, 호스트) | GitHub Actions secrets (위 CI/CD 표) |

토큰은 팀마다 하나(`name`=팀 이름)로 발급해 회수 단위를 작게 한다. 부트스트랩 후 `POST /auth/tokens`로 admin 토큰을 만들면 `MAO_ADMIN_TOKEN`은 지워도 된다.

### 로컬 보드 데이터 옮기기

1. 진행 중 작업(lease가 있는 태스크)을 끝내거나 돌려놓고 MCP 세션·디스패처를 멈춘다.
2. `docker compose stop` 후 볼륨에서 DB를 꺼낸다. `scripts/backup_db.py`를 빈 로컬 폴더에 복사하고 그 폴더에서:
   ```powershell
   docker run --rm -v mao-server_mao-data:/data -v "${PWD}:/out" python:3.13-slim python /out/backup_db.py /data/mao.db /out/mao.db
   ```
3. 클라우드 서버를 처음 띄우기 전에 `mao.db`를 볼륨 `/data/mao.db`로 올린다. VM이면 `scp`로 옮긴 뒤 `docker run --rm -v mao-data:/data -v "$PWD/mao.db:/in/mao.db:ro" python:3.13-slim sh -c "cp /in/mao.db /data/mao.db && chown 1000:1000 /data/mao.db"`. 이미 띄웠다면 `docker compose -f ~/mao/compose.vm.yml down`으로 멈추고 덮어쓰며, 빈 DB를 복제한 R2 경로(`LITESTREAM_REPLICA_URL`)의 객체도 지운다.
4. `MAO_AUTH=on`, `MAO_ADMIN_TOKEN`으로 기동하고 로그에서 마이그레이션·시드 결과를 확인한 뒤 `GET /board`가 로컬과 같은지 비교한다.
5. 토큰 발급: 팀마다 write, 대시보드 사용자마다 read.
6. 로컬 compose는 지우지 않고 멈춰 둔다(되돌릴 곳).

프로젝트 `repo_path`는 바꾸지 않는다. 에이전트 팀이 로컬에서 돌므로 로컬 경로가 그대로 맞다.

## Project

보드 하나가 여러 프로젝트를 관리한다. 프로젝트에는 그 프로젝트의 워커 모두에게 필요한 기본 컨텍스트를 둔다. 워커는 태스크를 받을 때 이 정보를 함께 받는다.

| 필드 | 설명 |
|---|---|
| `id` | **필수**, 사람이 정하는 slug `[a-z0-9-]`(≤32자, 첫 글자는 영숫자). 바꿀 수 없음 |
| `key` | **필수**, 짧은 코드 `^[A-Z][A-Z0-9]{1,5}$`(영문 대문자로 시작하는 2~6자). 소문자로 보내면 대문자로 바꿔 저장(`ms` -> `MS`). 보드 안에서 유일, 바꿀 수 없음(PATCH에 넣으면 422). `TK`는 예약어 |
| `name` | 필수, 한 줄, ≤100B |
| `repo_path` | 필수, git 저장소 절대경로(≤1024B). 워커 worktree가 여기서 만들어진다 |
| `default_branch` | 워커 브랜치의 기준(≤100B). `null`이면 저장소의 현재 HEAD |
| `context` | ≤1000B. 무엇인지, 구조, 어디에 뭐가 있는지. 모든 태스크에 공통인 사실 |
| `setup` | 새 checkout을 준비하는 명령 목록(venv, 의존성 설치). 한 줄씩, 합계 ≤500B |
| `test_command` | 테스트 실행 명령, 한 줄, ≤200B |
| `conventions` | 모든 변경이 지킬 규칙, 합계 ≤600B |
| `version`, `created_at`, `updated_at` | 태스크와 같음 |

- 모든 태스크는 프로젝트에 속한다. 태스크의 `project_id`는 생성 시에만 정하고 바꿀 수 없다. 생략하면 `dependents`의 프로젝트를 물려받는다(blocker, 에스컬레이션 태스크). `project_id`도 `dependents`도 없으면 `422 PROJECT_REQUIRED`(field `project_id`). 맞는 프로젝트가 없을 때만 `inbox`를 쓴다(비권장).
- 호환성: 예전처럼 `project_id`·`dependents` 없이 `POST /tasks`를 보내면 이제 422다 (의도된 변경). `claim-next`에서 `project_id` 생략은 예전 "프로젝트 없는 태스크만" 대신 `inbox`를 뜻한다.
- 태스크 ID는 `<KEY>-<n>`이다(아래 Task `id`). 번호는 프로젝트 키마다 1부터 따로 센다.
- 태스크 ID는 대소문자를 가리지 않는다(`ms-12` = `MS-12`). 바뀐 태스크의 옛 ID(`task_aliases` 테이블)도 새 ID로 해석된다. 적용 지점: 경로 `GET/PATCH/DELETE /tasks/{id}`, `GET /tasks/{id}/history`, `POST /tasks/{id}/status`, `POST /tasks/{id}/heartbeat`, 쿼리 `GET /events?task_id=`, 본문 `depends`·`dependents`(생성), `depends`(PATCH). 응답과 저장에는 항상 정식 ID(대문자, 새 ID)만 쓴다. 해석 결과 같은 태스크가 두 번 나오면(`["TK-0008", "MS-8"]`) `422 INVALID_DEPENDS`(field는 입력 필드, message `duplicate task after id resolution: MS-8`). 태스크를 지워도 별칭은 남아 옛 ID로 이력을 볼 수 있다.
- 의존성은 프로젝트를 넘지 않는다. 다른 프로젝트의 태스크를 `depends`·`dependents`로 걸면 `409 CROSS_PROJECT_DEPENDENCY`(`other`에 해당 ID).
- 없는 프로젝트를 쓰면 `422 UNKNOWN_PROJECT`, 같은 ID로 다시 만들면 `409 PROJECT_EXISTS`, 태스크가 남은 프로젝트를 지우면 `409 PROJECT_HAS_TASKS`.
- 프로젝트 변경은 이력(task_events)에 남지 않는다.

### `key`

- `POST /projects`에 `key`가 없거나 형식이 틀리면 `422 VALIDATION_ERROR`(field `key`). `TK`는 `422 VALIDATION_ERROR`(`key TK is reserved`). 다른 프로젝트가 쓰는 키면 `409 PROJECT_KEY_EXISTS`(field `key`, `project_id`에 그 키를 가진 프로젝트). `INBOX`는 `inbox`가 쓰므로 이 규칙으로 막힌다.
- 호환성: 예전처럼 `key` 없이 `POST /projects`를 보내면 이제 422다 (의도된 변경).
- `key`가 생기기 전에 만든 프로젝트는 서버가 시작할 때 키를 한 번 채운다 (`created_at`, `id` 순). `MAO_PROJECT_KEYS`(형식 `id=KEY,id=KEY`)에 있으면 그 값, 없으면 id에서 유도한다: `-`로 나눈 조각이 둘 이상이면 각 첫 글자, 하나면 그 조각 전체를 대문자로 6자까지. 숫자로 시작하면 앞에 `P`, 1자면 뒤에 `X`. `TK`이거나 이미 쓰이면 `2, 3, ...`을 붙인다. 예: `mao-server` -> `MS`, `multi-agent-orchestration` -> `MAO`, `frontend` -> `FRONTE`, `3d-viewer` -> `P3V`. 유도한 키는 `WARNING` 로그로 남는다.
- `MAO_PROJECT_KEYS`의 값이 형식·예약어·중복(`INBOX` 포함) 규칙을 어기면 서버가 시작하지 않는다(`RuntimeError`, DB는 바뀌지 않음). 없는 프로젝트 ID 항목은 경고만 남긴다. 키 채우기는 `version`·`updated_at`을 올리지 않는다. 한 번 채운 뒤에는 env를 무시한다(키는 불변).
- 이 보드의 업그레이드: 위 "마이그레이션과 업그레이드"의 절차를 따른다 (`MAO_PROJECT_KEYS=mao-server=MS,multi-agent-orchestration=MAO`).

### 예약 프로젝트 `inbox`

- 서버가 시작할 때마다 없으면 만든다: `id` `inbox`, `key` `INBOX`, `name` `Inbox`, `repo_path` `""`(저장소 없음), `default_branch` `null`. 어느 프로젝트에도 맞지 않는 태스크용이며 **쓰지 않기를 권한다** (프로젝트를 등록해 거기에 만든다).
- 읽기 전용: `PATCH /projects/inbox`, `DELETE /projects/inbox`는 `409 PROJECT_RESERVED`. `id: "inbox"`로 `POST /projects`하면 `409 PROJECT_EXISTS`.
- `GET /projects` 목록에도 나온다. `repo_path == ""`인 프로젝트는 `inbox`뿐이다 (API는 절대경로만 받는다).
- 사용자가 만든 `inbox` 프로젝트가 있거나 다른 프로젝트가 키 `INBOX`를 쓰고 있으면 서버가 시작하지 않는다(`RuntimeError`). 그 프로젝트를 먼저 옮기거나 지운다.

## Task

| 필드 | 설명 |
|---|---|
| `id` | 서버 발급 `<KEY>-<n>`(프로젝트 키 + 그 키 안의 번호, 0 채움 없음). 예: `MS-1`, `MAO-103`, `INBOX-2`. 삭제돼도 재사용 안 함. 번호는 키에 묶여 있어 프로젝트를 지우고 같은 키로 다시 만들어도 이어서 센다. 입력 형식은 `^[A-Za-z][A-Za-z0-9]{1,5}-\d+$` |
| `former_ids` | **읽기 전용**. 이 태스크로 해석되는 옛 ID 목록(`task_aliases`, ID 순). 보통 `[]` |
| `project_id` | 속한 프로젝트(항상 있음, `null`이 아님). 생성 시에만 지정(위 참고) |
| `status` | `statuses` 테이블의 상태 id (기본값: `WAITING` / `TODO` / `IN_PROGRESS` / `REVIEW` / `PAUSED` / `DONE`). 목록은 `GET /statuses` |
| `status_kind` | **읽기 전용**. `status`의 kind (`waiting` / `ready` / `active` / `review` / `paused` / `done`) |
| `priority` | `CRITICAL` / `HIGH` / `MEDIUM` / `LOW`, 기본 `MEDIUM` |
| `effective_priority` | **읽기 전용**. 실제 순서에 쓰이는 priority (아래 참고) |
| `effective_priority_from` | **읽기 전용**. priority를 물려준 태스크 ID, 자기 값이면 `null` |
| `assignee` | **필수**. 워커(에이전트 이름 또는 역할), ≤64B. 비울 수 없음 |
| `reviewer` | 리뷰할 역할(≤64B). 있으면 complete가 DONE 대신 **REVIEW**로 간다. `null`이면 리뷰 없음 (아래 "리뷰 단계") |
| `review_notes` | **읽기 전용**. 마지막 반려 사유(≤600B). 반려 시 설정, 승인 시 비워짐 |
| `review_rejected_count` | **읽기 전용**. 리뷰에서 반려된 누적 횟수. 승인·reopen해도 초기화되지 않음 |
| `goal` | 필수, 한 줄, ≤150B |
| `context` | ≤600B |
| `input_files` | 절대경로 리스트 |
| `constraints` | 합계 ≤300B |
| `depends` | 이 태스크가 기다리는 태스크 ID (존재해야 함, 자기참조·순환 금지) |
| `dependents` | 이 태스크를 depends로 가진 태스크 (서버가 계산). **생성 시에만 입력 가능**, PATCH 불가 |
| `acceptance_criteria` | 합계 ≤500B |
| `artifacts` | 결과물 위치 리스트. 절대경로 또는 URI(`https://`, `file://`, `s3://` 등), 항목당 ≤1024B, 최대 50개. PATCH 또는 상태 변경 시 함께 저장 |
| `lease_id`, `lease_expires_at` | **읽기 전용**. IN_PROGRESS 또는 리뷰 중(REVIEW) 작업 임대 (아래 참고) |
| `lease_expired_count` | **읽기 전용**. heartbeat 누락으로 회수된 횟수 |
| `version` | 변경마다 +1, 낙관적 잠금용 |
| `created_at`, `updated_at` | UTC ISO-8601 |

바이트는 UTF-8 기준(한글 1자 = 3B). 제한값은 `board/core/config.py`에 있다. 정의되지 않은 필드는 422로 거부한다.

의존성은 `depends` 한 방향만 저장하고 `dependents`는 조회 시 역으로 계산한다. 양쪽을 따로 저장하면 서로 어긋날 수 있기 때문이다.

### 기존 태스크의 선행 작업으로 생성 (blocker 해결용 태스크)

```json
POST /tasks
{ "goal": "MS-7의 API 스펙 확정", "assignee": "spec-writer", "priority": "HIGH", "dependents": ["MS-7"] }
```

- `project_id`를 생략하면 `dependents`의 프로젝트에 만들어진다(위 예는 `MS-7`의 프로젝트, 새 ID도 `MS-<n>`).
- 새 태스크 ID가 `dependents`에 적힌 각 태스크의 `depends` 끝에 추가된다 (각각 `updated` 이벤트, `meta.trigger`에 새 ID).
- 그 태스크들은 TODO였으면 WAITING, IN_PROGRESS였으면 PAUSED가 되고, 새 태스크가 DONE이 되면 다시 TODO로 돌아온다.
- 새 태스크는 자기를 기다리는 태스크의 priority를 물려받으므로(실효 priority), 따로 높이지 않아도 먼저 처리된다.
- 거부되는 경우: 없는 ID(`422 UNKNOWN_DEPENDENT`), DONE 태스크(`409 DEPENDENT_DONE`, 먼저 reopen), REVIEW 태스크(`409 DEPENDENT_IN_REVIEW`, 먼저 승인·반려), 순환(`409 DEPENDENCY_CYCLE`), depends가 이미 가득 찬 태스크(`422 TOO_MANY_DEPENDS`). 실패 시 아무것도 기록되지 않는다.

### 실효 priority (우선순위 역전 방지)

```
effective_priority(T) = max( T.priority, T를 기다리는 DONE이 아닌 모든 태스크의 effective_priority )
```

CRITICAL 태스크가 LOW 선행 작업을 기다리면, 그 선행 작업은 CRITICAL로 취급되어 먼저 처리된다.
사슬을 따라 전파되고(A → B → C이면 C까지), 대기 태스크가 DONE이 되거나 depends에서 빠지면 즉시 원래대로 돌아온다.
저장된 `priority`는 바뀌지 않는다. DONE 태스크는 물려받지 않는다. 다른 워커의 태스크에서도 물려받는다.

## API

| Method | Path | 설명 |
|---|---|---|
| POST | `/projects` | 프로젝트 등록 (`id`, `key`, `name`, `repo_path` 필수) |
| GET | `/projects` | 프로젝트 목록 (ID 순) |
| GET | `/projects/{id}` | 조회 |
| PATCH | `/projects/{id}` | 부분 수정 (`id`·`key` 제외, `expected_version` 지원). `inbox`는 409 |
| DELETE | `/projects/{id}?expected_version=` | 삭제. 태스크가 남아 있거나 `inbox`면 409 |
| GET | `/statuses` | 상태 목록 (`position`, `id` 순) |
| POST | `/statuses` | 상태 추가 `{"id", "kind", "label"?, "description"?, "position"?, "default"?}` → 201 |
| POST | `/statuses/reset` | 본문 없음. 상태·전이를 기본값 파일로 되돌림 → 200 `{"statuses", "transitions"}`. 파일에 없는 상태를 태스크가 쓰면 409 |
| GET | `/statuses/{id}` | 조회 |
| PATCH | `/statuses/{id}` | `{"label"?, "description"?, "position"?, "default"?, "expected_version"?}` (`id`·`kind`는 못 바꿈) |
| DELETE | `/statuses/{id}?expected_version=` | 삭제. 기본 상태거나 태스크가 쓰면 409. 그 상태의 전이도 함께 지워짐 |
| GET | `/transitions` | 전이 목록 (`from_status`의 position, `to_status`의 position, `id` 순) |
| POST | `/transitions` | 전이 추가 `{"id", "from_status", "to_status", "rules"?, "description"?}` → 201 |
| GET | `/transitions/{id}` | 조회 |
| PATCH | `/transitions/{id}` | `{"rules"?, "description"?, "expected_version"?}` (`from_status`·`to_status`는 못 바꿈: 지우고 새로 만든다) |
| DELETE | `/transitions/{id}?expected_version=` | 삭제 |
| POST | `/tasks` | 생성 (`goal`, `assignee` 필수, `project_id` 필수(`dependents`가 있으면 생략 시 상속), 없으면 422 `PROJECT_REQUIRED`). TODO, 미완료 의존성이 있으면 WAITING. `dependents`로 기존 태스크의 선행 작업 지정 가능 |
| GET | `/tasks?status=&kind=&assignee=&priority=&reviewer=&project_id=` | 목록 (생성 순, 필터는 AND). `status`가 `statuses`에 없으면 `422 VALIDATION_ERROR`(`details[0].type = unknown_status`). `kind`는 그 kind의 모든 상태 (예: `?kind=ready&assignee=coder`는 그 워커의 claim 대상) |
| GET | `/tasks/{id}` | 조회 |
| PATCH | `/tasks/{id}` | 부분 수정 (status 제외, assignee는 다른 워커로 변경만 가능) |
| DELETE | `/tasks/{id}?expected_version=` | 삭제. dependents가 있으면 409 |
| POST | `/tasks/{id}/status` | `{"to", "assignee"?, "expected_version"?, "lease_id"?, "lease_seconds"?, "artifacts"?, "review_notes"?}`. `assignee`를 주면 재배정, 생략하면 유지 |
| POST | `/tasks/claim-next` | `{"assignee", "project_id"?}`(생략하면 `inbox`) → 그 프로젝트에서 그 워커의 다음 작업(TODO → IN_PROGRESS) 또는 리뷰(REVIEW, lease만)를 원자적으로 가져감. 없으면 204 |
| GET | `/tasks/{id}/history` | 변경 이력 (삭제된 태스크도 조회 가능) |
| GET | `/events?after=&task_id=&limit=` | 전체 이벤트 피드 (`after`로 폴링) |
| GET | `/board?project_id=` | 상태 id → 태스크 목록. 키는 모든 상태(빈 컬럼 포함), `position` 다음 `id` 순 (기본값: `WAITING, TODO, IN_PROGRESS, REVIEW, PAUSED, DONE`). 컬럼 안은 effective_priority 높은 순, 같으면 생성 순. `project_id`로 한 프로젝트만. 컬럼 label·kind는 `GET /statuses` |
| GET | `/health` | 헬스 체크 |
| POST | `/auth/tokens` | 토큰 발급 `{"name", "scope"}` → 201 `{"id", "name", "scope", "created_at", "last_used_at", "revoked_at", "token"}`. `token`(평문, `mao_` + 43자)은 이 응답에서 한 번만 보인다. `name`은 한 줄, 64바이트 이하, 회수 뒤에도 재사용 불가(409 `TOKEN_NAME_TAKEN`, field `name`). `scope`는 `read`·`write`·`admin`, 그 밖은 422 `VALIDATION_ERROR` |
| GET | `/auth/tokens` | 토큰 목록 (회수된 것 포함, `created_at` 순). `token`·해시는 없음 |
| DELETE | `/auth/tokens/{id}` | 회수(`revoked_at` 설정) → 204. 없거나 이미 회수면 404 `TOKEN_NOT_FOUND` |
| GET | `/auth/whoami` | 현재 주체. `MAO_AUTH=on`: `{"auth": "on", "name", "scope"}`, off: `{"auth": "off", "name": null, "scope": "admin"}` |

- `PATCH`, `DELETE`, 상태 변경 모두 `expected_version`을 주면 버전이 다를 때 `409 VERSION_CONFLICT`.
- `/auth/tokens*`는 `MAO_AUTH=on`이면 `admin` 범위, `/auth/whoami`는 `read`가 필요하다(위 "인증"). off면 토큰 없이 쓸 수 있다.
- 쓰기 요청에 `X-Actor: <이름>` 헤더를 주면 이력의 `actor`로 기록된다 (선택). 같은 assignee(역할)를 여러 인스턴스가 쓸 때 인스턴스 ID를 넣으면 누가 했는지 구분된다.

### 상태 전이

| 상태 | 의미 | 누가 바꾸나 |
|---|---|---|
| `WAITING` | 아직 시작 전, 의존 태스크를 기다리는 중 | 서버 자동 |
| `TODO` | 바로 시작 가능 | |
| `IN_PROGRESS` | 진행 중 | |
| `REVIEW` | 작업 끝, `reviewer`의 리뷰 대기 또는 리뷰 중(lease 있음) | complete 시 서버가 보냄 |
| `PAUSED` | 시작했지만 의존 태스크가 미완료가 되어 멈춤 | 서버 자동 |
| `DONE` | 완료 | |

#### 상태와 전이 정의 (`/statuses`, `/transitions`)

상태와 전이는 DB(`statuses`, `transitions` 테이블)에 있고 API로 고친다. 태스크 생성(kind `ready`의 기본 상태 또는 `waiting` 상태), 의존성 자동 전이(아래, 목표는 kind의 기본 상태), 목록 필터, 보드, 상태 변경, claim-next, lease, 리뷰는 모두 kind와 전이 표를 따른다. 위 표와 아래 설명은 기본값(`board/statuses/defaults.json`)이다. 상태·전이 변경은 이력(`task_events`)에 남지 않는다 (프로젝트와 같음).

- 상태: `id`(`^[A-Z][A-Z0-9_]{0,31}$`), `kind`(`waiting`, `ready`, `active`, `review`, `paused`, `done` 중 하나), `label`(생략하면 `id`), `description`, `position`(생략하면 최댓값 + 10), `default`. `id`·`kind`는 생성 후 못 바꾼다.
- kind마다 기본 상태가 정확히 하나다 (서버의 자동 이동 목표). `waiting`·`paused`는 상태가 하나뿐이라 더 추가하면 `409 KIND_IS_SINGLETON`.
- `default: true`로 만들거나 고치면 같은 kind의 이전 기본 상태가 `default: false`가 된다 (그 행도 version +1). 기본 상태에 `default: false`를 주면 `422 DEFAULT_REQUIRED` (다른 상태를 `true`로 만들어 바꾼다).
- 상태 삭제 순서: 없으면 `404 STATUS_NOT_FOUND` → `expected_version` → 기본 상태면 `409 STATUS_IS_DEFAULT` → 그 상태의 태스크가 있으면 `409 STATUS_IN_USE`(`tasks`에 개수) → 삭제. 그 상태를 쓰는 전이도 함께 지워진다.
- 같은 id의 상태: `409 STATUS_EXISTS`.
- 기본값 되돌리기 `POST /statuses/reset` (본문 없음): 한 쓰기 트랜잭션에서 두 테이블을 비우고 시작 시 시드와 같은 파일(`MAO_STATUS_DEFAULTS`)·검증으로 다시 넣는다 (모두 version 1). 태스크는 옮기거나 고치지 않는다. 파일에 없는 상태를 쓰는 태스크가 있으면 `409 STATUS_IN_USE`(`statuses`에 그 상태 id 목록), 파일이 잘못되었으면 `500 INVALID_STATUS_DEFAULTS`이고 둘 다 아무것도 바꾸지 않는다. 응답은 `{"statuses": [...], "transitions": [...]}` (목록 API와 같은 순서).
- 전이: `id`(`^[a-z][a-z0-9_-]{0,31}$`), `from_status`, `to_status`(같아도 됨), `rules`(`review_gate`, `approve`, `reject`, `resubmit`), `description`. 없는 상태면 `422 UNKNOWN_STATUS`(field, `status`에 값), 없는 전이면 `404 TRANSITION_NOT_FOUND`, 같은 `id`나 같은 `(from_status, to_status)`가 있으면 `409 TRANSITION_EXISTS`.
- kind `waiting`/`paused`로 들어가거나 `waiting`에서 나가는 전이, `paused`에서 `ready`가 아닌 kind로 가는 전이는 `422 AUTOMATIC_STATUS` (서버가 자동으로 옮기는 상태). 규칙이 맞지 않는 kind 사이에 있으면 `422 RULE_NOT_APPLICABLE`(`rule`에 이름; `review_gate`는 active→done, `approve`는 review→done, `reject`는 review→ready, `resubmit`은 ready→review).
- 개수 상한: 상태 32개(`422 TOO_MANY_STATUSES`), 전이 128개(`422 TOO_MANY_TRANSITIONS`).

수동 전이 (`POST /tasks/{id}/status`)는 `transitions` 표에 `(현재 상태, to)` 행이 있어야 한다. 처리 순서:

1. `expected_version`, `lease_id` 펜싱
2. `to`가 없는 상태면 `422 VALIDATION_ERROR` (`details[0] = {"field": "to", "type": "unknown_status", ...}`)
3. `to`의 kind가 `waiting`/`paused`면 `409 INVALID_TRANSITION`
4. 현재 kind가 `waiting`이거나, `paused`인데 `to`가 kind `ready`가 아니면 `409 DEPENDENCIES_NOT_DONE`(`pending` 포함)
5. 표에 행이 없으면 `409 INVALID_TRANSITION`
6. kind `review`가 아닌 상태에서 kind `review` 상태로 가는데 `reviewer`가 없으면 `409 NO_REVIEWER`
7. 규칙 검사(아래), 최종 상태 결정(`review_gate`, 그리고 목표 kind가 `ready`인데 미완료 의존성이 있으면 `waiting` 상태로), 값 반영

전이 규칙(`rules`):

| 규칙 | kind | 검사 | 효과 |
|---|---|---|---|
| `review_gate` | active → done | | `reviewer`가 있으면 kind `review`의 기본 상태로 간다 (이벤트 `meta.reviewer`) |
| `approve` | review → done | | `review_notes`를 비움 |
| `reject` | review → ready | `review_notes` 필수(`422 REVIEW_NOTES_REQUIRED`) | `review_notes` 저장, `review_rejected_count` +1, 차단기(아래) |
| `resubmit` | ready → review | `artifacts` 없으면 `409 NOTHING_TO_REVIEW` | `review_notes`를 비움, `meta = {"resubmitted": true, "reviewer": ...}` |

`review_notes`는 `reject` 규칙이 있는 전이에서만 보낼 수 있다(`422 REVIEW_NOTES_NOT_ALLOWED`).
kind `active`가 아닌 상태에서 `active` 상태로 들어가면 새 lease가 생긴다. `active` 상태끼리 옮기면 lease를 유지하고, `lease_seconds`를 주면 만료 시각만 다시 잡는다. kind `done` 경계를 넘으면 이 태스크를 기다리는 태스크의 대기 상태를 다시 맞춘다.

기본 전이 9개:

- `TODO → IN_PROGRESS`: start
- `IN_PROGRESS → DONE`: complete. `reviewer`가 있으면 **REVIEW**가 된다
- `IN_PROGRESS → TODO`: release. 같은 워커의 대기열로 돌아감
- `PAUSED → TODO`: 멈춘 태스크 release. WAITING이 됨
- `DONE → TODO`: reopen, assignee 유지. 미완료 의존성이 있으면 WAITING이 됨
- `REVIEW → DONE`: 승인. `review_notes`를 비움
- `REVIEW → TODO`: 반려. `review_notes` **필수**(없으면 `422 REVIEW_NOTES_REQUIRED`), 같은 assignee에게 돌아감. 미완료 의존성이 있으면 WAITING
- `REVIEW → REVIEW`: 잡은 리뷰를 반납(lease만 지우고 리뷰 대기열에 남음)
- `TODO → REVIEW`: 재제출. 이미 한 작업을 워커 없이 다시 리뷰에 올린다. `reviewer`(없으면 `409 NO_REVIEWER`)와 `artifacts`(없으면 `409 NOTHING_TO_REVIEW`)가 있어야 한다. 마지막 반려의 `review_notes`를 비운다(이력에는 남음). 이벤트 `meta`에 `{"resubmitted": true}`

그 밖에는 REVIEW로 직접 바꿀 수 없다(`INVALID_TRANSITION`).

어떤 전이에서도 assignee는 비워지지 않는다(재배정은 가능). `to: TODO`는 "시작 전 상태로"라는 뜻이며, 의존성이 남아 있으면 서버가 WAITING으로 보낸다.
WAITING·PAUSED로 직접 바꾸려 하면 `INVALID_TRANSITION`, 이 상태에서 다른 상태로 가려 하면 `DEPENDENCIES_NOT_DONE`(`pending` 포함).

자동 전이 규칙: DONE이 아닌 태스크의 `depends` 중 하나라도 DONE이 아니면

- TODO·WAITING이던 태스크는 **WAITING**
- IN_PROGRESS·PAUSED이던 태스크는 **PAUSED**

이 되고, 모두 DONE이 되면 **TODO**로 돌아가 같은 워커의 `claim-next` 대기열에 들어간다.
(정확히는 kind 기준이다: DONE은 kind `done`의 모든 상태, TODO는 kind `ready`의 기본 상태, WAITING·PAUSED는 kind `waiting`·`paused`의 상태. 새 태스크도 미완료 의존성이 없으면 kind `ready`의 기본 상태로 만들어진다.)

- 계기: 생성, `depends` 수정, 의존 대상이 DONE이 되거나 DONE에서 벗어날 때(reopen)
- DONE·REVIEW 태스크는 의존 대상이 reopen되거나 `depends`가 바뀌어도 그대로 둔다(작업은 끝났으므로). 다시 해야 하면 명시적으로 reopen·반려한다.
- 반대로 REVIEW는 DONE이 **아니다**. REVIEW 태스크를 기다리는 태스크는 승인될 때까지 WAITING에 머문다.
- 서버 시작 시 전체 태스크에 대해 규칙을 다시 맞춘다.

### claim-next

- 대상: kind `ready`인 상태(기본값 `TODO`, 어느 것이든)이고 `assignee`가 요청한 값과 같은 태스크(→ kind `active`의 기본 상태 + lease), 그리고 kind `review`인 상태(기본값 `REVIEW`)이고 `reviewer`가 요청한 값과 같으며 아직 아무도 잡지 않은(lease 없음) 태스크. 다른 워커의 태스크는 절대 주지 않는다.
- 프로젝트: `project_id`를 주면 그 프로젝트의 태스크만, 생략하면 `inbox` 프로젝트의 태스크만 준다. 다른 프로젝트의 태스크는 절대 주지 않는다(워커 worktree는 한 저장소의 것이므로). 없는 프로젝트면 `422 UNKNOWN_PROJECT`.
- 리뷰를 가져가면 상태는 REVIEW 그대로이고 lease만 생긴다(`claimed` 이벤트, `meta.stage = "review"`). assignee는 바뀌지 않는다.
- 순서: effective_priority 높은 것 → 오래된 것(생성 순. ID 문자열 순이 아니다)
- assignee는 개별 에이전트 이름이어도 되고 역할(`coder`, `reviewer` 등)이어도 된다. 역할로 쓰면 같은 역할의 인스턴스 여럿이 한 대기열을 나눠 가진다.
- 동시 호출: SQLite 쓰기 잠금(`BEGIN IMMEDIATE`)으로 직렬화되어 같은 태스크를 두 인스턴스가 받을 수 없다 (`tests/test_concurrency.py`)

### 작업 임대 (lease / heartbeat)

IN_PROGRESS가 되거나(claim-next 또는 `to: IN_PROGRESS`) 리뷰를 가져가면 서버가 `lease_id`와 만료 시각을 준다. 기본 600초, `lease_seconds`로 10~86400초 지정.

```
POST /tasks/claim-next        {"assignee": "coder", "project_id": "mao-server", "lease_seconds": 300}   → lease_id 포함 태스크
POST /tasks/{id}/heartbeat    {"lease_id": "...", "lease_seconds": 300}     → 만료 연장
POST /tasks/{id}/status       {"to": "DONE", "lease_id": "...", "artifacts": ["C:/out/report.md"]}
```

- 만료되면 서버가 kind `active` 상태의 태스크를 kind `ready`의 기본 상태(기본값 TODO)로 돌리고(assignee 유지, `lease_expired_count` +1, `lease_expired` 이벤트) 같은 역할의 다른 인스턴스가 가져갈 수 있다. 리뷰 중(kind `review`) 만료되면 상태 그대로 lease만 지워져 다른 reviewer가 가져갈 수 있다.
- 만료 검사: 모든 쓰기 요청 직전 + 백그라운드 주기(`MAO_LEASE_SWEEP_SECONDS`, 기본 5초). 쓰기 요청이 에러로 실패해도(예: 늦은 heartbeat의 `LEASE_LOST`) 만료 처리는 반영된다.
- `lease_id`는 펜싱 토큰이다. 회수된 뒤 늦게 돌아온 인스턴스가 heartbeat나 상태 변경에 옛 `lease_id`를 보내면 `409 LEASE_LOST` → 작업을 중단해야 한다.
- 상태 변경에서 `lease_id`는 선택이다(사람·오케스트레이터는 생략 가능). 에이전트는 항상 보내는 것을 권장한다.
- heartbeat는 kind `active`/`review` 상태에서 `lease_id`가 맞을 때만 된다. version을 올리지 않고 이력도 남기지 않는다.
- kind `active`가 아닌 상태로 바뀌면 lease는 사라진다(IN_PROGRESS → DONE·REVIEW·TODO·PAUSED, REVIEW → DONE·TODO·REVIEW).

### 리뷰 단계

```
TODO ─claim─▶ IN_PROGRESS ─complete─▶ REVIEW ─approve─▶ DONE
  ▲                                     │
  └──────── reject(review_notes) ───────┘     (reviewer가 없으면 complete가 바로 DONE)
```

```
POST /tasks                    {"goal": "...", "project_id": "mao-server", "assignee": "coder", "reviewer": "reviewer"}
POST /tasks/claim-next         {"assignee": "coder", "project_id": "mao-server"}      → IN_PROGRESS + lease
POST /tasks/MS-1/status        {"to": "DONE", "lease_id": "...", "artifacts": [...]}   → REVIEW
POST /tasks/claim-next         {"assignee": "reviewer", "project_id": "mao-server"}   → REVIEW + lease
POST /tasks/MS-1/status        {"to": "DONE", "lease_id": "..."}                        → 승인, DONE
POST /tasks/MS-1/status        {"to": "TODO", "lease_id": "...", "review_notes": "..."} → 반려, coder에게
```

- 리뷰는 별도 태스크가 아니라 같은 태스크의 한 단계다. 결과물은 같은 태스크의 `artifacts`에 있고, 승인할 때 `artifacts`를 보내지 않으면 그대로 유지된다.
- DONE = 리뷰까지 통과. 그래서 이 태스크를 기다리는 태스크는 리뷰 승인 전에 풀리지 않는다.
- 리뷰 중인 태스크에는 blocker를 추가할 수 없다(`409 DEPENDENT_IN_REVIEW`). 반려하거나 반납한다.
- 오케스트레이터·사람은 lease 없이 승인·반려·재제출할 수 있다.

#### 반복 반려 차단기

coder와 reviewer가 끝없이 주고받지 않도록, 반려가 `MAO_REVIEW_MAX_REJECTIONS`(기본 3)의 배수 번째(3, 6, 9...)가 되면 서버가 멈춘다.

- 반려는 평소처럼 기록되고(`review_notes`, `review_rejected_count`), 그 `status_changed` 이벤트의 `meta`에 `{"escalated": true, "rejections": N}`.
- 서버가 **에스컬레이션 태스크**를 자동으로 만든다 (actor `system`, blocker 생성과 같은 방식):
  `goal = "Resolve repeated review rejection of <id>"`, `assignee = MAO_ESCALATION_ASSIGNEE`(기본 `human`), `context` = 상황 요약 + 마지막 `review_notes`(600B에서 자름), `dependents = [<id>]`. 프로젝트는 반려된 태스크의 것을 물려받아 ID도 그 키로 나온다(`MS-<n>`).
- 반려된 태스크는 그 태스크를 `depends`에 갖게 되어 **WAITING**이 된다. 에스컬레이션 태스크가 DONE이 되면 다시 TODO로 돌아와 같은 assignee가 이어서 한다.
- 에스컬레이션을 처리하는 쪽(오케스트레이터·사람)이 원인에 맞게 고른다: 스펙·수용 기준 보강(`update_task`), 쪼개기, 다른 역할로 재배정, 리뷰를 무시하고 승인. 그 뒤 에스컬레이션 태스크를 DONE으로.
- 지금 결과물을 그대로 인정하는 경우: 에스컬레이션을 DONE으로 → 원래 태스크를 재제출(`TODO → REVIEW`) → 승인(`REVIEW → DONE`). 워커를 다시 돌리지 않는다. 재제출만 하고 승인하지 않으면 reviewer가 다시 본다.
- `MAO_ESCALATION_ASSIGNEE`는 claim하는 워커가 아니어도 된다(`human`이면 오케스트레이터가 보드에서 보고 사용자에게 전달).

### 이력 이벤트

`created`, `updated`, `status_changed`, `claimed`, `waiting`, `paused`, `ready`(WAITING·PAUSED → TODO), `lease_expired`, `deleted`, `id_changed`(시작 시 TK- ID 전환, 위 "마이그레이션과 업그레이드").
lease 정보는 `changes`가 아니라 `meta`(`lease_id`, `lease_expires_at`)에 기록된다.
`changes`는 `{필드: [이전, 이후]}`이고, `meta`에는 대기 원인(`trigger`: 계기가 된 태스크 등, `pending`: 미완료 의존성)이 담긴다.
`token`(추가 필드)은 이벤트를 만든 요청의 인증 토큰 이름이다(`MAO_AUTH=on`). `MAO_AUTH=off`, lease 만료(`lease_expired`), 시작 시 마이그레이션 이벤트는 `null`이고, 컬럼이 생기기 전 이벤트도 `null`이다. `actor`는 그대로 `X-Actor` 자기 신고 이름이다. 예전 DB는 시작할 때 `task_events.token` 컬럼이 추가된다(`board/core/db.py` `_add_event_token`, `user_version`은 그대로).

### 에러 형식

```json
{ "error": { "code": "DEPENDENCIES_NOT_DONE", "message": "task is PAUSED; dependencies not done: MS-1", "pending": ["MS-1"] } }
```

## MCP 래퍼

이 API를 MCP 도구로 감싼 stdio 서버(`mao_mcp`)는 Multi-Agent-Orchestration의 `mao_mcp/`에 있다. 도구·환경 변수·lease 처리는 그쪽 `docs/mcp.md`.

## 다음 작업

- [x] 변경 이력 로그
- [x] claim-next API
- [x] depends 일관성 정책 (WAITING / PAUSED 상태)
- [x] priority와 실효 priority(우선순위 역전 방지)
- [x] assignee 필수화
- [x] 작업 임대(lease/heartbeat), 결과물 위치(artifacts) (`tests/test_lease.py`)
- [ ] 역할(worker) 등록과 assignee 검증
- [x] MCP 서버 래핑 (Multi-Agent-Orchestration `mao_mcp/`)
- [x] 프로젝트 등록과 프로젝트별 태스크·claim (`tests/test_projects.py`)
- [ ] claim-next long-poll/SSE
- [ ] 웹 보드 UI
