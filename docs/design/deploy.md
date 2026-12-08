# 클라우드 배포: 보드 서버, 정적 대시보드, 서버 내장 인증

현재 배포 명세. 대상 저장소: MAO-server, MAO-dashboard, Multi-Agent-Orchestration. 운영 절차는 README "클라우드 배포". 절 번호(4, 5.x, Q1-Q5)는 코드 주석과 README가 가리키므로 유지한다.

## 4. 결정

- DB: SQLite를 영구 볼륨 `/data`에 두고 인스턴스는 정확히 1개, Litestream으로 S3 호환 버킷에 복제(Q2). Postgres는 다중 인스턴스가 필요해질 때 다시 본다.
- 인증: 서버 안의 API 토큰(범위 read/write/admin, DB에는 해시만). `MAO_AUTH=on`일 때만 강제하고 기본은 `off`라 로컬 compose·테스트는 토큰 없이 돈다.
- 대시보드: 별도 출처의 정적 호스팅. `MAO_CORS_ORIGINS`에 그 출처를 정확히 적는다. 쿠키 없음.
- TLS는 플랫폼이 끝내고 서버는 내부 HTTP 그대로.
- 서버 제공자: **Render**(Q1 답). 유료 웹 서비스 `starter`, `frankfurt`, Docker 런타임, 영구 디스크 1GB `/data`, `render.yaml` Blueprint. DB는 그대로 SQLite + Litestream(R2). 5절은 제공자 중립이고 제공자에 묶인 것은 `render.yaml`과 README "Render"뿐이다.

## 5. 명세

### 5.1 배포 구성

```
에이전트 팀/MCP ──────────HTTPS + Bearer──▶ [TLS 종료] ─HTTP─▶ mao-server (1개) ── /data/mao.db (볼륨)
브라우저(대시보드, 정적 출처) ──HTTPS + Bearer + CORS──┘                          └─ Litestream ─▶ S3 호환 버킷
```

- 인스턴스 1개 고정(자동 확장 끔). 배포는 "멈춘 뒤 시작"(겹치는 두 인스턴스가 같은 DB를 쓰지 않게).
- `/health`는 인증 없이 열려 있어 플랫폼 헬스체크가 쓴다.

### 5.2 새 환경 변수 (README "실행"에 추가)

| 이름 | 기본 | 의미 |
|---|---|---|
| `MAO_AUTH` | `off` | `on`이면 5.4 규칙 강제. 그 외 값이면 기동 실패 `RuntimeError("MAO_AUTH must be on or off")` |
| `MAO_ADMIN_TOKEN` | 없음 | 부트스트랩 admin 토큰(DB에 저장 안 함). 있으면 32자 이상, 아니면 기동 실패 |
| `MAO_CORS_ORIGINS` | 빈 값 | 쉼표 구분 정확한 출처(`https://board.example.com`). 비면 CORS 미들웨어 없음. `*`는 기동 실패 |
| `LITESTREAM_REPLICA_URL` 외 | 없음 | 5.8 (이미지 진입점만 읽음, 서버 코드는 모름) |

기동 검사: `MAO_AUTH=on`인데 `MAO_ADMIN_TOKEN`도 없고 회수 안 된 admin 토큰도 DB에 없으면 `RuntimeError("MAO_AUTH=on needs MAO_ADMIN_TOKEN or an admin token")`.

### 5.3 토큰

- 테이블 `api_tokens`(`board/core/db.py` `SCHEMA`에 `CREATE TABLE IF NOT EXISTS`): `id TEXT PK`(`tok_` + 8 hex), `name TEXT NOT NULL UNIQUE`(한 줄, <=64B, 회수 후에도 재사용 불가), `scope TEXT NOT NULL CHECK (scope IN ('read','write','admin'))`, `hash TEXT NOT NULL UNIQUE`(전체 토큰 문자열의 SHA-256 hex), `kind TEXT NOT NULL DEFAULT 'agent' CHECK (kind IN ('human','agent'))`(`docs/design/workflow-model.md` 10), `created_at`, `last_used_at NULL`, `revoked_at NULL`.
- 토큰 문자열: `mao_` + `secrets.token_urlsafe(32)`. 생성 응답에서 한 번만 보여 준다. 평문은 저장하지 않는다.
- 범위 포함관계: `admin` ⊃ `write` ⊃ `read`.
- `MAO_ADMIN_TOKEN`은 `hmac.compare_digest`로 비교하고 주체 이름은 `admin-env`, 범위 `admin`, 종류 `human`.
- `last_used_at`은 토큰마다 60초에 한 번만 쓴다(프로세스 메모리에 마지막 기록 시각).

### 5.4 요청 검사 (`MAO_AUTH=on`)

`board/auth/` 패키지의 HTTP 미들웨어(`@app.middleware("http")` 방식; 동기 엔드포인트까지 contextvar가 전달됨을 확인함). 순서: 경로가 공개면 통과 -> `Authorization: Bearer <t>` 파싱 -> 토큰 조회 -> 필요 범위 비교.

- 공개: `GET /health`, `/docs`, `/docs/oauth2-redirect`, `/redoc`, `/openapi.json`(Q4), `OPTIONS`(CORS preflight).
- 필요 범위: `/auth/tokens*` 전부 `admin`; `GET /auth/whoami` `read`; 그 밖 `GET`/`HEAD` `read`, `POST`/`PATCH`/`PUT`/`DELETE` `write`.
- 실패 응답(공통 에러 형식, 헤더 `WWW-Authenticate: Bearer`):
  - 헤더 없음·형식 틀림: 401 `{"error": {"code": "UNAUTHORIZED", "message": "missing bearer token"}}`
  - 모르는·회수된 토큰: 401 `UNAUTHORIZED`, `"invalid token"`
  - 범위 부족: 403 `{"error": {"code": "FORBIDDEN", "message": "needs scope write"}}`
- 통과하면 주체 `{name, scope, kind}`를 `request.state.principal`과 contextvar(`board/auth/context.py`)에 둔다.
- `MAO_AUTH=off`: 검사 없음, `Authorization`은 무시. 주체는 None. `/auth/*` API는 토큰 없이 쓸 수 있다.
- `X-Actor`는 자기 신고 이름이다. 누가 인증했는지는 5.7.

### 5.5 토큰 관리 API (`board/auth/api.py`)

- `POST /auth/tokens` `{"name": "team-a", "scope": "write", "kind": "agent"}`(`kind` 생략 = `agent`) -> 201
  `{"id": "tok_3f9a1c2e", "name": "team-a", "scope": "write", "kind": "agent", "created_at": "2026-11-29T10:00:00Z", "last_used_at": null, "revoked_at": null, ...}` 와 `token` 필드(평문 토큰: `mao_` 접두사 + 43자, 이 응답에서 한 번만 보인다)
  에러: 409 `TOKEN_NAME_TAKEN`(field `name`), 422 검증(`Strict` 모델, 모르는 필드·범위 거부).
- `GET /auth/tokens` -> 200 위 객체의 배열(`token` 없음, 해시 없음), `created_at` 순.
- `DELETE /auth/tokens/{id}` -> 204, `revoked_at` 설정. 없거나 이미 회수: 404 `TOKEN_NOT_FOUND`.
- `GET /auth/whoami` -> `{"auth": "on", "name": "dashboard-jh", "scope": "read", "kind": "human"}`; off면 `{"auth": "off", "name": null, "scope": "admin", "kind": "human"}`.
- 시각 형식은 `board/core/clock.py` `fmt_time`.

### 5.6 CORS

`MAO_CORS_ORIGINS`가 있으면 Starlette `CORSMiddleware`: `allow_origins`=목록, `allow_methods`=GET, POST, PUT, PATCH, DELETE, `allow_headers`=Authorization, Content-Type, X-Actor, `allow_credentials=False`, `max_age=600`. 인증 미들웨어보다 **바깥**에 둬서 preflight가 인증 없이 답하고 401/403에도 CORS 헤더가 붙게 한다.

### 5.7 이력에 인증 주체 기록

- `events.token TEXT NULL`: `board/events/service.py` `record`가 contextvar의 주체 이름을 넣는다. 시작 시 작업·정리 작업·`MAO_AUTH=off`는 null.
- `Event` 응답에 `token: str | None`.

### 5.8 이미지와 백업

- `Dockerfile`에 Litestream 바이너리(버전 고정)와 `deploy/litestream.yml`, 진입점 `deploy/entrypoint.sh`를 넣는다.
- 컨테이너는 root로 시작하고, 진입점이 `/data` 아래의 DB 디렉터리를 `mao` 소유로 만든 뒤 모든 명령을 `mao` 권한으로 실행한다(자세한 규칙은 README "이미지와 Litestream 복제").
- `LITESTREAM_REPLICA_URL`이 없으면 `python -m board`. 있으면 `litestream restore -if-db-not-exists -if-replica-exists` 후 `litestream replicate -exec "python -m board"`.
- 비밀: `LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY`.
- `scripts/backup_db.py SRC DST`: `sqlite3` backup API로 일관된 복사본(5.12, 수동 백업). 실행 중에도 안전.
- 로컬 compose에는 백업 env가 없다(복제 안 함).

### 5.9 TLS

플랫폼 관리형 인증서(HTTPS 강제, HTTP->HTTPS 리디렉트). Render가 TLS를 끝내고 컨테이너의 8000(`PORT`)으로 넘긴다. 서버 포트는 공개망에 직접 열지 않는다.

### 5.10 비밀 관리

| 비밀 | 어디에 |
|---|---|
| `MAO_ADMIN_TOKEN`, Litestream 키 | 제공자 secret 저장소(Render 서비스 env, `render.yaml`의 `sync: false`). 저장소·이미지에 넣지 않음 |
| 팀 `MAO_TOKEN` (write) | 실행 기계의 사용자 env 또는 CI secret. `.mcp.json`에는 `${MAO_TOKEN:-}` 참조만 |
| 대시보드 사용자 토큰 | 사용자 브라우저 저장소(Q3). 빌드에 넣지 않음 |
| 배포 자격 | 없음(Render가 GitHub 연결로 직접 빌드) |

토큰은 팀마다 하나(`name`=팀 이름)로 발급해 회수 단위를 작게 한다. 부트스트랩 후 `POST /auth/tokens`로 admin 토큰을 만들고 `MAO_ADMIN_TOKEN`은 지워도 된다.

### 5.11 CI/CD (GitHub Actions, 저장소는 모두 `github.com/devjhwan`)

- MAO-server `.github/workflows/ci.yml`: PR·push에서 `pip install -e .[dev]` + `pytest -q`. 배포 작업은 없다: Render가 `main`을 직접 빌드하고 `autoDeployTrigger: checksPass`로 테스트 통과 뒤에만 배포하며, `healthCheckPath: /health`가 통과해야 새 배포로 넘어간다.
- MAO-dashboard: PR에서 lint·test·build, `main` push에서 `VITE_API_BASE`(Actions variable)로 빌드해 Cloudflare Worker(정적 자산, Q1)에 배포.
- 배포는 `main`만. 롤백은 Render의 이전 배포로 Rollback(DB 마이그레이션은 앞으로만 가므로, 배포 전 5.12의 백업 스크립트로 복사본을 남긴다).

### 5.12 로컬 보드 데이터 옮기기 (명령은 README "로컬 보드 데이터 옮기기")

1. 진행 중 작업을 끝내거나 멈추고 에이전트 세션(MCP)을 닫는다.
2. `docker compose stop` 후 `scripts/backup_db.py`로 볼륨에서 DB를 꺼낸다.
3. Render 서비스를 만들기 전에 로컬에서 이미지로 `litestream replicate`를 돌려 `mao.db`를 R2 복제본으로 올린다. 빈 디스크로 처음 뜰 때 진입점이 그것을 `/data/mao.db`로 내려받는다(Render 디스크에 직접 파일을 복사하지 않는다).
4. `MAO_AUTH=on`, `MAO_ADMIN_TOKEN`으로 기동하고 로그에서 마이그레이션 결과를 확인한 뒤 `GET /workflows?include_legacy=true`가 로컬과 같은지 비교한다.
5. 토큰 발급: 에이전트에는 write(`kind: agent`), 대시보드 사용자에는 write(`kind: human`, 승인 버튼용).
6. 프로젝트 저장소 경로(`repos[].path`)는 바꾸지 않는다. 에이전트 팀이 로컬에서 돈다(Q5).
7. 로컬 compose는 지우지 않고 멈춰 둔다(되돌릴 곳).

### 5.13 클라이언트

- MCP: 환경변수 `MAO_URL`은 `https://<보드 도메인>`, `MAO_TOKEN`은 write 범위 토큰. `.mcp.json`은 셸의 환경변수를 참조만 한다. 401/403의 코드는 `UNAUTHORIZED`/`FORBIDDEN`.
- 대시보드: `VITE_API_BASE`(기본 `/api`, dev 프록시)로 API 주소를 정하고, 저장한 토큰을 `Authorization: Bearer`로 보낸다. `GET /auth/whoami`로 토큰을 확인한다. 사람 전용 동작에는 `kind: human` 토큰이 필요하다.

## 7. 정한 것

- **Q1. 클라우드 제공자.** 서버는 **Render** 유료 `starter`(0.5 CPU, 512MB), `frankfurt`, Docker, 디스크 1GB `/data`(`render.yaml`). TLS·secret 저장소·GitHub 연결 빌드를 주므로 VM 운영, SSH 배포, 이미지 레지스트리가 필요 없고, 디스크가 붙으면 인스턴스 1개·멈춘 뒤 시작이 강제되어 5.1과 맞는다. 대시보드는 **Cloudflare Worker**(정적 자산, SPA fallback). Cloudflare Pages가 아니다.
- **Q2. 백업.** Litestream -> Cloudflare R2.
- **Q3. 대시보드 토큰 저장.** 브라우저 localStorage. 빌드에 넣지 않는다.
- **Q4. `/docs`, `/openapi.json`.** 공개(데이터 없이 스키마만 보인다).
- **Q5. 에이전트가 도는 곳.** 로컬에서 돌고 `MAO_URL`만 클라우드 주소로 바꾼다.
