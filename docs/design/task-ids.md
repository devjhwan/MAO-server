# 프로젝트별 태스크 ID (`<KEY>-<n>`)

상태: 설계안 2판 (TK-0008). 1판의 7장 질문에 대한 사용자 답을 반영했다. 구현은 6장의 단계로 나눈다.

## 1. 문제

태스크 ID는 보드 전체에서 하나의 카운터로 발급된다 (`TK-0001`, `TK-0002`, ...).

- `board/tasks/service.py:43-44`: `counters`의 `'task'` 값을 올려 `f"TK-{num:04d}"`를 만든다. 프로젝트와 무관하다.
- 여러 프로젝트가 한 보드를 쓰면 한 프로젝트의 태스크 번호가 띄엄띄엄 뛰고(`TK-0003`, `TK-0009`, ...) ID만 봐서는 어느 프로젝트인지 알 수 없다.
- 프로젝트 없는 태스크(`project_id = null`)가 허용돼서 "어느 프로젝트의 일인가"가 비어 있을 수 있다 (`board/tasks/service.py:25-26`, `board/tasks/models.py:48-49`).

사용자가 정한 것 (입력이며 선택지가 아니다):

- 프로젝트마다 등록할 때 `key`를 **반드시** 준다. `id` slug와는 별개이고 2~6자, 보드 안에서 유일, 바꿀 수 없다. 새 프로젝트에는 유도하지 않는다.
- 번호는 프로젝트마다 따로 센다.
- **모든 태스크는 프로젝트에 속한다.** `TK-` 형식은 남기지 않는다. 분류할 곳이 없는 태스크를 위해 예약 프로젝트 `inbox`(키 `INBOX`)를 둔다. 쓰지 않기를 권한다.
- 기존 태스크도 새 형식으로 옮긴다. 프로젝트 없는 태스크는 `inbox`로 옮긴다. 옮겨진 태스크의 이력에는 ID가 바뀌었다는(old -> new) 짧은 항목을 하나 남긴다.
- 기존 프로젝트 키: `MS`(mao-server), `MAO`(Multi-Agent-Orchestration).
- 기존 `mao/tk-*` 브랜치 이름은 그대로 둔다. 옛 이벤트 안의 ID도 그대로 둔다. 업그레이드는 진행 중인 작업이 없을 때 한다(권장).

## 2. 현재 동작

| 위치 | 하는 일 |
|---|---|
| `board/core/db.py:8-9, 22` | `tasks.id TEXT PRIMARY KEY`, `num INTEGER NOT NULL UNIQUE` (전역 생성 순서), `project_id TEXT` (NULL 허용) |
| `board/core/db.py:31-36` | `task_depends(task_id, depends_on)`: 둘 다 `tasks(id)` FK, `ON UPDATE` 없음 |
| `board/core/db.py:42-52` | `task_events.task_id`: FK 없음 (삭제 후에도 이력 유지). `changes`·`meta` JSON 안에도 ID가 들어간다 (`trigger`, `pending`, `depends`) |
| `board/core/db.py:54-66` | `projects`: `key` 컬럼 없음, `repo_path TEXT NOT NULL` |
| `board/core/db.py:71-75, 88` | `counters('task')`: 삭제된 ID를 재사용하지 않는 전역 카운터 |
| `board/core/db.py:85-87` | 시작할 때 `CREATE TABLE IF NOT EXISTS`만 실행. 마이그레이션 수단이 없다 (README "스키마 마이그레이션은 없다") |
| `board/core/fields.py:92` | `TaskId = ^TK-\d{4,}$`. `Depends`(`:106`)가 사용: `TaskCreate.depends`, `dependents`, `TaskPatch.depends` |
| `board/core/fields.py:93, 115` | `ProjectId = ^[a-z0-9][a-z0-9-]{0,31}$`, `RepoPath`: 절대경로 필수 |
| `board/projects/models.py:9-41` | `ProjectCreate`·`ProjectPatch`·`Project`: `key` 없음, `repo_path` 필수 |
| `board/projects/service.py:42-71` | `create_project`, `update_project`, `delete_project` (태스크 있으면 409 `PROJECT_HAS_TASKS`). 예약 프로젝트 개념 없음 |
| `board/tasks/models.py:48-49, 84` | `TaskCreate.project_id` 선택, 생략 시 `dependents`에서 상속, 그래도 없으면 프로젝트 없음. 응답 `project_id: str \| None` |
| `board/tasks/service.py:19-32` | `_resolve_project`: 주어진 값, 아니면 `dependents`의 프로젝트, 아니면 `None` |
| `board/tasks/service.py:35-65` | `create_task`: ID 발급, `depends`·`dependents` 검증·연결 |
| `board/tasks/service.py:68-89` | `update_task`, `delete_task`: 경로의 `task_id`를 그대로 SQL에 씀 |
| `board/tasks/graph.py:132-140` | `check_same_project`: 의존성은 프로젝트를 넘지 못한다 (`project_id IS NOT ?`, NULL끼리만 허용) |
| `board/tasks/queries.py:86-91` | `load`: `WHERE id = ?`, 없으면 404 `TASK_NOT_FOUND` |
| `board/tasks/queries.py:52-83` | `hydrate`: `num` 제거, `depends`/`dependents` 채움 |
| `board/tasks/events.py:12-42` | `record`, `task_history`, `list_events(task_id=)`: `task_events.task_id`로 직접 조회 |
| `board/tasks/api.py:27-58` | 경로 `{task_id}`: get, patch, delete, history. 쿼리 `task_id`: `/events` |
| `board/workflow/models.py:22` | `ClaimRequest.project_id` 생략 = 프로젝트 없는 태스크만 |
| `board/workflow/service.py:134-147` | `claim_next`: `WHERE project_id IS ?` (생략 시 NULL 태스크) |
| `board/workflow/api.py:18-27` | 경로 `{task_id}`: status, heartbeat |
| `board/workflow/service.py:70-108` | `change_status`: 인자 `task_id`를 `sync_dependents`, `get_task`에 그대로 씀 |
| `board/workflow/service.py:177-184` | `heartbeat`: `UPDATE ... WHERE id = task_id`, 응답 `task_id` |
| `board/workflow/service.py:111-129` | 에스컬레이션: goal·context에 `task['id']` 문자열 포함, `dependents`로 프로젝트 상속 |
| `board/tasks/graph.py`, `queries.py`, `workflow/service.py` | `ORDER BY num`: 목록·claim·보드의 "오래된 순". ID 문자열 정렬은 쓰지 않는다 |
| `board/main.py:50-55` | `create_app`: `Database(...)` 뒤 `reconcile`만 |
| `README.md:97, 105, 114-115, 167, 172-173, 178, 181, 230-232, 264-267, 296` | `repo_path` 필수, 프로젝트 없는 태스크, `TK-0001` 형식, claim 생략 규칙, "ID 순" 설명 |
| `tests/helpers.py:6-9` 와 테스트 전체 | `make()`가 `project_id` 없이 만든다. `TK-0` 단언 371곳 (`tests/tasks`, `tests/workflow`, `tests/projects`) |
| Multi-Agent-Orchestration `mao_mcp/work.py:36-38, 189-221` | 브랜치 `mao/<id.lower()>`, worktree 폴더 `<id.lower()>[-review]`, `repo_path`가 디렉터리가 아니면 `REPO_NOT_FOUND` |
| 같은 저장소 `mao_mcp/work.py:271-305` | `start_work`: 프로젝트를 읽고 claim 한 뒤 `_prepare`. 실패하면 태스크를 돌려놓는다 |
| 같은 저장소 `mao_mcp/work.py:363-372` | `block_work`: `project_id` 없이 `dependents: [task_id]`로 blocker 생성 (상속에 의존) |
| 같은 저장소 `mao_mcp/server.py:135-152, 184-204`, `orchestrator.py:40-51, 96-104`, `fmt.py:23-41` | `create_task(project_id=None)`, `create_project`(`key` 없음), `PROJECT_FIELDS`, `task_line`의 `<project>` (없으면 생략) |
| 같은 저장소 `docs/mcp.md:28-34, 75, 83-84`, `.claude/agents/orchestrator.md:25, 91` | 도구 시그니처, `TK-` 예시, 에스컬레이션 goal 패턴 `... of TK-x` |
| 같은 저장소 `tests/integration/*.py` | `create_project`를 `key` 없이 호출, `TK-0` 단언 94곳 |
| 기존 git 브랜치 | 이 저장소: `mao/tk-0001`, `mao/tk-0002`, `mao/tk-0004`, `mao/tk-0008`. 태스크 `artifacts`에 `git+file://...#mao/tk-0008` URI로 기록됨 |

## 3. 선택지

### 3.1 ID 전환 방식

**A. 전역 ID 유지 + 표시용 `ref` 필드.** 마이그레이션이 없지만 ID가 두 개가 되고, "기존 태스크를 새 형식으로 옮기고 `TK-`를 남기지 않는다"는 결정과 맞지 않는다.

**B. `id`를 `<KEY>-<n>`으로 바꾸고 제자리 마이그레이션 + 옛 ID 별칭 (채택).** 시작할 때 기존 태스크의 `id`를 바꾸고 `task_aliases(old_id -> new_id)`를 남긴다. ID는 하나이고, 진행 중인 lease·heartbeat, 문서·context에 적힌 옛 ID, artifacts의 브랜치 URI가 계속 동작한다. 대신 첫 스키마 마이그레이션 코드와 모든 ID 입력 지점의 별칭 해석이 필요하다.

**C. B와 같되 별칭 없이 한 번에 전환.** 가장 단순하지만 들고 있던 lease, MCP 세션, context 속 ID가 404가 된다. 공유 API 컨벤션에 어긋난다.

### 3.2 카운터 저장 위치

| 방법 | 평가 |
|---|---|
| `MAX(n)+1` 계산 | 마지막 태스크를 지우면 번호가 재사용된다. "삭제돼도 재사용 안 함" 규칙 위반 |
| `projects.task_seq` 컬럼 | 프로젝트를 지우고 같은 키로 다시 만들면 1부터 다시 세서 삭제된 태스크의 이력 ID와 겹친다 |
| `counters`에 키별 행 `key:<KEY>` (채택) | 프로젝트 삭제 뒤에도 남으므로 같은 키는 계속 이어서 센다. 기존 테이블 재사용 |

### 3.3 `inbox`의 저장소와 `start_work`

| 방법 | 평가 |
|---|---|
| (a) `repo_path = ""`, `start_work`는 claim 전에 거절 (채택) | 응답 타입(`repo_path: str`)이 그대로다. 지금도 프로젝트 없는 태스크는 `start_work`로 받을 수 없었으니(`start_work`는 `project_id` 필수) 동작이 같다. HTTP 워커는 `claim-next`로 계속 가져갈 수 있다 |
| (b) `repo_path = null` | "저장소 없음"이 명확하지만 `repo_path`를 `str`로 읽는 클라이언트(MCP `project_line` 등)가 깨진다. 컬럼도 `NOT NULL`이라 테이블을 다시 만들어야 한다 |
| (c) 저장소 없는 임시 폴더에서 작업 | inbox 일도 서브에이전트가 할 수 있지만 `finish_work`·`_require_clean`·브랜치 URI가 모두 git 전제라 MCP에 별도 경로가 생긴다. 권장하지 않는 프로젝트를 위해 기능을 늘리는 셈이다 |

### 3.4 `project_id` 필수의 범위

| 방법 | 평가 |
|---|---|
| (a) 요청에 `project_id` 또는 `dependents`가 있어야 한다. `dependents`만 있으면 그 프로젝트를 물려받는다 (채택) | 저장되는 모든 태스크는 프로젝트를 갖는다. MCP `block_work`(`dependents`만 보냄)와 에스컬레이션이 그대로 동작한다 |
| (b) 요청에 항상 `project_id` | 가장 엄격하지만 `block_work`를 쓰는 기존 MCP가 422가 된다. 상속 규칙을 지우는 것은 공유 API 동작 제거다 |

## 4. 결정

**3.1 B**를 택한다. 세부:

- **모든 태스크가 `<KEY>-<n>`**이다. 새로 발급되는 `TK-` ID는 없다. 키 `TK`는 예약어로 막아 옛 ID(별칭)와 새 ID가 절대 겹치지 않게 한다.
- `key`는 `POST /projects`에서 **필수**다. 빠지면 `422 VALIDATION_ERROR`. 새 프로젝트에 대한 유도는 없다. 기존 프로젝트를 채울 때만(5.2) env 값을, 없으면 유도 규칙을 쓴다.
- 카운터는 `counters`의 `key:<KEY>` 행(3.2). `num`(전역 생성 순서)은 그대로 두고 계속 정렬에 쓴다.
- 예약 프로젝트 `inbox`(키 `INBOX`, `repo_path = ""`)를 시작할 때 만든다. 읽기 전용이고 `start_work`는 이를 거절한다(3.3 a). 문서와 도구 설명에 "쓰지 말 것을 권함"을 적는다.
- `project_id`는 생성 요청에서 필수이되 `dependents` 상속은 유지한다(3.4 a). 둘 다 없으면 `422 PROJECT_REQUIRED`. `claim-next`에서 `project_id` 생략은 "inbox"를 뜻한다 (예전 "프로젝트 없는 태스크만"의 후속).
- 마이그레이션은 프로젝트 태스크는 그 키로, 프로젝트 없는 태스크는 `inbox`로 옮겨 `INBOX-<n>`을 준다.
- 기존 브랜치 이름은 바꾸지 않는다. MCP가 옛 이름의 브랜치를 찾아 그대로 쓴다. 옛 이벤트의 `changes`·`meta`는 그대로 둔다.
- 업그레이드는 진행 중 작업이 없을 때 한다(권장, 강제 아님). 서버는 진행 중 작업이 있으면 경고 로그만 남긴다.

## 5. 명세

### 5.1 프로젝트 `key`

- `ProjectCreate.key`: **필수**. 형식 `^[A-Z][A-Z0-9]{1,5}$`, 즉 영문 대문자로 시작하는 2~6자 영숫자. 입력은 대문자로 바꾼 뒤 검증·저장한다 (`ms` -> `MS`).
- 없으면 `422 VALIDATION_ERROR` (pydantic missing, field `key`). 형식이 틀려도 `422 VALIDATION_ERROR`.
- 예약어 `TK`: `422 VALIDATION_ERROR` (field `key`, message `key TK is reserved`).
- 유일: 다른 프로젝트가 쓰는 키면 `409 PROJECT_KEY_EXISTS` (field `key`, 본문에 `project_id`: 그 키를 가진 프로젝트). `INBOX`는 `inbox`가 쓰고 있으므로 이 규칙으로 막힌다.
- 바꿀 수 없음: `ProjectPatch`에 `key`를 넣지 않는다. 보내면 기존 Strict 규칙대로 `422 VALIDATION_ERROR` (extra field).
- 응답 `Project`에 `key: str` 필드를 더한다 (추가만).
- 호환성: `key` 없이 `POST /projects`를 보내던 클라이언트는 422가 된다. 사용자 결정(Q1)에 따른 의도된 변경이며 README와 MCP 도구에 적는다. 기존 프로젝트·기존 필드·에러 코드는 그대로다.

### 5.2 기존 프로젝트의 키 채우기 (시작 시)

- 스키마: 새 DB는 `projects.key TEXT`를 바로 갖는다. 기존 DB는 `PRAGMA table_info(projects)`에 `key`가 없으면 `ALTER TABLE projects ADD COLUMN key TEXT`. 그 뒤 `CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_key ON projects(key)`. 인덱스는 `SCHEMA` 스크립트가 아니라 컬럼 확인 뒤에 만든다 (옛 DB에서 스크립트가 실패하므로).
- 순서: 컬럼 보충 -> inbox 보장(5.3) -> 키 채우기. 한 쓰기 트랜잭션에서 `key IS NULL`인 프로젝트를 `created_at, id` 순으로 채운다.
  - 새 env `MAO_PROJECT_KEYS` (형식 `id=KEY,id=KEY`)에 있으면 그 값.
  - 없으면 `derive_key(id, taken)` (기존 프로젝트 전용, `board/projects/keys.py`). 결정적:
    1. `parts` = `id`를 `-`로 나눈 비어 있지 않은 조각들.
    2. 조각이 2개 이상이면 각 조각의 첫 글자를 이어 붙이고, 하나면 그 조각 전체.
    3. 대문자로 바꾸고 앞 6자만. 첫 글자가 숫자면 앞에 `P`를 붙이고 다시 6자로 자른다. 1자면 뒤에 `X`를 붙인다.
    4. 결과가 `TK`이거나 `taken`에 있으면 `n = 2, 3, ...`에 대해 `base[:6-len(str(n))] + str(n)` 중 처음 비어 있는 것.
    - 예: `mao-server` -> `MS`, `multi-agent-orchestration` -> `MAO`, `calc` -> `CALC`, `frontend` -> `FRONTE`, `3d-viewer` -> `P3V`, `tk` -> `TK2`, `calc-api` -> `CA`.
  - 유도로 정한 키는 프로젝트마다 `WARNING` 로그 (`project <id> got derived key <KEY>; set MAO_PROJECT_KEYS to choose`).
  - env 값이 형식·예약어·중복(`INBOX` 포함) 규칙을 어기면 시작을 실패시킨다 (`RuntimeError`, 메시지에 프로젝트와 이유). DB는 바뀌지 않는다. 없는 프로젝트 ID 항목은 경고 로그만.
  - 키 채우기는 `version`·`updated_at`을 올리지 않는다 (스키마 보충이지 사용자 변경이 아니다).
- 이 보드의 업그레이드 값: `MAO_PROJECT_KEYS=mao-server=MS,multi-agent-orchestration=MAO` (Q2. 두 번째 프로젝트의 실제 `id`는 7장 Q8에서 확인). 유도해도 같은 값이 나온다.
- 채운 뒤에는 `key`가 NULL인 프로젝트가 없다. 이후 env는 무시된다 (키는 불변).

### 5.3 예약 프로젝트 `inbox`

- 시작할 때마다 (`board/projects/inbox.py`의 `ensure_inbox(conn)`) 없으면 만든다:

  ```json
  {
    "id": "inbox", "key": "INBOX", "name": "Inbox",
    "repo_path": "", "default_branch": null,
    "context": "Catch-all for tasks that fit no project. Discouraged: register a project and create tasks there instead. Has no repository; start_work does not take inbox tasks.",
    "setup": [], "test_command": "", "conventions": [],
    "version": 1, "created_at": "<now>", "updated_at": "<now>"
  }
  ```
- 이미 있고 `key = 'INBOX'`, `repo_path = ''`면 아무것도 안 한다. `inbox`라는 id의 다른 프로젝트(사용자가 만든 것, `repo_path`가 비어 있지 않거나 키가 다름)가 있으면 시작을 실패시킨다 (`RuntimeError: project id inbox is reserved; ...`). 다른 프로젝트가 키 `INBOX`를 이미 쓰고 있어도 실패.
- 읽기 전용: `PATCH /projects/inbox`, `DELETE /projects/inbox`는 `409 PROJECT_RESERVED` (field 없음, message `project inbox is reserved`). `POST /projects` with `id: "inbox"`는 기존 `409 PROJECT_EXISTS`.
- `repo_path`가 빈 문자열인 프로젝트는 `inbox`뿐이다 (API의 `RepoPath`는 절대경로만 받는다). 클라이언트는 `repo_path == ""`를 "저장소 없음"으로 읽는다.
- 목록: `GET /projects`에 `inbox`도 나온다 (ID 순).
- `inbox` 태스크도 다른 태스크와 똑같이 상태·의존성·리뷰·lease 규칙을 따른다. 의존성은 inbox 안에서만 (`check_same_project` 그대로).
- `project_id`는 생성 뒤 바꿀 수 없으므로 inbox 태스크를 제 프로젝트로 옮기려면 그 프로젝트에 새로 만들고 inbox 것을 지운다. 이동 기능은 범위 밖 (7장 Q9).

### 5.4 `project_id` 필수와 claim

- `POST /tasks`: `_resolve_project`(`board/tasks/service.py:19-32`)가 `None`을 돌려주지 않는다.
  - `project_id`가 있으면 기존대로 (`422 UNKNOWN_PROJECT`).
  - 없고 `dependents`가 있으면 그 프로젝트를 물려받는다 (기존 규칙, `409 CROSS_PROJECT_DEPENDENCY` 그대로). 모든 태스크가 프로젝트를 가지므로 결과는 항상 프로젝트다.
  - 둘 다 없으면 `422 PROJECT_REQUIRED` (field `project_id`, message `project_id is required (use "inbox" only if no project fits)`).
- `TaskCreate.project_id`의 타입은 `ProjectId | None = None` 그대로 둔다 (상속 때문에). 응답 `Task.project_id`는 `str`로 좁힌다 (null이 나오지 않는다. 필드는 그대로).
- 에스컬레이션(`board/workflow/service.py:111-129`)은 지금처럼 물려받는다.
- `POST /tasks/claim-next`: `project_id`를 생략하면 `inbox`로 본다 (`ClaimRequest` 주석·README 갱신). 다른 프로젝트 태스크를 주지 않는다는 규칙은 그대로.
- `GET /tasks?project_id=`, `GET /board?project_id=`: 변화 없음.
- `tasks.project_id` 컬럼은 SQLite 제약상 NULL 허용으로 남는다. 불변식(NULL 없음)은 코드와 마이그레이션(5.8)이 지킨다.

### 5.5 태스크 ID 형식

- 모든 태스크: `<KEY>-<n>`, `n`은 1부터, 0 채움 없음. 예: `MS-1`, `MAO-103`, `INBOX-2`.
- 정렬("ID 순", "오래된 순")은 계속 `num`. README의 "ID 순" 문구(태스크 목록·보드·claim)는 "생성 순"으로 고친다.
- 입력 검증 `TaskId`: `^[A-Za-z][A-Za-z0-9]{1,5}-\d+$` (옛 `TK-0001`, 새 `MS-12`, 소문자 `ms-12` 모두 통과). 실제 존재 여부는 5.7에서.

### 5.6 번호 발급 (동시성)

- `board/tasks/ids.py`의 `allocate(conn, project_id) -> (task_id, num)`:
  - `num`: 지금처럼 `UPDATE counters SET value = value + 1 WHERE name = 'task' RETURNING value`.
  - 프로젝트의 `key`를 읽고 `INSERT INTO counters (name, value) VALUES ('key:' || ?, 1) ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value` -> `f"{key}-{n}"`.
  - `project_id`가 `None`이면 프로그래밍 오류(`ValueError`). 5.4가 미리 막는다.
- 모든 쓰기는 `BEGIN IMMEDIATE` 트랜잭션(`board/core/db.py:99-104`)이라 발급은 직렬화된다. 실패한 요청은 savepoint 롤백(`board/core/deps.py:30-35`)으로 카운터도 되돌아가므로 번호 구멍은 삭제로만 생긴다.
- 삭제된 번호는 재사용하지 않는다. 프로젝트를 지워도 `key:<KEY>` 행은 남고, 같은 키로 다시 만든 프로젝트는 이어서 센다.

### 5.7 ID 해석 (옛 ID, 대소문자)

- 새 테이블:
  ```sql
  CREATE TABLE IF NOT EXISTS task_aliases (
      old_id TEXT PRIMARY KEY,
      new_id TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_task_aliases_new ON task_aliases(new_id);
  ```
  FK 없음 (태스크를 지워도 별칭은 남아 이력 조회가 된다).
- `ids.resolve(conn, raw) -> str`: `c = raw.upper()`. `tasks`에 `c`가 있으면 `c`, 아니면 `task_aliases`에 `old_id = c`가 있으면 그 `new_id`, 아니면 `c` (이후 `load`가 404를 낸다. 지운 태스크의 이력처럼 행이 없어도 이벤트가 있으면 그대로 동작한다).
- `resolve_many(conn, ids) -> list[str]`: 각각 resolve. 결과에 중복이 생기면 (`["TK-0008", "MS-8"]`) `422 INVALID_DEPENDS` (field는 입력 필드, message `duplicate task after id resolution: MS-8`).
- 적용 지점 (빠짐없이):
  - 경로: `GET/PATCH/DELETE /tasks/{id}`, `GET /tasks/{id}/history`, `POST /tasks/{id}/status`, `POST /tasks/{id}/heartbeat`. 각 라우트가 트랜잭션 안에서 먼저 `resolve`하고, 서비스에는 정식 ID만 넘긴다.
  - 쿼리: `GET /events?task_id=`.
  - 본문: `TaskCreate.depends`, `TaskCreate.dependents`, `TaskPatch.depends` (서비스 첫 줄에서 `resolve_many`, 그 뒤 자기참조·순환·존재 검증).
- 응답에는 항상 정식 ID만 나온다 (`id`, `depends`, `dependents`, `effective_priority_from`, `Lease.task_id`, 에러의 `missing`·`pending`·`other`). 저장도 정식 ID로만 한다.
- 응답 `Task`에 `former_ids: list[str]`를 더한다 (`task_aliases`에서 `new_id = id`, `old_id` 순). 보통 `[]` 또는 `["TK-0008"]`.

### 5.8 기존 태스크 마이그레이션 (시작 시 한 번)

- 스키마 버전: `PRAGMA user_version`. `0` = 옛 형식, `1` = 이 마이그레이션 완료. 이 프로젝트의 첫 마이그레이션 장치이며 이후 스키마 변경도 같은 번호를 이어 쓴다 (5.11).
- 위치: `board/core/migrations.py`의 `migrate(db)`. `create_app`에서 순서: `Database(...)` -> 키 컬럼·inbox·키 채우기(5.2, 5.3) -> `migrate` -> `reconcile`.
- 하나의 `BEGIN IMMEDIATE` 트랜잭션. 트랜잭션 안에서 `user_version`을 다시 읽어 `>= 1`이면 아무것도 안 한다 (서버 두 개가 동시에 떠도 한 번만).
- 순서:
  1. `PRAGMA defer_foreign_keys = ON` (`task_depends` FK를 커밋 시점에 검사. 트랜잭션 안에서는 `foreign_keys`를 끌 수 없다).
  2. 진행 중 작업 경고: `lease_id IS NOT NULL`인 태스크가 있으면 `WARNING` 로그 한 줄에 그 ID들을 적는다 (업그레이드는 유휴 때 권장, Q6). 진행은 막지 않는다.
  3. 대상: `id GLOB 'TK-[0-9][0-9][0-9][0-9]*'`인 모든 태스크를 `num` 순으로. 새 형식 ID는 건드리지 않는다.
  4. 각 대상의 프로젝트 `p = project_id ?? 'inbox'`. 5.6의 프로젝트 카운터 부분으로 새 ID를 받는다 (`num`은 그대로). 프로젝트 안에서 옛 순서대로 `MS-1, MS-2, ...`, `INBOX-1, ...`.
  5. 각 `old -> new`:
     - `UPDATE tasks SET id = new, project_id = p, version = version + 1, updated_at = now WHERE id = old`
     - `UPDATE task_depends SET task_id = new WHERE task_id = old`, `... SET depends_on = new WHERE depends_on = old`
     - `UPDATE task_events SET task_id = new WHERE task_id = old` (이력이 새 ID 아래로 모인다)
     - `INSERT INTO task_aliases (old_id, new_id) VALUES (old, new)`
     - 이력 항목 하나 (`events.record`, task_id `new`): type `id_changed`, actor `system`, version = 바뀐 뒤의 task version, `changes = {"id": [old, new]}`에 프로젝트가 바뀌었으면 `"project_id": [null, "inbox"]`도, `meta = null`.
  6. 끝나면 `SELECT COUNT(*) FROM tasks WHERE project_id IS NULL`이 0이어야 한다 (아니면 예외 -> 롤백).
  7. `PRAGMA user_version = 1`.
- 바꾸지 않는 것: 지운 태스크의 이벤트(`task_id`가 옛 ID로 남고 그 ID로 이력 조회 가능), 옛 이벤트의 `changes`·`meta` 안 ID (`trigger: "TK-0001"` 등, Q7), goal·context 같은 자유 텍스트, `artifacts` (브랜치 URI 포함), lease 필드, 상태.
- 의존성 간선은 다시 검증하지 않는다. 기존 규칙상 NULL끼리만 이어질 수 있었으므로 모두 inbox 안에 남는다.
- 실패하면 트랜잭션 전체가 롤백되고 시작이 실패한다. DB는 옛 상태 그대로.
- 새 DB: 대상이 없으므로 `user_version = 1`만 쓴다.
- README의 "스키마 마이그레이션은 없다" 문단을 이 동작과 업그레이드 절차(5.10)로 바꾼다.

예: 프로젝트 `mao-server`(키 `MS`)에 `TK-0001`, `TK-0002`, `TK-0004`, 프로젝트 없는 `TK-0003`, `TK-0005`.

| 전 | 후 |
|---|---|
| `TK-0001` (mao-server) | `MS-1`, `former_ids: ["TK-0001"]` |
| `TK-0002` (mao-server, depends `TK-0001`) | `MS-2`, depends `["MS-1"]` |
| `TK-0003` (프로젝트 없음) | `INBOX-1`, `project_id: "inbox"` |
| `TK-0004` (mao-server) | `MS-3`. 다음 새 태스크는 `MS-4` |
| `TK-0005` (프로젝트 없음, depends `TK-0003`) | `INBOX-2`, depends `["INBOX-1"]`. 다음 inbox 태스크는 `INBOX-3` |

마이그레이션 뒤 `GET /tasks/TK-0002`(또는 `/tasks/ms-2`):

```json
{
  "id": "MS-2",
  "former_ids": ["TK-0002"],
  "project_id": "mao-server",
  "status": "WAITING",
  "depends": ["MS-1"],
  "dependents": [],
  "version": 4,
  "...": "나머지 필드는 지금과 같다"
}
```

`GET /tasks/INBOX-1/history`의 마지막 항목:

```json
{ "id": 58, "task_id": "INBOX-1", "type": "id_changed", "actor": "system", "version": 3,
  "changes": {"id": ["TK-0003", "INBOX-1"], "project_id": [null, "inbox"]}, "meta": null,
  "at": "2026-12-01T09:00:00Z" }
```

`GET /projects/mao-server`: 기존 필드에 `"key": "MS"`가 더해진다.

### 5.9 MCP (Multi-Agent-Orchestration)

- 브랜치·worktree 이름: 새 태스크는 지금 규칙 그대로 `mao/<id.lower()>` -> `mao/ms-12`, worktree `.mao-worktrees/ms-12[-review]`. 소문자라 Windows에서도 안전하다.
- 옮겨진 태스크(Q5): `_prepare`(`mao_mcp/work.py:189-221`)의 후보는 `[task["id"], *task.get("former_ids", [])]`. 각각 `mao/<c.lower()>` 중 **이미 있는 첫 브랜치**를 쓰고, 없으면 `mao/<id.lower()>`로 새로 만든다. worktree 폴더 이름도 고른 후보에서 만든다 (`tk-0008`, `tk-0008-review`). artifacts의 브랜치 URI와 이어서 하는 작업이 그대로 맞는다. 기존 `mao/tk-*` 브랜치는 이름을 바꾸거나 지우지 않는다.
- `start_work(assignee, project_id)`: 프로젝트를 읽은 뒤, **claim 전에** `project["repo_path"] == ""`면 `ToolFailure("ERROR NO_REPO: project inbox has no repository, so start_work cannot take its tasks. Recreate the task in a real project (and delete the inbox one), or handle it without a worktree.", "NO_REPO")`. 태스크를 claim하지 않으므로 lease·상태 변화가 없다.
- `create_project`: `key: str` **필수** 인자 (`id`, `name` 다음). 설명: `key: 2-6 chars [A-Z0-9], starts with a letter, unique, immutable; task IDs become <KEY>-<n>`.
- `create_task`: `project_id: str` 필수로 바꾼다. 설명에 `use "inbox" only if no project fits (discouraged)`. `block_work`는 그대로 (`dependents` 상속, 5.4).
- `fmt.PROJECT_FIELDS`에 `key`, `project_line`은 `id [KEY]: name (repo_path or "no repo")`. `task_line`의 `<project>`는 항상 나온다 (코드 변경 없음).
- 태스크 ID를 받는 다른 도구는 문자열을 그대로 넘기므로 바꿀 것이 없다. 서버가 옛 ID·소문자를 해석한다.
- 세션이 들고 있는 작업(`_held`)은 `start_work` 때의 `task["id"]`를 키로 쓴다. 업그레이드를 걸친 세션은 옛 ID로 들고 있고 heartbeat는 별칭으로 계속 성공하지만, 그 세션의 도구에는 옛 ID를 써야 한다. 그래서 유휴 때 업그레이드한다(5.10).
- 문서: `docs/mcp.md`의 시그니처·`TK-` 예시, `.claude/agents/orchestrator.md:91`의 `TK-x` -> `<task>`, `:25`에 inbox 비권장 한 줄.
- 테스트: `tests/integration`의 `create_project`에 키를, `create_task`에 프로젝트를 주고 `TK-0` 단언을 새 ID로 바꾼다.

### 5.10 업그레이드 절차 (README에 적는다)

1. 진행 중 작업(IN_PROGRESS, lease가 있는 REVIEW)을 끝내거나 돌려놓는다. MCP 세션을 닫는다.
2. 서버를 멈추고 DB 파일을 복사해 둔다.
3. `MAO_PROJECT_KEYS=mao-server=MS,multi-agent-orchestration=MAO`를 설정하고 새 서버를 띄운다. 시작 로그에서 키와 마이그레이션 결과를 확인한다.
4. MCP를 Step 5·6이 들어간 버전으로 바꾼다.

### 5.11 TK-0004(상태 설계)와 겹치는 곳

- 둘 다 `board/tasks/models.py`, `README.md`의 이력 이벤트·태스크 표, `board/core/db.py`를 고칠 수 있다. 의미 충돌은 없다 (마이그레이션은 `status`를 읽지도 쓰지도 않는다). 늦게 들어가는 쪽이 rebase한다.
- TK-0004가 기존 행을 옮겨야 하면 5.8의 `user_version` 장치를 같이 쓰고 다음 번호(`2`)를 쓴다.
- `reconcile`은 마이그레이션 뒤에 돈다. TK-0004가 `reconcile`을 바꿔도 순서는 같다.

## 6. 구현 계획

순서: 1 -> 2 -> 3 -> 4 -> 5 -> 6. 5와 6은 다른 저장소(Multi-Agent-Orchestration)이며 서버 1~4가 끝난 뒤 한다. Step 2~4는 같은 릴리스로 배포한다 (Step 2만 배포하면 옛 NULL 태스크를 claim으로 받을 수 없다).

### Step 1: Projects require an immutable unique `key`; existing ones are backfilled and a read-only `inbox` project exists
- depends: none
- files: board/core/db.py, board/core/config.py, board/core/fields.py, board/projects/keys.py, board/projects/inbox.py, board/projects/models.py, board/projects/service.py, board/main.py, tests/projects/test_project_keys.py, tests/projects/test_projects.py, README.md
- context: Implement docs/design/task-ids.md 5.1, 5.2, 5.3. Key is required on ProjectCreate, returned on Project. Startup in create_app: add column/index, ensure_inbox, then backfill NULL keys (MAO_PROJECT_KEYS env, else derive_key). PATCH/DELETE inbox -> 409 PROJECT_RESERVED. Existing project tests must now send a key.
- constraints: Do not change task ID allocation or task project rules (step 2). No `key` in ProjectPatch. Backfill does not bump project version. Do not remove existing project fields or error codes.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. New tests: missing key 422, lowercase input, length/format, reserved TK, PROJECT_KEY_EXISTS (incl. INBOX), PATCH key 422, inbox exists with repo_path "" and is read-only, user project named inbox fails startup, 5.2 derive examples, backfill of old DB with/without env, bad env fails startup. README updated.

### Step 2: Every new task needs a project and gets a `<KEY>-<n>` ID; claim without project_id means inbox
- depends: 1
- files: board/tasks/ids.py, board/tasks/service.py, board/tasks/models.py, board/core/fields.py, board/workflow/models.py, board/workflow/service.py, tests/helpers.py, tests/tasks/, tests/workflow/, tests/projects/test_projects.py, README.md
- context: Implement docs/design/task-ids.md 5.4, 5.5, 5.6. allocate() in board/tasks/ids.py replaces the TK- id in create_task. No project and no dependents -> 422 PROJECT_REQUIRED. claim_next: omitted project_id = inbox. tests/helpers.make defaults project_id "inbox"; rewrite TK-000n asserts (all unscoped today) to INBOX-n.
- constraints: Keep `num` as the only sort key. Keep project inheritance from dependents. No id resolution or aliases yet (step 3), no migration (step 4). Do not change test intent while rewriting IDs.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests: first MS task is MS-1, projects count independently, missing project -> 422 PROJECT_REQUIRED, blocker via dependents inherits project, escalation gets the key, numbers not reused (also after project delete + re-create with same key), claim without project_id gets inbox tasks only, concurrent creates via `server_url` get distinct gapless numbers.

### Step 3: Task IDs resolve case-insensitively and through `task_aliases`; tasks expose `former_ids`
- depends: 2
- files: board/core/db.py, board/tasks/ids.py, board/tasks/api.py, board/workflow/api.py, board/tasks/service.py, board/tasks/queries.py, board/tasks/models.py, tests/tasks/test_task_ids.py, README.md
- context: Implement docs/design/task-ids.md 5.7. Add task_aliases table; resolve/resolve_many in board/tasks/ids.py. Apply at every point listed in 5.7 (6 path routes, /events task_id, depends/dependents bodies). hydrate fills former_ids. Tests can insert alias rows with sqlite3 directly since the migration comes in step 4.
- constraints: Services receive only canonical IDs; responses and stored rows never contain an alias or lowercase ID. No migration logic here. Existing fields and error codes unchanged.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests: lowercase id works on every route in 5.7; an alias row makes GET/PATCH/status/heartbeat/history/events and depends work under the old id, returning the new id; old+new of one task in depends -> 422 INVALID_DEPENDS; former_ids is [] for normal tasks.

### Step 4: Startup migration renames all TK- tasks to `<KEY>-<n>`, moving project-less ones to inbox, with an `id_changed` entry
- depends: 3
- files: board/core/migrations.py, board/main.py, board/tasks/models.py, tests/core/test_migration.py, README.md
- context: Implement docs/design/task-ids.md 5.8 (PRAGMA user_version 0 -> 1) and document 5.10 in README. Call migrate after key backfill/inbox and before reconcile in create_app. Tests build an old DB file with sqlite3 from a legacy DDL copy in the test (keyless projects, TK- ids with and without project, depends, events, a deleted task, a leased task) and open it with create_app.
- constraints: One transaction; any failure leaves the DB untouched. Do not touch free text, artifacts, statuses, leases, or old events' changes/meta (Q7). Do not edit docs/design/statuses.md.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests check the 5.8 example table: ids in num order per project, unscoped -> INBOX-n with project inbox, depends rewritten, old events under new id, one id_changed event as in 5.8, version+1, aliases work, next id continues, no NULL project left, leased-task warning logged, second startup no-op, deleted task history via old id.

### Step 5: MCP requires project `key` and `project_id`, refuses inbox in start_work, and shows keys (Multi-Agent-Orchestration repo)
- depends: 4
- files: mao_mcp/server.py, mao_mcp/orchestrator.py, mao_mcp/fmt.py, mao_mcp/work.py, docs/mcp.md, .claude/agents/orchestrator.md, tests/integration/
- context: Work in the Multi-Agent-Orchestration repo. Implement docs/design/task-ids.md (MAO-server) 5.9 except legacy branch reuse (step 6): create_project `key` required, create_task `project_id` required, NO_REPO check in start_work before claim, key in PROJECT_FIELDS/project_line. Integration tests run against a MAO-server checkout with steps 1-4; update their projects, IDs and asserts.
- constraints: start_work must not claim inbox tasks. block_work keeps relying on dependents. Do not change other tool signatures. Do not touch existing branches or worktrees.
- acceptance_criteria: `pytest` in that repo passes. Tests: create_project without key fails, with key shows it; create_task without project fails; start_work('coder', 'inbox') returns ERROR NO_REPO and the task stays TODO with no lease; a new project task gets branch mao/<key>-<n> lowercase.

### Step 6: MCP start_work reuses a migrated task's legacy `mao/tk-*` branch and worktree (Multi-Agent-Orchestration repo)
- depends: 5
- files: mao_mcp/work.py, tests/integration/test_mcp_work.py, docs/mcp.md
- context: Work in the Multi-Agent-Orchestration repo. Implement the branch-candidate rule of docs/design/task-ids.md (MAO-server) 5.9: _prepare (mao_mcp/work.py:189-221) picks the first existing branch among task id and former_ids, and names the worktree after it. Tests create a branch mao/tk-0001 and a server task whose former_ids is ["TK-0001"] (alias row in the server DB, or a migrated legacy DB).
- constraints: Never rename, delete or move existing branches or worktrees. Must keep working against a server without `former_ids` (use .get).
- acceptance_criteria: `pytest` in that repo passes. Tests: start_work on a task with former_ids ["TK-0001"] and existing mao/tk-0001 reuses that branch and worktree .mao-worktrees/tk-0001 (work and review stages); without a legacy branch it creates mao/<id.lower()>; finish_work records the legacy branch URI.

## 7. 열린 질문

1판의 질문은 모두 답을 받았다.

| 질문 | 답 | 반영 |
|---|---|---|
| Q1 `key` 필수? | 필수, 유일. 새 프로젝트에 유도 없음 | 5.1, 5.2(유도는 기존 프로젝트 채우기에만) |
| Q2 기존 프로젝트 키 | `MS`, `MAO` | 5.2, 5.10 |
| Q3 프로젝트 없는 태스크 | 모든 태스크에 `project_id`. `TK-` 형식 없음. 예약 `inbox`/`INBOX`(비권장), 마이그레이션이 옮김 | 5.3, 5.4, 5.8 |
| Q4 키 최소 길이 | 2자 | 5.1 |
| Q5 옛 브랜치 | `mao/tk-*` 이름 유지 | 5.9, Step 6 |
| Q6 업그레이드 시점 | 유휴 때 (권장) | 5.8 경고 로그, 5.10 |
| Q7 옛 이벤트 안의 ID | 그대로 | 5.8 |

새 질문:

8. **Multi-Agent-Orchestration 프로젝트의 실제 `id`**: 이 문서는 `multi-agent-orchestration`으로 가정했다. 다르면 5.10의 `MAO_PROJECT_KEYS` 값만 바뀐다 (유도 결과는 다를 수 있으므로 env를 꼭 쓴다). 권장: 업그레이드 전에 `GET /projects`로 확인. Step 4의 README 업그레이드 예시가 이 값을 쓴다.
9. **inbox 태스크를 다른 프로젝트로 옮기는 기능**: (a) 없음, 새로 만들고 지운다 (권장: `project_id` 불변 규칙과 ID 체계가 그대로다) (b) "move" API: 새 ID 발급 + 별칭 추가. 쓸모는 있지만 권장하지 않는 inbox를 위해 범위를 키운다. 이 설계는 (a)이며 어느 Step도 기다리지 않는다.
10. **`project_id` 필수의 범위** (3.4): (a) `dependents` 상속 허용 (권장: MCP `block_work`와 에스컬레이션이 그대로 동작) (b) 요청마다 `project_id` 필수: Step 2가 상속을 지우고 Step 5가 `block_work`에 보유 태스크의 `project_id`를 넣어야 한다. Step 2와 5가 이 답을 따른다 (문서는 (a)).
