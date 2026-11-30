# 클라우드 배포: 보드 서버, 정적 대시보드, 서버 내장 인증

상태: 제안 (MS-12). 대상 저장소: MAO-server, MAO-dashboard, Multi-Agent-Orchestration.

## 1. 문제

- 보드는 로컬 Docker에서만 돈다. `docker-compose.yml`은 `127.0.0.1`에만 포트를 열고, 주석과 README "실행"이 "API에 인증이 없으므로 외부 노출 금지"라고 한다. 배포 후에는 에이전트 팀, MCP 래퍼, 디스패처가 네트워크로 보드에 붙어야 한다.
- 인증이 없다. `board/core/deps.py`의 `_actor`는 `X-Actor`를 그대로 믿고(자기 신고), `board/main.py` `create_app`에 인증·CORS 미들웨어가 없다.
- MCP 래퍼는 `MAO_TOKEN`이 있으면 `Authorization: Bearer`를 보내지만 서버가 무시한다 (Multi-Agent-Orchestration `docs/mcp.md` "환경 변수", `mao_mcp/client.py` `MaoClient.__init__`).
- 대시보드는 Vite 프록시(`/api`)로 같은 출처만 쓴다 (MAO-dashboard `docs/design/ui.md` 1절, `src/api/client.ts` `buildUrl`). 다른 출처에서 정적 호스팅하면 CORS와 토큰이 필요하다.
- 데이터는 로컬 named volume `mao-server_mao-data`의 SQLite(`/data/mao.db`, WAL)에만 있고 백업이 없다.

## 2. 현재 동작

| 위치 | 하는 일 |
|---|---|
| `board/core/config.py` | `MAO_DB_PATH`, `MAO_HOST`, `MAO_PORT` 등 env 설정. 인증·CORS 설정 없음 |
| `board/main.py` `create_app` | 라우터 4개, `/health`, `ApiError` 핸들러, lease sweep. 미들웨어 없음 |
| `board/core/deps.py` `_actor`/`Actor` | `X-Actor`(<=64B)를 이력 actor로 기록 |
| `board/core/db.py` `SCHEMA`, `Database` | SQLite, WAL, `task_events.actor`; 기동 시 컬럼 추가 패턴(`projects.key`) |
| `board/tasks/events.py` `record` | 이력 한 줄(`actor`) 기록 |
| `board/core/errors.py` `ApiError` | `{"error": {code, message, field?}}` |
| `Dockerfile` | python:3.13-slim, `/data` volume, `/health` healthcheck, `python -m board` |
| `docker-compose.yml` | 루프백 포트, volume `mao-data` |
| `tests/core/test_packaging.py` | Dockerfile/compose가 코드와 맞는지 검사 |
| README "실행", "MCP 래퍼" | 루프백 전용, 인증 없음 |
| MAO `mao_mcp/config.py` `Settings.from_env` | `MAO_URL`, `MAO_ACTOR`, `MAO_TOKEN` |
| MAO `mao_mcp/client.py` `MaoClient`, `MaoError.from_response` | Bearer 헤더 전송, 에러 본문의 `code`를 그대로 씀 (401/403도 처리됨, 재시도 안 함) |
| MAO `.mcp.json` | `MAO_URL`, `MAO_ACTOR`만 넘김 (`MAO_TOKEN` 없음) |
| MAO `docs/design/dispatcher.md` 5.x "다른 기계" | 원격 보드는 `MAO_URL`+`MAO_TOKEN`, `repo_path`는 `[repo_map]`으로 덮어씀 |
| DASH `docs/design/ui.md` 1절, `src/api/client.ts` | `/api` 프록시, GET만, "인증 없음, 루프백 전용" |

## 3. 선택지

### 3.1 DB

- **A. SQLite + 영구 볼륨, 인스턴스 1개, Litestream 복제.** 코드 변경 없음(`sqlite3` 직결, `PRAGMA user_version` 마이그레이션 그대로). 쓰기는 단일 프로세스라 수평 확장 불가, 배포 중 수 초 중단. Litestream이 WAL을 S3 호환 저장소로 연속 복제해 복구 지점이 초 단위.
- **B. 관리형 Postgres.** 다중 인스턴스, 관리형 백업. 대신 `board/core/db.py`, 모든 SQL(`?` 자리표시자, `PRAGMA`, `user_version`), 테스트 픽스처를 다시 써야 하고 DB 비용이 든다. 지금 부하(팀 몇 개, 10초 폴링)에는 과하다.
- **C. SQLite + 볼륨 스냅샷만.** 가장 단순. 복구 지점이 하루 단위, 제공자마다 기능이 다름.

### 3.2 인증

- **A. 서버 내 API 토큰(범위 read/write/admin), DB에 해시 저장, 관리 API.** 에이전트·MCP·대시보드 모두 Bearer 한 방식. 쿠키가 없어 CSRF 없음. 토큰 회수 가능. 대시보드는 사용자가 read 토큰을 붙여 넣는다.
- **B. env로 주는 고정 토큰 목록.** 코드 최소. 토큰 추가·회수마다 재배포, 누가 썼는지 기록 어려움.
- **C. 로그인(OIDC/GitHub OAuth) + 세션 쿠키.** 사람에게 편함. 교차 출처 쿠키(SameSite=None), CSRF, 외부 IdP 설정이 필요하고 에이전트용 토큰은 따로 있어야 한다. "별도 인증 서비스 없이"에 비해 무겁다.

### 3.3 대시보드 연결

- **A. 별도 출처 정적 호스팅 + CORS + Bearer.** 사용자 결정과 일치.
- **B. 같은 도메인 경로 라우팅(`/api` -> 서버).** CORS 불필요하나 CDN·프록시 설정이 제공자에 묶인다.

## 4. 결정

- DB: **3.1 A**. SQLite를 영구 볼륨 `/data`에 두고 인스턴스는 정확히 1개, Litestream으로 S3 호환 버킷에 복제(Q2). Postgres는 다중 인스턴스가 필요해질 때 다시 본다.
- 인증: **3.2 A**. `MAO_AUTH=on`일 때만 강제하고 기본은 `off`라 로컬 compose·테스트·기존 클라이언트는 그대로다.
- 대시보드: **3.3 A**. `MAO_CORS_ORIGINS`에 정적 출처를 정확히 적는다. 쿠키 없음.
- TLS는 플랫폼이 끝내고 서버는 내부 HTTP 그대로.
- 서버 제공자: **Render**(Q1 답). 유료 웹 서비스 `starter`, `frankfurt`, Docker 런타임, 영구 디스크 1GB `/data`, `render.yaml` Blueprint. DB는 그대로 SQLite + Litestream(R2). 5절은 제공자 중립이고 제공자에 묶인 것은 `render.yaml`과 README "Render"뿐이다.

## 5. 명세

### 5.1 배포 구성

```
에이전트 팀/디스패처/MCP ──HTTPS + Bearer──▶ [TLS 종료] ─HTTP─▶ mao-server (1개) ── /data/mao.db (볼륨)
브라우저(대시보드, 정적 출처) ──HTTPS + Bearer + CORS──┘                          └─ Litestream ─▶ S3 호환 버킷
```

- 인스턴스 1개 고정(자동 확장 끔). 배포는 "멈춘 뒤 시작"(겹치는 두 인스턴스가 같은 DB를 쓰지 않게).
- `/health`는 인증 없이 열려 있어 플랫폼 헬스체크가 쓴다.

### 5.2 새 환경 변수 (README "실행"에 추가)

| 이름 | 기본 | 의미 |
|---|---|---|
| `MAO_AUTH` | `off` | `on`이면 5.4 규칙 강제. 그 외 값이면 기동 실패 `RuntimeError("MAO_AUTH must be on or off")` |
| `MAO_ADMIN_TOKEN` | 없음 | 부트스트랩 admin 토큰(DB에 저장 안 함). 있으면 32자 이상, 아니면 기동 실패 |
| `MAO_CORS_ORIGINS` | 빈 값 | 쉼표 구분 정확한 출처(`https://board.example.com`). 비면 CORS 미들웨어 없음(지금 동작). `*`는 기동 실패 |
| `LITESTREAM_REPLICA_URL` 외 | 없음 | 5.8 (이미지 진입점만 읽음, 서버 코드는 모름) |

기동 검사: `MAO_AUTH=on`인데 `MAO_ADMIN_TOKEN`도 없고 회수 안 된 admin 토큰도 DB에 없으면 `RuntimeError("MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token")`.

### 5.3 토큰

- 테이블 `api_tokens`(`board/core/db.py` `SCHEMA`에 `CREATE TABLE IF NOT EXISTS`): `id TEXT PK`(`tok_` + 8 hex), `name TEXT NOT NULL UNIQUE`(한 줄, <=64B, 회수 후에도 재사용 불가), `scope TEXT NOT NULL CHECK (scope IN ('read','write','admin'))`, `hash TEXT NOT NULL UNIQUE`(전체 토큰 문자열의 SHA-256 hex), `created_at`, `last_used_at NULL`, `revoked_at NULL`.
- 토큰 문자열: `mao_` + `secrets.token_urlsafe(32)`. 생성 응답에서 한 번만 보여 준다. 평문은 저장하지 않는다.
- 범위 포함관계: `admin` ⊃ `write` ⊃ `read`.
- `MAO_ADMIN_TOKEN`은 `hmac.compare_digest`로 비교하고 주체 이름은 `admin-env`, 범위 `admin`.
- `last_used_at`은 토큰마다 60초에 한 번만 쓴다(프로세스 메모리에 마지막 기록 시각).

### 5.4 요청 검사 (`MAO_AUTH=on`)

`board/auth/` 패키지의 HTTP 미들웨어(`@app.middleware("http")` 방식; 동기 엔드포인트까지 contextvar가 전달됨을 확인함). 순서: 경로가 공개면 통과 -> `Authorization: Bearer <t>` 파싱 -> 토큰 조회 -> 필요 범위 비교.

- 공개: `GET /health`, `/docs`, `/redoc`, `/openapi.json`(Q4), `OPTIONS`(CORS preflight).
- 필요 범위: `/auth/tokens*` 전부 `admin`; `GET /auth/whoami` `read`; `/statuses*`, `/transitions*`의 쓰기 메서드 `admin`; 그 밖 `GET`/`HEAD` `read`, `POST`/`PATCH`/`PUT`/`DELETE` `write`.
- 실패 응답(지금 에러 형식, 헤더 `WWW-Authenticate: Bearer`):
  - 헤더 없음·형식 틀림: 401 `{"error": {"code": "UNAUTHORIZED", "message": "missing bearer token"}}`
  - 모르는·회수된 토큰: 401 `UNAUTHORIZED`, `"invalid token"`
  - 범위 부족: 403 `{"error": {"code": "FORBIDDEN", "message": "needs scope write"}}`
- 통과하면 주체 `{name, scope}`를 `request.state.principal`과 contextvar(`board/auth/context.py`)에 둔다.
- `MAO_AUTH=off`: 검사 없음, `Authorization`은 무시(지금과 같음). 주체는 None. `/auth/*` API는 토큰 없이 쓸 수 있다.
- `X-Actor`는 그대로 자기 신고 이름이다(호환). 누가 인증했는지는 5.7.

### 5.5 토큰 관리 API (`board/auth/api.py`)

- `POST /auth/tokens` `{"name": "team-a", "scope": "write"}` -> 201
  `{"id": "tok_3f9a1c2e", "name": "team-a", "scope": "write", "created_at": "2026-11-29T10:00:00Z", "last_used_at": null, "revoked_at": null, ...}` 와 `token` 필드(평문 토큰: `mao_` 접두사 + 43자, 이 응답에서 한 번만 보인다)
  에러: 409 `TOKEN_NAME_TAKEN`(field `name`), 422 검증(`Strict` 모델, 모르는 필드·범위 거부).
- `GET /auth/tokens` -> 200 위 객체의 배열(`token` 없음, 해시 없음), `created_at` 순.
- `DELETE /auth/tokens/{id}` -> 204, `revoked_at` 설정. 없거나 이미 회수: 404 `TOKEN_NOT_FOUND`.
- `GET /auth/whoami` -> `{"auth": "on", "name": "dashboard-jh", "scope": "read"}`; off면 `{"auth": "off", "name": null, "scope": "admin"}`.
- 시각 형식은 `board/core/clock.py` `fmt_time`.

### 5.6 CORS

`MAO_CORS_ORIGINS`가 있으면 Starlette `CORSMiddleware`: `allow_origins`=목록, `allow_methods`=GET, POST, PATCH, DELETE, `allow_headers`=Authorization, Content-Type, X-Actor, `allow_credentials=False`, `max_age=600`. 인증 미들웨어보다 **바깥**에 둬서 preflight가 인증 없이 답하고 401/403에도 CORS 헤더가 붙게 한다.

### 5.7 이력에 인증 주체 기록

- `task_events`에 `token TEXT NULL` 컬럼 추가(기동 시 `PRAGMA table_info`로 없으면 `ALTER TABLE`, `projects.key`와 같은 방식). `user_version`은 그대로.
- `board/tasks/events.py` `record`가 contextvar의 주체 이름을 넣는다. lease sweep·마이그레이션·`MAO_AUTH=off`는 null.
- `Event` 모델(`board/tasks/models.py`)에 `token: str | None` 추가(필드 추가만).

### 5.8 이미지와 백업

- `Dockerfile`에 Litestream 바이너리(버전 고정)와 `deploy/litestream.yml`, 진입점 `deploy/entrypoint.sh`를 넣는다. 진입점: `LITESTREAM_REPLICA_URL`이 없으면 `exec python -m board`(지금과 같음). 있으면 `litestream restore -if-db-not-exists -if-replica-exists /data/mao.db` 후 `exec litestream replicate -exec "python -m board"`.
- 비밀: `LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY`.
- `scripts/backup_db.py SRC DST`: `sqlite3` backup API로 일관된 복사본(5.12, 수동 백업). 실행 중에도 안전.
- 로컬 compose는 바꾸지 않는다(백업 env 없음 = 지금 동작). `tests/core/test_packaging.py`를 새 진입점에 맞춘다.

### 5.9 TLS

플랫폼 관리형 인증서(HTTPS 강제, HTTP->HTTPS 리디렉트). Render가 TLS를 끝내고 컨테이너의 8000(`PORT`)으로 넘긴다. 서버 포트는 공개망에 직접 열지 않는다.

### 5.10 비밀 관리

| 비밀 | 어디에 |
|---|---|
| `MAO_ADMIN_TOKEN`, Litestream 키 | 제공자 secret 저장소(Render 서비스 env, `render.yaml`의 `sync: false`). 저장소·이미지에 넣지 않음 |
| 팀/디스패처 `MAO_TOKEN` (write) | 실행 기계의 사용자 env 또는 CI secret. `.mcp.json`에는 `${MAO_TOKEN:-}` 참조만 |
| 대시보드 read 토큰 | 사용자 브라우저 저장소(Q3). 빌드에 넣지 않음 |
| 배포 자격 | 없음(Render가 GitHub 연결로 직접 빌드) |

토큰은 팀마다 하나(`name`=팀 이름)로 발급해 회수 단위를 작게 한다. 부트스트랩 후 `POST /auth/tokens`로 admin 토큰을 만들고 `MAO_ADMIN_TOKEN`은 지워도 된다.

### 5.11 CI/CD (GitHub Actions, 저장소는 모두 `github.com/devjhwan`)

- MAO-server `.github/workflows/ci.yml`: PR·push에서 `pip install -e .[dev]` + `pytest -q`. 배포 작업은 없다: Render가 `main`을 직접 빌드하고 `autoDeployTrigger: checksPass`로 테스트 통과 뒤에만 배포하며, `healthCheckPath: /health`가 통과해야 새 배포로 넘어간다.
- MAO-dashboard: PR에서 lint·test·build, `main` push에서 `VITE_API_BASE`(Actions variable)로 빌드해 Cloudflare Worker(정적 자산, Q1)에 배포.
- 배포는 `main`만. 롤백은 Render의 이전 배포로 Rollback(DB 마이그레이션은 앞으로만 가므로, 배포 전 5.12의 백업 스크립트로 복사본을 남긴다).

### 5.12 로컬 보드 데이터 옮기기 (README 절차로)

1. 진행 중 작업(lease가 있는 태스크)을 끝내거나 돌려놓고 MCP 세션·디스패처를 멈춘다.
2. `docker compose stop`, 그다음 볼륨에서 DB를 꺼낸다: `docker run --rm -v mao-server_mao-data:/data -v <로컬 폴더>:/out python:3.13-slim python /out/backup_db.py /data/mao.db /out/mao.db` (스크립트를 `<로컬 폴더>`에 복사해 둔다).
3. Render 서비스를 만들기 전에 로컬에서 이미지로 `litestream replicate`를 돌려 `mao.db`를 R2 복제본으로 올린다. 빈 디스크로 처음 뜰 때 진입점의 `litestream restore -if-db-not-exists`가 그것을 `/data/mao.db`로 내려받는다(Render 디스크에 직접 파일을 복사하지 않는다). 이미 빈 DB로 띄웠다면 새 복제 경로로 올리고, 디스크의 DB를 지운 뒤 그 경로로 재배포한다.
4. `MAO_AUTH=on`, `MAO_ADMIN_TOKEN`으로 기동, 로그에서 마이그레이션·시드 결과 확인, `GET /board` 결과가 로컬과 같은지 비교.
5. 토큰 발급: 팀마다 write, 대시보드 사용자마다 read.
6. 프로젝트 `repo_path`는 로컬 Windows 경로다. 클라우드 실행 기계의 클론 경로로 `PATCH /projects/{id}` 하거나 디스패처 `[repo_map]`을 쓴다(Q5). 옛 `git+file://` 아티팩트는 이력이라 그대로 둔다.
7. 로컬 compose는 지우지 않고 멈춰 둔다(되돌릴 곳).

### 5.13 클라이언트

- MCP/디스패처: 환경변수 `MAO_URL`은 `https://<보드 도메인>`, `MAO_TOKEN`은 write 범위 토큰. `.mcp.json`의 `env`에 `MAO_TOKEN` 항목을 추가하고, 값은 셸의 같은 이름 환경변수를 참조한다(없으면 빈 문자열, 기존 `MAO_URL` 항목과 같은 형식). `docs/mcp.md`의 "서버는 아직 무시" 문구를 고친다. 401/403은 `MaoError` 코드 `UNAUTHORIZED`/`FORBIDDEN`으로 그대로 나온다.
- 대시보드: `VITE_API_BASE`(기본 `/api`, dev 프록시 유지)로 `buildUrl` 앞부분을 정한다. 저장된 토큰이 있으면 모든 요청에 `Authorization: Bearer`. 토큰 화면: 붙여 넣기 -> `GET /auth/whoami`로 확인 -> 저장. 401이면 토큰을 지우고 토큰 화면으로, 403은 에러 표시. "토큰 지우기" 버튼. `docs/design/ui.md` 1절의 "인증 없음, 루프백 전용, CORS 불필요"를 고친다.

### 5.14 호환성

- 엔드포인트·필드는 추가만(`/auth/*`, `Event.token`). 기본 `MAO_AUTH=off`라 로컬 compose·테스트·`tests/board_fixtures.py` 복사본은 그대로 동작한다.
- `MAO_AUTH=on`에서 `/statuses`, `/transitions` 쓰기는 admin 필요(MCP는 쓰지 않음, `mao_mcp/client.py` 확인).

## 6. 구현 계획

순서: 1 -> 2 -> 3 -> 4 -> 5 -> 6 (MAO-server, README/INDEX를 공유해 직렬), 7 -> 8 (MAO-dashboard), 9 (Multi-Agent-Orchestration). 7과 9는 1과 병렬 가능(다른 저장소).

### Step 1: MAO-server: bearer-token auth with read/write/admin scopes is enforced when MAO_AUTH=on
- depends: none
- files: MAO-server: board/auth/__init__.py, board/auth/middleware.py, board/auth/service.py, board/auth/context.py, board/core/config.py, board/core/db.py, board/main.py, tests/auth/test_auth.py, README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.2 (MAO_AUTH, MAO_ADMIN_TOKEN, startup checks), 5.3 (api_tokens table, hashing, last_used_at throttle) and 5.4 (public paths, scope map, 401/403 bodies, principal in request.state and contextvar). Tests may insert tokens via board/auth/service.py directly. README "실행": new env vars and auth section.
- constraints: MAO_AUTH defaults to off and then behaves exactly as today. No endpoint removed or renamed. Do not store plaintext tokens. No CORS here (Step 3).
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes; tests cover: off ignores headers, on: /health public, 401 missing/invalid/revoked, 403 scope (write on POST /tasks, admin on POST /statuses), MAO_ADMIN_TOKEN works, each startup RuntimeError in 5.2.

### Step 2: MAO-server: /auth/tokens create/list/revoke and /auth/whoami work
- depends: 1
- files: MAO-server: board/auth/api.py, board/auth/models.py, board/auth/service.py, board/main.py, tests/auth/test_tokens_api.py, README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.5 on top of Step 1's table and service. Token shown once on create; list never returns token or hash. Revoked token gets 401 on the next request. Document endpoints and error codes in README "API".
- constraints: Use Strict models from board/core/models.py and ApiError. Names stay unique after revoke. No changes to existing routes.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes; tests: 201 shape incl. token, 409 TOKEN_NAME_TAKEN, 422 bad scope, list without token/hash, DELETE 204 then 404 TOKEN_NOT_FOUND, revoked token -> 401, whoami on and off, non-admin -> 403 on /auth/tokens.

### Step 3: MAO-server: CORS for exact origins from MAO_CORS_ORIGINS, outside auth
- depends: 2
- files: MAO-server: board/core/config.py, board/main.py, tests/auth/test_cors.py, README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.6 and the MAO_CORS_ORIGINS row of 5.2. CORS middleware must wrap the auth middleware so preflight passes without a token and 401/403 responses carry CORS headers.
- constraints: Empty MAO_CORS_ORIGINS = no CORS middleware (today's behavior). `*` fails startup. allow_credentials stays False.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes; tests: preflight from listed origin 200 with headers and no token, unlisted origin gets no allow-origin, 401 response has allow-origin, empty env adds no CORS headers, `*` raises RuntimeError.

### Step 4: MAO-server: history events record the authenticated token name
- depends: 3
- files: MAO-server: board/core/db.py, board/tasks/events.py, board/tasks/models.py, tests/auth/test_event_token.py, README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.7: add task_events.token at startup like projects.key, fill it in events.record from the contextvar of board/auth/context.py, expose Event.token. README "이력 이벤트": new field.
- constraints: Add only; actor stays as sent in X-Actor. Do not bump PRAGMA user_version. Lease sweep and MAO_AUTH=off write null.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes; tests: with auth on a POST /tasks event has token = token name in /tasks/{id}/history and /events; auth off -> null; an old DB without the column starts and gets it.

### Step 5: MAO-server: image runs with optional Litestream replication and a backup script
- depends: 4
- files: MAO-server: Dockerfile, deploy/entrypoint.sh, deploy/litestream.yml, scripts/backup_db.py, tests/core/test_packaging.py, tests/scripts/test_backup_db.py, README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.8. Without LITESTREAM_REPLICA_URL the container behaves as today. README: new "클라우드 배포" section with 5.1, 5.9, 5.10 and the 5.12 migration steps. Replica URL scheme follows the bucket chosen in open question Q2; if Q2 is "snapshots only", skip Litestream files and keep the backup script.
- constraints: Pin the Litestream version. Do not change docker-compose.yml behavior or the mao-data volume. No secrets in files.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes; test_packaging checks entrypoint and copied paths; backup test copies a live WAL DB and the copy opens with all tables; `docker build .` succeeds and `docker compose up` still answers /health.

### Step 6: MAO-server: CI runs tests, pushes the image to GHCR and deploys main to the provider

(완료 뒤 바뀜: Q1 답이 Render라서 GHCR·VM 배포를 지우고 `render.yaml`로 Render가 `main`을 빌드·배포한다.)
- depends: 5
- files: MAO-server: .github/workflows/ci.yml, provider config (e.g. fly.toml, per Q1), README.md, INDEX.md
- context: Implement docs/design/deploy.md 5.11 and 5.1 (one instance, stop-then-start, volume at /data, health check /health). Provider is open question Q1: needs the user's answer before starting. Secrets come from GitHub Actions secrets and the provider secret store (5.10).
- constraints: Deploy only from main. No secrets in the repo. Autoscaling off, max one instance.
- acceptance_criteria: workflow passes on a PR (tests only); a main push builds and pushes ghcr image and deploys; post-deploy step gets 200 from https://<domain>/health; README lists the required secrets.

### Step 7: MAO-dashboard: configurable API base and bearer token login screen work
- depends: none
- files: MAO-dashboard: src/api/client.ts, src/api/client.test.ts, src/api/hooks.ts, src/api/token.ts, src/pages/TokenPage.tsx, src/routes.tsx, src/vite-env.d.ts, docs/design/ui.md, README.md, INDEX.md
- context: Implement MAO-server docs/design/deploy.md 5.13 (dashboard part). VITE_API_BASE defaults to /api so the dev proxy keeps working. Token storage per open question Q3 (default localStorage). Server contract: 5.4 error codes and 5.5 GET /auth/whoami.
- constraints: Still read-only: GET only. Components keep using hooks, not fetch. Never bake a token into the build.
- acceptance_criteria: `npm test` and `npm run build` pass; tests: base URL from env, Authorization header when a token is stored and absent otherwise, 401 clears the token and shows the token page, whoami check on save, 403 shows an error.

### Step 8: MAO-dashboard: CI builds and deploys the static site to a Cloudflare Worker
- depends: 7
- files: MAO-dashboard: .github/workflows/ci.yml, Cloudflare Worker config (static assets with SPA fallback, per Q1), README.md, INDEX.md
- context: Implement MAO-server docs/design/deploy.md 5.11 (dashboard part). Dashboard host (Q1): a Cloudflare Worker serving static assets, not Cloudflare Pages. VITE_API_BASE is the board's https URL from an Actions variable; that origin must be in the server's MAO_CORS_ORIGINS (5.6).
- constraints: No tokens or secrets in the build output. Deploy only from main.
- acceptance_criteria: PR runs lint, test and build; main push deploys; deep links (e.g. /tasks/X) load via SPA fallback; README lists the variable and secrets.

### Step 9: Multi-Agent-Orchestration: MCP passes MAO_TOKEN and docs describe the authenticated board
- depends: none
- files: Multi-Agent-Orchestration: .mcp.json, docs/mcp.md, tests/test_agents.py (if it checks .mcp.json), README.md
- context: Implement MAO-server docs/design/deploy.md 5.13 (MCP part): add a MAO_TOKEN entry to .mcp.json env that references the shell variable of the same name, empty default, same form as the MAO_URL entry; docs/mcp.md: server enforces Bearer when MAO_AUTH=on, UNAUTHORIZED/FORBIDDEN codes, remote MAO_URL example. Client code already sends the header (mao_mcp/client.py MaoClient).
- constraints: No token values in any file. Do not change tool names or behavior.
- acceptance_criteria: `.venv\Scripts\python -m pytest -q` passes; .mcp.json is valid JSON with MAO_TOKEN; docs/mcp.md no longer says the server ignores the token.

## 7. 열린 질문

- **Q1. 클라우드 제공자 (서버, 정적 호스트).** **답(서버): Render** 유료 `starter`(0.5 CPU, 512MB), `frankfurt`, Docker, 디스크 1GB `/data`, SQLite + Litestream(R2) 유지(`render.yaml`). 이유: Oracle Always Free(A1)는 용량이 없어 VM을 만들 수 없었고(그래서 VM + Caddy 배포 파일은 지웠다), Render는 TLS·secret 저장소·GitHub 연결 빌드를 주므로 VM 운영, SSH 배포, 이미지 레지스트리가 필요 없다. 디스크가 붙으면 인스턴스 1개·멈춘 뒤 시작이 강제되어 5.1과 맞는다. **답(대시보드 호스트): Cloudflare Worker**(정적 자산, Workers static assets). Cloudflare Pages가 아니다: 대시보드는 정적 자산만 올린 Worker로 배포하고, SPA fallback도 Worker의 자산 설정으로 한다(Step 8). 처음 선택지: (a) Fly.io: 볼륨, 자동 TLS, secret 저장소, `flyctl deploy`, 소액. (b) Railway/Render: 쉬운 UI, 볼륨은 유료 요금제. (c) VM(Hetzner, Lightsail) + Docker + Caddy: 가장 싸고 자유롭지만 OS 관리. 정적 호스트: Cloudflare Pages / GitHub Pages / Netlify. **추천: Fly.io + Cloudflare Pages.** Step 6, 8, 5.12의 3번이 이 답에 달림.
- **Q2. 백업.** (a) Litestream -> S3 호환 버킷(R2, S3, B2). (b) 볼륨 스냅샷만. **추천: (a) + Cloudflare R2.** Step 5가 달림.
- **Q3. 대시보드 토큰 저장.** (a) localStorage(재방문 편함). (b) sessionStorage(탭 닫으면 사라짐, XSS 노출 시간 짧음). read 토큰이라 피해가 제한적이므로 **추천: (a)**. Step 7.
- **Q4. `/docs`, `/openapi.json` 공개?** 데이터는 없고 스키마만 보인다. **추천: 공개.** 숨기려면 5.4 공개 목록에서 빼면 된다(Step 1).
- **Q5. 에이전트 팀이 클라우드 어디서 도는가.** 이 문서 범위 밖이지만 `repo_path`(5.12의 6번)와 실행 기계의 토큰 배포가 달림. **추천:** 별도 설계(러너 VM 또는 CI 러너 + 디스패처 `[repo_map]`).
