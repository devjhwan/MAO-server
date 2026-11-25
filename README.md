# MAO-server

멀티 에이전트 오케스트레이션용 로컬 태스크 보드 서버 (FastAPI + SQLite).
인증 없이 `127.0.0.1`에서만 동작한다.

## 실행

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m app          # http://127.0.0.1:8000, API 문서: /docs
.\.venv\Scripts\python.exe -m pytest       # 테스트
```

환경 변수: `MAO_DB_PATH`(기본 `data/mao.db`), `MAO_HOST`, `MAO_PORT`.
DB는 SQLite 파일이며 별도 DB 서버가 필요 없다.

### Docker

```powershell
docker compose up -d --build     # http://127.0.0.1:8000
docker compose logs -f
docker compose down              # 데이터 유지
docker compose down -v           # 데이터(볼륨)까지 삭제
```

- 호스트의 `127.0.0.1`에만 포트를 연다 (인증이 없으므로 외부 노출 금지). 포트 변경: `$env:MAO_PORT=9000; docker compose up -d`
- DB는 named volume `mao-data`(컨테이너 `/data/mao.db`)에 저장되어 재시작·재빌드 후에도 유지된다.

## Task

| 필드 | 설명 |
|---|---|
| `id` | 서버 발급 `TK-0001`, 삭제돼도 재사용 안 함 |
| `status` | `WAITING` / `TODO` / `IN_PROGRESS` / `PAUSED` / `DONE` |
| `priority` | `CRITICAL` / `HIGH` / `MEDIUM` / `LOW`, 기본 `MEDIUM` |
| `effective_priority` | **읽기 전용**. 실제 순서에 쓰이는 priority (아래 참고) |
| `effective_priority_from` | **읽기 전용**. priority를 물려준 태스크 ID, 자기 값이면 `null` |
| `assignee` | **필수**. 워커(에이전트 이름 또는 역할), ≤64B. 비울 수 없음 |
| `goal` | 필수, 한 줄, ≤150B |
| `context` | ≤600B |
| `input_files` | 절대경로 리스트 |
| `constraints` | 합계 ≤300B |
| `depends` | 이 태스크가 기다리는 태스크 ID (존재해야 함, 자기참조·순환 금지) |
| `dependents` | 이 태스크를 depends로 가진 태스크 (서버가 계산). **생성 시에만 입력 가능**, PATCH 불가 |
| `acceptance_criteria` | 합계 ≤500B |
| `artifacts` | 결과물 위치 리스트. 절대경로 또는 URI(`https://`, `file://`, `s3://` 등), 항목당 ≤1024B, 최대 50개. PATCH 또는 상태 변경 시 함께 저장 |
| `lease_id`, `lease_expires_at` | **읽기 전용**. IN_PROGRESS 동안의 작업 임대 (아래 참고) |
| `lease_expired_count` | **읽기 전용**. heartbeat 누락으로 회수된 횟수 |
| `version` | 변경마다 +1, 낙관적 잠금용 |
| `created_at`, `updated_at` | UTC ISO-8601 |

바이트는 UTF-8 기준(한글 1자 = 3B). 제한값은 `app/config.py`에 있다. 정의되지 않은 필드는 422로 거부한다.

의존성은 `depends` 한 방향만 저장하고 `dependents`는 조회 시 역으로 계산한다. 양쪽을 따로 저장하면 서로 어긋날 수 있기 때문이다.

### 기존 태스크의 선행 작업으로 생성 (blocker 해결용 태스크)

```json
POST /tasks
{ "goal": "TK-0007의 API 스펙 확정", "assignee": "spec-writer", "priority": "HIGH", "dependents": ["TK-0007"] }
```

- 새 태스크 ID가 `dependents`에 적힌 각 태스크의 `depends` 끝에 추가된다 (각각 `updated` 이벤트, `meta.trigger`에 새 ID).
- 그 태스크들은 TODO였으면 WAITING, IN_PROGRESS였으면 PAUSED가 되고, 새 태스크가 DONE이 되면 다시 TODO로 돌아온다.
- 새 태스크는 자기를 기다리는 태스크의 priority를 물려받으므로(실효 priority), 따로 높이지 않아도 먼저 처리된다.
- 거부되는 경우: 없는 ID(`422 UNKNOWN_DEPENDENT`), DONE 태스크(`409 DEPENDENT_DONE`, 먼저 reopen), 순환(`409 DEPENDENCY_CYCLE`), depends가 이미 가득 찬 태스크(`422 TOO_MANY_DEPENDS`). 실패 시 아무것도 기록되지 않는다.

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
| POST | `/tasks` | 생성 (`goal`, `assignee` 필수). TODO, 미완료 의존성이 있으면 WAITING. `dependents`로 기존 태스크의 선행 작업 지정 가능 |
| GET | `/tasks?status=&assignee=&priority=` | 목록 (ID 순) |
| GET | `/tasks/{id}` | 조회 |
| PATCH | `/tasks/{id}` | 부분 수정 (status 제외, assignee는 다른 워커로 변경만 가능) |
| DELETE | `/tasks/{id}?expected_version=` | 삭제. dependents가 있으면 409 |
| POST | `/tasks/{id}/status` | `{"to", "assignee"?, "expected_version"?}`. `assignee`를 주면 재배정, 생략하면 유지 |
| POST | `/tasks/claim-next` | `{"assignee"}` → 그 워커의 다음 태스크를 원자적으로 IN_PROGRESS로. 없으면 204 |
| GET | `/tasks/{id}/history` | 변경 이력 (삭제된 태스크도 조회 가능) |
| GET | `/events?after=&task_id=&limit=` | 전체 이벤트 피드 (`after`로 폴링) |
| GET | `/board` | 컬럼별 보기 (컬럼 안은 effective_priority 높은 순, 같으면 ID 순) |
| GET | `/health` | 헬스 체크 |

- `PATCH`, `DELETE`, 상태 변경 모두 `expected_version`을 주면 버전이 다를 때 `409 VERSION_CONFLICT`.
- 쓰기 요청에 `X-Actor: <이름>` 헤더를 주면 이력의 `actor`로 기록된다 (선택). 같은 assignee(역할)를 여러 인스턴스가 쓸 때 인스턴스 ID를 넣으면 누가 했는지 구분된다.

### 상태 전이

| 상태 | 의미 | 누가 바꾸나 |
|---|---|---|
| `WAITING` | 아직 시작 전, 의존 태스크를 기다리는 중 | 서버 자동 |
| `TODO` | 바로 시작 가능 | |
| `IN_PROGRESS` | 진행 중 | |
| `PAUSED` | 시작했지만 의존 태스크가 미완료가 되어 멈춤 | 서버 자동 |
| `DONE` | 완료 | |

수동 전이 (`POST /tasks/{id}/status`):

- `TODO → IN_PROGRESS`: start
- `IN_PROGRESS → DONE`: complete
- `IN_PROGRESS → TODO`: release. 같은 워커의 대기열로 돌아감
- `PAUSED → TODO`: 멈춘 태스크 release. WAITING이 됨
- `DONE → TODO`: reopen, assignee 유지. 미완료 의존성이 있으면 WAITING이 됨

어떤 전이에서도 assignee는 비워지지 않는다(재배정은 가능). `to: TODO`는 "시작 전 상태로"라는 뜻이며, 의존성이 남아 있으면 서버가 WAITING으로 보낸다.
WAITING·PAUSED로 직접 바꾸려 하면 `INVALID_TRANSITION`, 이 상태에서 다른 상태로 가려 하면 `DEPENDENCIES_NOT_DONE`(`pending` 포함).

자동 전이 규칙: DONE이 아닌 태스크의 `depends` 중 하나라도 DONE이 아니면

- TODO·WAITING이던 태스크는 **WAITING**
- IN_PROGRESS·PAUSED이던 태스크는 **PAUSED**

이 되고, 모두 DONE이 되면 **TODO**로 돌아가 같은 워커의 `claim-next` 대기열에 들어간다.

- 계기: 생성, `depends` 수정, 의존 대상이 DONE이 되거나 DONE에서 벗어날 때(reopen)
- DONE 태스크는 의존 대상이 reopen돼도 그대로 둔다. 다시 해야 하면 명시적으로 reopen한다.
- 서버 시작 시 전체 태스크에 대해 규칙을 다시 맞춘다. 예전 `BLOCKED` 값은 IN_PROGRESS에서 왔으면 PAUSED, 아니면 WAITING으로 바뀐다.

### claim-next

- 대상: `status = TODO`이고 `assignee`가 요청한 값과 같은 태스크만. 다른 워커의 태스크는 절대 주지 않는다.
- 순서: effective_priority 높은 것 → 오래된 것(ID 순)
- assignee는 개별 에이전트 이름이어도 되고 역할(`coder`, `reviewer` 등)이어도 된다. 역할로 쓰면 같은 역할의 인스턴스 여럿이 한 대기열을 나눠 가진다.
- 동시 호출: SQLite 쓰기 잠금(`BEGIN IMMEDIATE`)으로 직렬화되어 같은 태스크를 두 인스턴스가 받을 수 없다 (`tests/test_concurrency.py`)

### 작업 임대 (lease / heartbeat)

IN_PROGRESS가 되면(claim-next 또는 `to: IN_PROGRESS`) 서버가 `lease_id`와 만료 시각을 준다. 기본 600초, `lease_seconds`로 10~86400초 지정.

```
POST /tasks/claim-next        {"assignee": "coder", "lease_seconds": 300}   → lease_id 포함 태스크
POST /tasks/{id}/heartbeat    {"lease_id": "...", "lease_seconds": 300}     → 만료 연장
POST /tasks/{id}/status       {"to": "DONE", "lease_id": "...", "artifacts": ["C:/out/report.md"]}
```

- 만료되면 서버가 TODO로 돌리고(assignee 유지, `lease_expired_count` +1, `lease_expired` 이벤트) 같은 역할의 다른 인스턴스가 가져갈 수 있다.
- 만료 검사: 모든 쓰기 요청 직전 + 백그라운드 주기(`MAO_LEASE_SWEEP_SECONDS`, 기본 5초). 쓰기 요청이 에러로 실패해도(예: 늦은 heartbeat의 `LEASE_LOST`) 만료 처리는 반영된다.
- `lease_id`는 펜싱 토큰이다. 회수된 뒤 늦게 돌아온 인스턴스가 heartbeat나 상태 변경에 옛 `lease_id`를 보내면 `409 LEASE_LOST` → 작업을 중단해야 한다.
- 상태 변경에서 `lease_id`는 선택이다(사람·오케스트레이터는 생략 가능). 에이전트는 항상 보내는 것을 권장한다.
- heartbeat는 version을 올리지 않고 이력도 남기지 않는다.
- IN_PROGRESS를 벗어나면(DONE·TODO·PAUSED) lease는 사라진다.

### 이력 이벤트

`created`, `updated`, `status_changed`, `claimed`, `waiting`, `paused`, `ready`(WAITING·PAUSED → TODO), `lease_expired`, `deleted`.
lease 정보는 `changes`가 아니라 `meta`(`lease_id`, `lease_expires_at`)에 기록된다.
`changes`는 `{필드: [이전, 이후]}`이고, `meta`에는 대기 원인(`trigger`: 계기가 된 태스크 등, `pending`: 미완료 의존성)이 담긴다.

### 에러 형식

```json
{ "error": { "code": "DEPENDENCIES_NOT_DONE", "message": "task is PAUSED; dependencies not done: TK-0001", "pending": ["TK-0001"] } }
```

## 다음 작업

- [x] 변경 이력 로그
- [x] claim-next API
- [x] depends 일관성 정책 (WAITING / PAUSED 상태)
- [x] priority와 실효 priority(우선순위 역전 방지)
- [x] assignee 필수화
- [x] 작업 임대(lease/heartbeat), 결과물 위치(artifacts) (`tests/test_lease.py`)
- [ ] 역할(worker) 등록과 assignee 검증
- [ ] MCP 서버 래핑, claim-next long-poll/SSE
- [ ] 웹 보드 UI
