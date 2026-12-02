# Workflow 데이터 모델과 API (재설계 1단계)

상태: 구현 중. 상위 설계는 Multi-Agent-Orchestration `docs/design/workflow.md`(이하 "상위 설계")이고, 이 문서는 그 6절 1단계를 서버에 옮기는 명세다. 결정 사항(ID 형식, 상태 정의 기능 제거)은 상위 설계 7절 1·2번의 답이다.

## 1. 바뀌는 것 한눈에

| 지금 | 바뀐 뒤 |
|---|---|
| Project = 저장소 하나 (`repo_path`, `setup`, `test_command`) | Project에 저장소 여러 개 (`repos`), 목표·전략·피드백 |
| Task가 보드의 최상위 단위, `depends` 그래프, 역할 큐(`claim-next`), Task lease | Workflow 아래의 순차 체크리스트. 의존은 Workflow 사이에만 |
| 사용자 정의 상태(`/statuses`, `/transitions`) | 고정 상태. 모듈 삭제 |
| `board/workflow/`(상태 전환, claim, lease) | 삭제. 새 `board/workflows/`(Workflow, 종료 기준, 요청) |
| `task_events` | `events` (Workflow, Task, 종료 기준, 요청, 리드 세션, 도구 호출) |
| 토큰 scope만 | scope + 주체 종류(`human` / `agent`) |

삭제되는 API: `GET /board`, `POST /tasks/claim-next`, `POST /tasks/{id}/status`, `POST /tasks/{id}/heartbeat`, `DELETE /tasks/{id}`, `/statuses*`, `/transitions*`. MCP 래퍼와 대시보드는 2·3단계에서 새 API로 옮긴다.

## 2. ID

- Workflow: `<KEY>-W<n>` (예 `MAO-W3`). 키별 카운터 `counters('wf:<KEY>')`. 대소문자 무시.
- Task: 지금처럼 `<KEY>-<n>`, 키별 카운터 `counters('key:<KEY>')`를 그대로 이어 쓴다. 옛 ID 별칭(`task_aliases`)도 유지.
- 요청: 정수 id. 화면에는 `R-<id>`.

## 3. 스키마 (user_version 2)

```
projects        id PK, key UNIQUE, name, context, conventions JSON,
                goal, strategy, feedback, version, created_at, updated_at
project_repos   project_id FK, name, path, default_branch, setup JSON, test_command, position
                PK(project_id, name)
workflows       id PK, num UNIQUE, project_id FK, title, goal, intent, interpretation,
                state, small, legacy, held_from, hold_reason, abandon_reason,
                lead_session_id, lead_heartbeat_at, lead_risks JSON,
                version, created_at, updated_at, started_at, verify_requested_at, done_at
workflow_depends workflow_id FK, depends_on FK, PK(both)
workflow_repos  workflow_id FK, repo, branch, base, PK(workflow_id, repo)
criteria        workflow_id FK, num, text, state, evidence, review_notes, rejected_count,
                version, updated_at, PK(workflow_id, num)
tasks           id PK, num UNIQUE, project_id, workflow_id FK, position REAL, title,
                constraints JSON, inputs JSON, criteria JSON, state, planned, edited,
                blocked_reason, request_id, note, concern, artifacts JSON, change_reason,
                legacy JSON, version, created_at, updated_at, started_at, done_at
requests        id PK AUTOINCREMENT, workflow_id FK, task_id, kind, blocking, state,
                payload JSON, answer, verbatim, created_by, resolved_by, created_at, resolved_at
events          id PK AUTOINCREMENT, project_id, workflow_id, subject, subject_id, type,
                actor, token, version, changes JSON, meta JSON, at
task_aliases, counters  (그대로)
api_tokens      (+ kind 'human' | 'agent')
```

## 4. Workflow

### 4.1 상태

`draft` 초안, `awaiting_approval` 승인 대기, `in_progress` 진행 중, `awaiting_human` 사람 대기, `awaiting_verification` 검증 대기, `done` 완료, `on_hold` 보류, `abandoned` 중단.

"활성" = `in_progress`, `awaiting_human`, `awaiting_verification`. 동시 실행 상한(4.3)은 활성 Workflow를 센다.

### 4.2 전환 `POST /workflows/{id}/transition {action, reason?, evidence?}`

| action | 전환 | 조건 |
|---|---|---|
| `submit` | draft → awaiting_approval | 종료 기준 3~7개. `interpretation` 요청(막음)을 만든다 |
| `start` | draft → in_progress | `small`인 Workflow만. 기준 3~7개, 선행 완료, 상한 |
| `hold` | draft·awaiting_approval·활성(검증 대기 제외) → on_hold | `reason` 필수. `held_from`에 이전 상태 |
| `resume` | on_hold → `held_from` | 활성으로 돌아가면 선행 완료와 상한 확인 |
| `submit_verification` | in_progress → awaiting_verification | 모든 기준 `met`, 대기·진행·막힘 Task 없음, 열린 막는 요청 없음, `evidence`(통합 리뷰 결과) 필수. `verification` 요청(막음)을 만든다 |
| `abandon` | 완료·중단이 아닌 모든 상태 → abandoned | `reason` 필수. **사람 전용** |

자동 전환 (서버가 함):
- in_progress에서 막는 요청이 열리면 → awaiting_human. 마지막 막는 요청이 닫히면 → in_progress.
- `interpretation` 승인 → in_progress (상한에 걸리면 on_hold, `held_from` = in_progress, `hold_reason` = 상한). 거절 → draft (답이 피드백).
- `verification` 승인 → done. 거절 → in_progress.

### 4.3 동시 실행 상한

- 활성 Workflow ≤ `MAO_MAX_ACTIVE_WORKFLOWS`(기본 3).
- 같은 저장소(`workflow_repos.repo`, 같은 Project)를 가진 활성 Workflow ≤ `MAO_MAX_ACTIVE_PER_REPO`(기본 1).
- 넘으면 409 `CAPACITY` (예외: interpretation 승인은 on_hold로 보냄).

### 4.4 필드 수정 `PATCH /workflows/{id}`

`title`, `goal`, `interpretation`, `small`, `depends`, `lead_risks`, `expected_version`. 완료·중단 뒤에는 `lead_risks`만. `intent`(원문)는 생성 때만 쓰고 바꿀 수 없다. 대상 저장소는 생성 때 정하고, 이후 추가는 `repo` 요청으로만.

### 4.5 위험 신호 (응답의 `risks`, 저장하지 않고 계산)

| code | 조건 |
|---|---|
| `review_rejected` | 기준 리뷰 반려 합계 ≥ 1 |
| `tasks_added` | 계획 이후 추가된 Task ≥ 1 |
| `tasks_edited` | 계획 이후 수정된 Task ≥ 1 |
| `stale` | 활성인데 마지막 Event가 `MAO_STALE_SECONDS`(기본 3600)보다 오래됨 |
| `lead_lost` | 활성인데 리드 heartbeat가 없거나 `MAO_LEAD_LOST_SECONDS`(기본 300)보다 오래됨 |

리드가 덧붙이는 위험은 `lead_risks`(문자열 목록).

### 4.6 리드 세션

- `POST /workflows/{id}/lead {session_id}`: 리드 등록·교체. Event `session/lead_started`.
- `POST /workflows/{id}/heartbeat {session_id}`: 등록된 세션과 다르면 409 `LEAD_MISMATCH`.

## 5. 종료 기준

- 상태: `unmet`, `in_review`, `met`, `removed`. 응답에 열린 기준 변경 요청이 가리키는 기준은 `discussing: true`.
- `PUT /workflows/{id}/criteria {criteria: [text, ...]}`: draft·awaiting_approval에서만, 전체 교체(번호 1부터).
- `POST /workflows/{id}/criteria/{n}/claim {evidence}`: in_progress, `unmet` → `in_review`.
- `POST /workflows/{id}/criteria/{n}/review {verdict: approve|reject, notes?}`: `in_review` → `met` 또는 `unmet`(`rejected_count` + 1, notes 필수). 리뷰어는 리드가 띄운 서브에이전트라 같은 토큰을 쓴다. 서버는 판정을 Event로 남길 뿐 리뷰어를 구분하지 못한다 (프로세스 규칙).
- 시작 뒤 변경은 `criteria_change` 요청으로만 (6절).

## 6. 요청

| kind | 만드는 곳 | 막음 | 해결 권한 |
|---|---|---|---|
| `interpretation` | `submit` 전환 | 항상 | 위임 가능 (원문 필수) |
| `question` | `POST /workflows/{id}/requests` | `blocking`으로 선택 | 위임 가능 (원문 필수) |
| `repo` | 같은 곳, `payload.repo = {name, path?, default_branch?}` | 항상 아님 | 위임 가능 (원문 필수) |
| `criteria_change` | 같은 곳, `payload.changes = [{num?, text?}]` (num 없음 = 추가, text 없음 = 제거) | 항상 | **사람 전용** |
| `verification` | `submit_verification` 전환 | 항상 | **사람 전용** |

- `POST /requests/{id}/resolve {decision: approve|reject|answer|withdraw, answer?, verbatim?}`. `question`은 `answer`, 나머지는 `approve`/`reject`. `withdraw`는 `question`·`repo`·`criteria_change`만.
- 위임 가능 요청을 사람 토큰이 아닌 토큰으로 해결하면 `verbatim`(사람의 말 그대로)이 필수.
- 사람 전용 요청은 인증이 켜져 있을 때 `kind = human` 토큰만 (아니면 403 `HUMAN_REQUIRED`). 인증이 꺼진 개발 환경에서는 검사하지 않는다.
- `repo` 승인: Project에 없는 저장소면 Project에도 추가. 활성 Workflow면 저장소 상한 확인.
- `criteria_change` 승인: 결과가 3~7개가 아니면 422. 바뀐 기준은 `unmet`으로.
- Task를 막힘으로 바꾸며 열린 막지 않는 요청을 연결하면, 그 요청이 막는 요청으로 올라간다.
- `GET /requests?state=open&project_id=&workflow_id=`가 수신함이다.

## 7. Task

- 상태: `waiting`, `in_progress`, `done`, `blocked`, `cancelled`.
- 생성 `POST /workflows/{id}/tasks {title, constraints, inputs, criteria, after?, reason?}`. `after`: 그 Task 뒤, `"first"`: 맨 앞, 생략: 맨 뒤.
- **계획 단계** = 그 Workflow의 어떤 Task도 시작된 적이 없을 때. 이때 만든 Task는 `planned = true`. 그 뒤로는 `planned = false`이고 `reason` 필수.
- 수정 `PATCH /tasks/{id}`: 계획 단계 이후 내용 필드가 바뀌면 `reason` 필수, `edited = true`. 완료·취소된 Task는 `artifacts`만.
- 상태 `POST /tasks/{id}/state {to, note?, concern?, reason?, request_id?, artifacts?}`:
  - → in_progress: Workflow가 in_progress이고 다른 진행 중 Task가 없을 때 (순차).
  - in_progress → done: `note` 필수.
  - → blocked: `reason` 필수, `request_id` 선택.
  - → cancelled: `reason` 필수. 삭제는 없다.
  - done은 다시 열지 않는다 (새 Task를 추가).
- 제거된 필드: `assignee`, `reviewer`, `priority`, `depends`, `dependents`, `acceptance_criteria`, `review_notes`, lease.

## 8. Project

- `repos: [{name, path, default_branch?, setup?, test_command?}]` (생성·수정 시 전체 교체). `name`은 Project 안에서 유일한 slug.
- `goal`, `strategy`, `feedback`: 바꾸려면 사람 전용 (상위 설계 4절 2번).
- 예약 `inbox`는 저장소 없음. Workflow가 있는 Project는 삭제할 수 없다.

## 9. Event

- `subject`: `project`, `workflow`, `criterion`, `task`, `request`, `session`, `tool`.
- 모든 상태 변경과 필드 변경은 서비스가 기록한다 (`changes = {필드: [이전, 이후]}`).
- `POST /events/tool {workflow_id, session_id, agent_id?, tool, target?, ok, duration_ms?, transcript_path?}`: hooks가 보낸다. `target`은 300바이트로 자른다.
- `GET /events?after=&workflow_id=&task_id=&subject=&limit=`, `GET /workflows/{id}/events`, `GET /tasks/{id}/history`.
- 정리: 완료·중단된 지 `MAO_TOOL_EVENT_RETENTION_DAYS`(기본 30)일이 지난 Workflow의 `tool` Event를 주기적으로 지운다.

## 10. 인증

- `api_tokens.kind`: `human` | `agent` (기본 `agent`). `POST /auth/tokens`에 `kind`. `MAO_ADMIN_TOKEN`은 `human`.
- `/auth/whoami`에 `kind`.
- 대시보드용 토큰은 `kind = human`으로 새로 만든다.

## 11. 기존 DB 이전 (user_version 1 → 2)

시작할 때 한 트랜잭션으로 한다. 실패하면 DB는 그대로다.

1. 옛 테이블을 `v1_` 접두로 이름만 바꿔 남긴다: `tasks`, `task_depends`, `task_events`, `projects`, `statuses`, `transitions`.
2. 새 스키마를 만든다.
3. Project 복사. `repo_path`가 있으면 저장소 하나(`name` = 경로 마지막 폴더의 slug)로 옮긴다.
4. Task가 있는 Project마다 legacy Workflow `<KEY>-W1`(상태 `done`, `legacy = 1`, 제목 "Legacy tasks")을 만들고 Task를 옮긴다. 옛 상태의 kind가 `done`이면 `done`, 아니면 `cancelled`(이유 "legacy: was <상태>"). `title` = 옛 `goal`, `inputs` = 옛 `input_files`, 나머지 옛 필드는 `legacy` JSON.
5. `v1_task_events`를 `events`(`subject = task`)로 id를 유지해 복사.
6. `api_tokens`에 `kind` 열 추가 (기존 토큰은 `agent`).

user_version 0(TK- ID 시절)의 DB는 이전 서버 버전으로 먼저 올려야 한다 (시작 시 RuntimeError).
