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

환경 변수: `MAO_DB_PATH`(기본 `data/mao.db`), `MAO_HOST`, `MAO_PORT`, `MAO_LEASE_SWEEP_SECONDS`(기본 5), `MAO_REVIEW_MAX_REJECTIONS`(기본 3, 0이면 끔), `MAO_ESCALATION_ASSIGNEE`(기본 `human`).
DB는 SQLite 파일이며 별도 DB 서버가 필요 없다. 스키마 마이그레이션은 없다: 스키마가 바뀌면 DB 파일을 지우고 새로 만든다.

### 코드 구조

```
app/
  main.py            앱 생성, 에러 응답, lease 정리 백그라운드 작업
  config.py          포트·경로·필드 제한값
  fields.py          검증되는 필드 타입 (바이트 제한, 한 줄, 절대경로 ...)
  models.py          API 요청/응답 모델
  db.py              SQLite 스키마, 트랜잭션
  api/               HTTP 라우트 (deps.py: 트랜잭션·X-Actor, tasks.py, projects.py)
  service/           도메인 로직
    common.py        상태 상수, 시계, 공용 헬퍼
    queries.py       조회 (실효 priority, 보드, 이력)
    graph.py         행 쓰기, 의존성 검증, WAITING/PAUSED 규칙
    projects.py      프로젝트
    tasks.py         태스크 생성·수정·삭제
    workflow.py      상태 전이, 리뷰, 차단기, claim, lease
mao_mcp/             MCP 래퍼 (server.py 등록, worker.py, orchestrator.py, client.py, fmt.py)
tests/               pytest (helpers.py: 공용 HTTP 헬퍼, conftest.py: fixture)
```

### Docker

```powershell
docker compose up -d --build     # http://127.0.0.1:8000
docker compose logs -f
docker compose down              # 데이터 유지
docker compose down -v           # 데이터(볼륨)까지 삭제
```

- 호스트의 `127.0.0.1`에만 포트를 연다 (인증이 없으므로 외부 노출 금지). 포트 변경: `$env:MAO_PORT=9000; docker compose up -d`
- DB는 named volume `mao-data`(컨테이너 `/data/mao.db`)에 저장되어 재시작·재빌드 후에도 유지된다.

## Project

보드 하나가 여러 프로젝트를 관리한다. 프로젝트에는 그 프로젝트의 워커 모두에게 필요한 기본 컨텍스트를 둔다. 워커는 태스크를 받을 때 이 정보를 함께 받는다.

| 필드 | 설명 |
|---|---|
| `id` | **필수**, 사람이 정하는 slug `[a-z0-9-]`(≤32자, 첫 글자는 영숫자). 바꿀 수 없음 |
| `name` | 필수, 한 줄, ≤100B |
| `repo_path` | 필수, git 저장소 절대경로(≤1024B). 워커 worktree가 여기서 만들어진다 |
| `default_branch` | 워커 브랜치의 기준(≤100B). `null`이면 저장소의 현재 HEAD |
| `context` | ≤1000B. 무엇인지, 구조, 어디에 뭐가 있는지. 모든 태스크에 공통인 사실 |
| `setup` | 새 checkout을 준비하는 명령 목록(venv, 의존성 설치). 한 줄씩, 합계 ≤500B |
| `test_command` | 테스트 실행 명령, 한 줄, ≤200B |
| `conventions` | 모든 변경이 지킬 규칙, 합계 ≤600B |
| `version`, `created_at`, `updated_at` | 태스크와 같음 |

- 태스크의 `project_id`는 생성 시에만 정하고 바꿀 수 없다. 생략하면 `dependents`의 프로젝트를 물려받는다(blocker, 에스컬레이션 태스크). 그래도 없으면 프로젝트 없는 태스크가 된다.
- 의존성은 프로젝트를 넘지 않는다. 다른 프로젝트의 태스크를 `depends`·`dependents`로 걸면 `409 CROSS_PROJECT_DEPENDENCY`(`other`에 해당 ID).
- 없는 프로젝트를 쓰면 `422 UNKNOWN_PROJECT`, 같은 ID로 다시 만들면 `409 PROJECT_EXISTS`, 태스크가 남은 프로젝트를 지우면 `409 PROJECT_HAS_TASKS`.
- 프로젝트 변경은 이력(task_events)에 남지 않는다.

## Task

| 필드 | 설명 |
|---|---|
| `id` | 서버 발급 `TK-0001`, 삭제돼도 재사용 안 함 |
| `project_id` | 속한 프로젝트. 생성 시에만 지정(위 참고), `null`이면 프로젝트 없음 |
| `status` | `WAITING` / `TODO` / `IN_PROGRESS` / `REVIEW` / `PAUSED` / `DONE` |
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
| POST | `/projects` | 프로젝트 등록 (`id`, `name`, `repo_path` 필수) |
| GET | `/projects` | 프로젝트 목록 (ID 순) |
| GET | `/projects/{id}` | 조회 |
| PATCH | `/projects/{id}` | 부분 수정 (`id` 제외, `expected_version` 지원) |
| DELETE | `/projects/{id}?expected_version=` | 삭제. 태스크가 남아 있으면 409 |
| POST | `/tasks` | 생성 (`goal`, `assignee` 필수, `project_id` 권장). TODO, 미완료 의존성이 있으면 WAITING. `dependents`로 기존 태스크의 선행 작업 지정 가능 |
| GET | `/tasks?status=&assignee=&priority=&reviewer=&project_id=` | 목록 (ID 순) |
| GET | `/tasks/{id}` | 조회 |
| PATCH | `/tasks/{id}` | 부분 수정 (status 제외, assignee는 다른 워커로 변경만 가능) |
| DELETE | `/tasks/{id}?expected_version=` | 삭제. dependents가 있으면 409 |
| POST | `/tasks/{id}/status` | `{"to", "assignee"?, "expected_version"?, "lease_id"?, "lease_seconds"?, "artifacts"?, "review_notes"?}`. `assignee`를 주면 재배정, 생략하면 유지 |
| POST | `/tasks/claim-next` | `{"assignee", "project_id"?}` → 그 프로젝트에서 그 워커의 다음 작업(TODO → IN_PROGRESS) 또는 리뷰(REVIEW, lease만)를 원자적으로 가져감. 없으면 204 |
| GET | `/tasks/{id}/history` | 변경 이력 (삭제된 태스크도 조회 가능) |
| GET | `/events?after=&task_id=&limit=` | 전체 이벤트 피드 (`after`로 폴링) |
| GET | `/board?project_id=` | 컬럼별 보기 (컬럼 안은 effective_priority 높은 순, 같으면 ID 순). `project_id`로 한 프로젝트만 |
| GET | `/health` | 헬스 체크 |

- `PATCH`, `DELETE`, 상태 변경 모두 `expected_version`을 주면 버전이 다를 때 `409 VERSION_CONFLICT`.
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

수동 전이 (`POST /tasks/{id}/status`):

- `TODO → IN_PROGRESS`: start
- `IN_PROGRESS → DONE`: complete. `reviewer`가 있으면 **REVIEW**가 된다
- `IN_PROGRESS → TODO`: release. 같은 워커의 대기열로 돌아감
- `PAUSED → TODO`: 멈춘 태스크 release. WAITING이 됨
- `DONE → TODO`: reopen, assignee 유지. 미완료 의존성이 있으면 WAITING이 됨
- `REVIEW → DONE`: 승인. `review_notes`를 비움
- `REVIEW → TODO`: 반려. `review_notes` **필수**(없으면 `422 REVIEW_NOTES_REQUIRED`), 같은 assignee에게 돌아감. 미완료 의존성이 있으면 WAITING
- `REVIEW → REVIEW`: 잡은 리뷰를 반납(lease만 지우고 리뷰 대기열에 남음)
- `TODO → REVIEW`: 재제출. 이미 한 작업을 워커 없이 다시 리뷰에 올린다. `reviewer`(없으면 `409 NO_REVIEWER`)와 `artifacts`(없으면 `409 NOTHING_TO_REVIEW`)가 있어야 한다. 마지막 반려의 `review_notes`를 비운다(이력에는 남음). 이벤트 `meta`에 `{"resubmitted": true}`

그 밖에는 REVIEW로 직접 바꿀 수 없다(`INVALID_TRANSITION`). `review_notes`는 반려 외에는 보낼 수 없다(`422 REVIEW_NOTES_NOT_ALLOWED`).

어떤 전이에서도 assignee는 비워지지 않는다(재배정은 가능). `to: TODO`는 "시작 전 상태로"라는 뜻이며, 의존성이 남아 있으면 서버가 WAITING으로 보낸다.
WAITING·PAUSED로 직접 바꾸려 하면 `INVALID_TRANSITION`, 이 상태에서 다른 상태로 가려 하면 `DEPENDENCIES_NOT_DONE`(`pending` 포함).

자동 전이 규칙: DONE이 아닌 태스크의 `depends` 중 하나라도 DONE이 아니면

- TODO·WAITING이던 태스크는 **WAITING**
- IN_PROGRESS·PAUSED이던 태스크는 **PAUSED**

이 되고, 모두 DONE이 되면 **TODO**로 돌아가 같은 워커의 `claim-next` 대기열에 들어간다.

- 계기: 생성, `depends` 수정, 의존 대상이 DONE이 되거나 DONE에서 벗어날 때(reopen)
- DONE·REVIEW 태스크는 의존 대상이 reopen되거나 `depends`가 바뀌어도 그대로 둔다(작업은 끝났으므로). 다시 해야 하면 명시적으로 reopen·반려한다.
- 반대로 REVIEW는 DONE이 **아니다**. REVIEW 태스크를 기다리는 태스크는 승인될 때까지 WAITING에 머문다.
- 서버 시작 시 전체 태스크에 대해 규칙을 다시 맞춘다.

### claim-next

- 대상: `status = TODO`이고 `assignee`가 요청한 값과 같은 태스크, 그리고 `status = REVIEW`이고 `reviewer`가 요청한 값과 같으며 아직 아무도 잡지 않은(lease 없음) 태스크. 다른 워커의 태스크는 절대 주지 않는다.
- 프로젝트: `project_id`를 주면 그 프로젝트의 태스크만, 생략하면 프로젝트 없는 태스크만 준다. 다른 프로젝트의 태스크는 절대 주지 않는다(워커 worktree는 한 저장소의 것이므로). 없는 프로젝트면 `422 UNKNOWN_PROJECT`.
- 리뷰를 가져가면 상태는 REVIEW 그대로이고 lease만 생긴다(`claimed` 이벤트, `meta.stage = "review"`). assignee는 바뀌지 않는다.
- 순서: effective_priority 높은 것 → 오래된 것(ID 순)
- assignee는 개별 에이전트 이름이어도 되고 역할(`coder`, `reviewer` 등)이어도 된다. 역할로 쓰면 같은 역할의 인스턴스 여럿이 한 대기열을 나눠 가진다.
- 동시 호출: SQLite 쓰기 잠금(`BEGIN IMMEDIATE`)으로 직렬화되어 같은 태스크를 두 인스턴스가 받을 수 없다 (`tests/test_concurrency.py`)

### 작업 임대 (lease / heartbeat)

IN_PROGRESS가 되거나(claim-next 또는 `to: IN_PROGRESS`) 리뷰를 가져가면 서버가 `lease_id`와 만료 시각을 준다. 기본 600초, `lease_seconds`로 10~86400초 지정.

```
POST /tasks/claim-next        {"assignee": "coder", "lease_seconds": 300}   → lease_id 포함 태스크
POST /tasks/{id}/heartbeat    {"lease_id": "...", "lease_seconds": 300}     → 만료 연장
POST /tasks/{id}/status       {"to": "DONE", "lease_id": "...", "artifacts": ["C:/out/report.md"]}
```

- 만료되면 서버가 TODO로 돌리고(assignee 유지, `lease_expired_count` +1, `lease_expired` 이벤트) 같은 역할의 다른 인스턴스가 가져갈 수 있다. 리뷰 중 만료되면 REVIEW 그대로 lease만 지워져 다른 reviewer가 가져갈 수 있다.
- 만료 검사: 모든 쓰기 요청 직전 + 백그라운드 주기(`MAO_LEASE_SWEEP_SECONDS`, 기본 5초). 쓰기 요청이 에러로 실패해도(예: 늦은 heartbeat의 `LEASE_LOST`) 만료 처리는 반영된다.
- `lease_id`는 펜싱 토큰이다. 회수된 뒤 늦게 돌아온 인스턴스가 heartbeat나 상태 변경에 옛 `lease_id`를 보내면 `409 LEASE_LOST` → 작업을 중단해야 한다.
- 상태 변경에서 `lease_id`는 선택이다(사람·오케스트레이터는 생략 가능). 에이전트는 항상 보내는 것을 권장한다.
- heartbeat는 version을 올리지 않고 이력도 남기지 않는다.
- 상태가 바뀌면 lease는 사라진다(IN_PROGRESS → DONE·REVIEW·TODO·PAUSED, REVIEW → DONE·TODO·REVIEW).

### 리뷰 단계

```
TODO ─claim─▶ IN_PROGRESS ─complete─▶ REVIEW ─approve─▶ DONE
  ▲                                     │
  └──────── reject(review_notes) ───────┘     (reviewer가 없으면 complete가 바로 DONE)
```

```
POST /tasks                    {"goal": "...", "assignee": "coder", "reviewer": "reviewer"}
POST /tasks/claim-next         {"assignee": "coder"}      → IN_PROGRESS + lease
POST /tasks/TK-0001/status     {"to": "DONE", "lease_id": "...", "artifacts": [...]}   → REVIEW
POST /tasks/claim-next         {"assignee": "reviewer"}   → REVIEW + lease
POST /tasks/TK-0001/status     {"to": "DONE", "lease_id": "..."}                        → 승인, DONE
POST /tasks/TK-0001/status     {"to": "TODO", "lease_id": "...", "review_notes": "..."} → 반려, coder에게
```

- 리뷰는 별도 태스크가 아니라 같은 태스크의 한 단계다. 결과물은 같은 태스크의 `artifacts`에 있고, 승인할 때 `artifacts`를 보내지 않으면 그대로 유지된다.
- DONE = 리뷰까지 통과. 그래서 이 태스크를 기다리는 태스크는 리뷰 승인 전에 풀리지 않는다.
- 리뷰 중인 태스크에는 blocker를 추가할 수 없다(`409 DEPENDENT_IN_REVIEW`). 반려하거나 반납한다.
- 오케스트레이터·사람은 lease 없이 승인·반려·재제출할 수 있다.

#### 반복 반려 차단기

coder와 reviewer가 끝없이 주고받지 않도록, 반려가 `MAO_REVIEW_MAX_REJECTIONS`(기본 3)의 배수 번째(3, 6, 9...)가 되면 서버가 멈춘다.

- 반려는 평소처럼 기록되고(`review_notes`, `review_rejected_count`), 그 `status_changed` 이벤트의 `meta`에 `{"escalated": true, "rejections": N}`.
- 서버가 **에스컬레이션 태스크**를 자동으로 만든다 (actor `system`, blocker 생성과 같은 방식):
  `goal = "Resolve repeated review rejection of TK-xxxx"`, `assignee = MAO_ESCALATION_ASSIGNEE`(기본 `human`), `context` = 상황 요약 + 마지막 `review_notes`(600B에서 자름), `dependents = [TK-xxxx]`.
- 반려된 태스크는 그 태스크를 `depends`에 갖게 되어 **WAITING**이 된다. 에스컬레이션 태스크가 DONE이 되면 다시 TODO로 돌아와 같은 assignee가 이어서 한다.
- 에스컬레이션을 처리하는 쪽(오케스트레이터·사람)이 원인에 맞게 고른다: 스펙·수용 기준 보강(`update_task`), 쪼개기, 다른 역할로 재배정, 리뷰를 무시하고 승인. 그 뒤 에스컬레이션 태스크를 DONE으로.
- 지금 결과물을 그대로 인정하는 경우: 에스컬레이션을 DONE으로 → 원래 태스크를 재제출(`TODO → REVIEW`) → 승인(`REVIEW → DONE`). 워커를 다시 돌리지 않는다. 재제출만 하고 승인하지 않으면 reviewer가 다시 본다.
- `MAO_ESCALATION_ASSIGNEE`는 claim하는 워커가 아니어도 된다(`human`이면 오케스트레이터가 보드에서 보고 사용자에게 전달).

### 디스패처 스위치

워커를 자동으로 띄우는 디스패처(Multi-Agent-Orchestration의 `launcher dispatch`)의 켜짐/꺼짐 스위치와 마지막 보고. 한 행만 있다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/dispatcher` | `{enabled, alive, last_seen, updated_at, updated_by, workers}` |
| PUT | `/dispatcher` | `{"enabled": bool}`. 스위치 변경(`X-Actor`가 `updated_by`로 기록) |
| POST | `/dispatcher/heartbeat` | 디스패처가 몇 초마다 보냄: `{"workers": [{instance, project_id, role, pid, started}]}` → 현재 상태(스위치 포함) |

- 기본은 꺼짐. 서버를 재시작해도 스위치는 유지된다.
- `alive`: 마지막 보고가 `DISPATCHER_STALE_SECONDS`(30초) 이내. 아니면 `workers`는 빈 목록으로 보인다.
- 서버는 워커를 직접 띄우지 않는다. 스위치를 보고 띄우는 것은 디스패처다.

### 이력 이벤트

`created`, `updated`, `status_changed`, `claimed`, `waiting`, `paused`, `ready`(WAITING·PAUSED → TODO), `lease_expired`, `deleted`.
lease 정보는 `changes`가 아니라 `meta`(`lease_id`, `lease_expires_at`)에 기록된다.
`changes`는 `{필드: [이전, 이후]}`이고, `meta`에는 대기 원인(`trigger`: 계기가 된 태스크 등, `pending`: 미완료 의존성)이 담긴다.

### 에러 형식

```json
{ "error": { "code": "DEPENDENCIES_NOT_DONE", "message": "task is PAUSED; dependencies not done: TK-0001", "pending": ["TK-0001"] } }
```

## MCP 래퍼

`mao_mcp/`는 이 HTTP API를 MCP 도구로 감싼 stdio 서버다 (`python -m mao_mcp`, 공식 `mcp` SDK).
워커 하나 = Claude Code 세션 하나 = 프로세스 하나이고, 각 세션이 `.mcp.json`으로 래퍼를 자식 프로세스로 띄운다.
`pip install -e .`로 설치된 venv의 python을 쓰면 어느 폴더의 세션에서도 `mao_mcp`를 import할 수 있다.

### 환경 변수

설정은 환경 변수로만 받는다 (LLM이 바꿀 수 없음).

| 변수 | 기본값 | 설명 |
|---|---|---|
| `MAO_URL` | `http://127.0.0.1:8000` | 서버 주소 |
| `MAO_ROLE` | `worker` | `worker` / `orchestrator`. 노출되는 도구가 달라진다 |
| `MAO_ASSIGNEE` | — | worker는 **필수**. claim-next에 쓰는 고정 assignee (LLM이 고를 수 없음) |
| `MAO_PROJECT` | — | worker의 프로젝트 ID. claim-next에 `project_id`로 붙는다. 없으면 프로젝트 없는 태스크만 받는다 |
| `MAO_ACTOR` | assignee (없으면 role 이름) | 모든 요청의 `X-Actor`. 같은 역할 인스턴스를 구분하려면 `coder-1`처럼 지정 |
| `MAO_LEASE_SECONDS` | `300` | lease 길이(10~86400). heartbeat는 이 값의 1/3마다 |
| `MAO_TOKEN` | — | 있으면 `Authorization: Bearer`로 보냄 (서버는 아직 무시, 배포 대비) |

### 도구

worker (`MAO_ROLE=worker`, 프로세스당 한 번에 태스크 하나):

| 도구 | 동작 |
|---|---|
| `claim_next()` | 고정 assignee(+`MAO_PROJECT`)로 `claim-next`. 작업(IN_PROGRESS) 또는 리뷰(REVIEW, "Claimed TK-xxxx for REVIEW")를 받는다. 태스크(id, status, goal, context, input_files, constraints, acceptance_criteria, depends, `depends_results`, artifacts, priority, 반려된 적 있으면 `review_notes`, 프로젝트가 있으면 `project`) 또는 "No task available". 이미 들고 있으면 새로 claim하지 않고 현재 태스크를 돌려준다 |
| `current_task()` | 들고 있는 태스크를 서버에서 새로 조회(`depends_results` 포함), 없으면 `No task held.` |
| `complete(artifacts=[])` | 작업: `to: DONE` + `lease_id` (+ `artifacts`, 비어 있으면 안 보냄). reviewer가 있으면 REVIEW가 된다. 리뷰: **승인**(DONE), 기존 artifacts 유지 |
| `request_changes(notes)` | 리뷰 전용. **반려**: `to: TODO` + `review_notes`. 리뷰가 아닌 태스크면 `NOT_REVIEWING` 에러 |
| `release(reason)` | 작업: `to: TODO`. 리뷰: `to: REVIEW`(리뷰 대기열에 남김). 서버에 코멘트 필드가 없으므로 `reason`은 도구 결과와 래퍼 로그(stderr)에만 남는다 |
| `add_blocker(goal, assignee, context="", priority=None, acceptance_criteria=[])` | `dependents=[들고 있는 태스크]`로 선행 태스크 생성. 들고 있던 태스크는 서버가 PAUSED로 바꾸고 lease를 지우므로, 래퍼도 상태를 비우고 heartbeat를 멈춘다. 결과: "your task TK-xxxx is paused until TK-yyyy is done; stop working on it". 리뷰 중에는 `IN_REVIEW` 에러 |

`project`: 태스크의 프로젝트 컨텍스트(`id`, `name`, `repo_path`, `default_branch`, `context`, `setup`, `test_command`, `conventions` 중 값이 있는 것). 프로세스당 프로젝트마다 한 번 조회해 캐시한다. 조회 실패는 `{"id", "error"}`로 표시한다.

`depends_results`: `depends`의 각 태스크를 `GET /tasks/{id}`로 조회한 요약(`id`, `status`, `assignee`, `goal`, `artifacts`), `depends` 순서대로. 조회에 실패한 항목은 `{"id", "error": <code>}`로 표시하고 도구 자체는 실패하지 않는다. `depends`가 없으면 키가 없다.

orchestrator (`MAO_ROLE=orchestrator`, lease 없음):
`create_task(goal, assignee, project_id=None, ..., reviewer=None)`, `list_tasks(status, assignee, priority, reviewer, project_id)`, `get_task(task_id)`, `get_board(project_id=None)`, `task_history(task_id)`,
`update_task(task_id, goal/priority/context/assignee/reviewer/input_files/constraints/depends/acceptance_criteria/artifacts, expected_version)`,
`change_status(task_id, to, assignee=None, expected_version=None, review_notes=None)`(lease_id 없이 reopen·재배정·release·승인·반려·재제출), `events(after=None, limit=50)`,
`list_projects()`, `get_project(project_id)`, `create_project(id, name, repo_path, default_branch, context, setup, test_command, conventions)`, `update_project(project_id, ..., expected_version)`,
`get_dispatcher()`, `set_dispatcher(enabled)`.
`update_task`는 `null`을 "변경 없음"으로 취급하므로 reviewer를 지우려면 HTTP `PATCH {"reviewer": null}`을 쓴다.

결과는 컨텍스트를 아끼도록 짧게 준다. 목록·보드는 한 줄씩 `TK-0003 <calc> [HIGH] coder: goal`(`<calc>`는 프로젝트, 없으면 생략)(물려받은 priority는 `[HIGH via TK-0007]`, 반려된 적 있으면 끝에 `(rejected 2x)`), 워커 화면에는 반려된 적 있을 때만 `review_notes`·`review_rejected_count`가 나온다, `events`는 마지막 줄에 다음 폴링용 `next: events(after=N)`.

### lease 처리

- lease는 LLM이 아니라 래퍼가 소유한다. `lease_id`는 래퍼만 알고 모든 쓰기에 자동으로 붙이며, LLM에게 보여주는 결과에서는 빠진다.
- 태스크를 들고 있는 동안 백그라운드 스레드가 `lease_seconds/3`마다 heartbeat를 보낸다.
- 래퍼는 세션의 자식 프로세스라 세션이 죽으면 heartbeat도 멈추고 lease가 자연히 만료된다. 프로세스 수명 = 생존 신호.
- heartbeat가 `409 LEASE_LOST`나 404를 받으면(또는 `complete`/`release`가 `LEASE_LOST`를 받으면, `current_task`가 회수를 발견하면) lease를 잃은 것으로 표시한다. 그 뒤 **모든** worker 도구는 `ERROR LEASE_LOST: Task TK-xxxx was reclaimed (lease lost). Stop working on it, discard partial work, do not complete it.`를 돌려준다. 이 상태는 프로세스가 끝날 때까지 유지된다(세션당 태스크 하나이므로 세션을 끝내면 된다).
- 네트워크 오류·5xx로 heartbeat가 실패하면 lease를 버리지 않고 다음 주기에 다시 보낸다. 그동안 만료됐다면 다음 heartbeat가 `LEASE_LOST`를 받는다.

### 에러

서버 에러 본문은 도구 에러 결과(`isError`)로 바뀐다. 트레이스백은 보내지 않는다.

```
ERROR DEPENDENCIES_NOT_DONE: task is PAUSED; dependencies not done: TK-0001
pending: TK-0001
```

`field`, `pending`, `status`(LEASE_LOST의 현재 상태)가 있으면 줄을 추가한다. 서버에 닿지 못하면 `ERROR UNREACHABLE`.

### `.mcp.json` 예시

`examples/mcp.worker.json`, `examples/mcp.orchestrator.json`을 각 세션의 작업 폴더에 `.mcp.json`으로 복사하고 `command`를 실제 venv 경로로 바꾼다.

```json
{
  "mcpServers": {
    "mao": {
      "command": "C:/path/to/MAO-server/.venv/Scripts/python.exe",
      "args": ["-m", "mao_mcp"],
      "env": { "MAO_ROLE": "worker", "MAO_ASSIGNEE": "coder", "MAO_PROJECT": "calc", "MAO_ACTOR": "coder-1", "MAO_LEASE_SECONDS": "300" }
    }
  }
}
```

orchestrator는 `"env": { "MAO_ROLE": "orchestrator", "MAO_ACTOR": "orchestrator" }`.

참고: `mcp` SDK 2.x에서는 `FastMCP`가 `MCPServer`로 이름이 바뀌었다. 래퍼는 2.x의 `MCPServer`를 쓰고, 1.x면 `FastMCP`로 대체한다.

## 다음 작업

- [x] 변경 이력 로그
- [x] claim-next API
- [x] depends 일관성 정책 (WAITING / PAUSED 상태)
- [x] priority와 실효 priority(우선순위 역전 방지)
- [x] assignee 필수화
- [x] 작업 임대(lease/heartbeat), 결과물 위치(artifacts) (`tests/test_lease.py`)
- [ ] 역할(worker) 등록과 assignee 검증
- [x] MCP 서버 래핑 (`mao_mcp/`, `tests/test_mcp_*.py`)
- [x] 프로젝트 등록과 프로젝트별 태스크·claim (`tests/test_projects.py`)
- [ ] claim-next long-poll/SSE
- [ ] 웹 보드 UI
