# 프로젝트별 태스크 ID (`<KEY>-<n>`)

상태: 설계안 (TK-0008). 구현은 6장의 단계로 나눈다.

## 1. 문제

태스크 ID는 보드 전체에서 하나의 카운터로 발급된다 (`TK-0001`, `TK-0002`, ...).

- `board/tasks/service.py:43-44`: `counters`의 `'task'` 값을 올려 `f"TK-{num:04d}"`를 만든다. 프로젝트와 무관하다.
- 여러 프로젝트가 한 보드를 쓰면 한 프로젝트의 태스크 번호가 띄엄띄엄 뛰고(`TK-0003`, `TK-0009`, ...) ID만 봐서는 어느 프로젝트인지 알 수 없다.
- 사용자는 `MS-12`처럼 프로젝트 키와 프로젝트 안의 번호로 된 ID를 원한다.

사용자가 정한 것 (입력이며 선택지가 아니다):

- 프로젝트마다 등록할 때 `key`를 준다. `id` slug와는 별개이고 최대 6자다.
- 번호는 프로젝트마다 따로 센다.
- 기존 태스크도 새 형식으로 옮긴다. 옮겨진 태스크의 이력에는 ID가 바뀌었다는(old -> new) 짧은 항목을 하나 남긴다.

## 2. 현재 동작

| 위치 | 하는 일 |
|---|---|
| `board/core/db.py:8-9` | `tasks.id TEXT PRIMARY KEY`, `num INTEGER NOT NULL UNIQUE` (전역 생성 순서) |
| `board/core/db.py:31-36` | `task_depends(task_id, depends_on)`: 둘 다 `tasks(id)` FK, `ON UPDATE` 없음 |
| `board/core/db.py:42-52` | `task_events.task_id`: FK 없음 (삭제 후에도 이력 유지). `changes`·`meta` JSON 안에도 ID가 들어간다 (`trigger`, `pending`, `depends`) |
| `board/core/db.py:54-66` | `projects`: `key` 컬럼 없음 |
| `board/core/db.py:71-75, 88` | `counters('task')`: 삭제된 ID를 재사용하지 않는 전역 카운터 |
| `board/core/db.py:85-87` | 시작할 때 `CREATE TABLE IF NOT EXISTS`만 실행. 마이그레이션 수단이 없다 (README "스키마 마이그레이션은 없다") |
| `board/core/fields.py:92` | `TaskId = ^TK-\d{4,}$`. `Depends`(`:106`)가 사용: `TaskCreate.depends`, `dependents`, `TaskPatch.depends` |
| `board/core/fields.py:93` | `ProjectId = ^[a-z0-9][a-z0-9-]{0,31}$` |
| `board/tasks/service.py:35-65` | `create_task`: ID 발급, `depends`·`dependents` 검증·연결 |
| `board/tasks/service.py:68-89` | `update_task`, `delete_task`: 경로의 `task_id`를 그대로 SQL에 씀 |
| `board/tasks/queries.py:86-91` | `load`: `WHERE id = ?`, 없으면 404 `TASK_NOT_FOUND` |
| `board/tasks/queries.py:52-83` | `hydrate`: `num` 제거, `depends`/`dependents` 채움 |
| `board/tasks/events.py:30-42` | `task_history`, `list_events(task_id=)`: `task_events.task_id`로 직접 조회 |
| `board/tasks/api.py:27-58` | 경로 `{task_id}`: get, patch, delete, history. 쿼리 `task_id`: `/events` |
| `board/workflow/api.py:18-27` | 경로 `{task_id}`: status, heartbeat |
| `board/workflow/service.py:70-108` | `change_status`: 인자 `task_id`를 `sync_dependents`, `get_task`에 그대로 씀 |
| `board/workflow/service.py:177-184` | `heartbeat`: `UPDATE ... WHERE id = task_id`, 응답 `task_id` |
| `board/workflow/service.py:111-129` | 에스컬레이션: goal·context에 `task['id']` 문자열 포함, `dependents`로 프로젝트 상속 |
| `board/tasks/graph.py`, `queries.py`, `workflow/service.py` | `ORDER BY num`: 목록·claim·보드의 "오래된 순". ID 문자열 정렬은 쓰지 않는다 |
| `board/projects/service.py:42-49` | `create_project`: `key` 없음 |
| `README.md:114, 145, 264-267, 281, 296` | `TK-0001` 형식 설명과 예시 |
| Multi-Agent-Orchestration `mao_mcp/work.py:36-38, 197-198` | 브랜치 `mao/<id.lower()>`, worktree 폴더 `<id.lower()>[-review]` |
| 같은 저장소 `mao_mcp/server.py:184-204`, `orchestrator.py:96-104`, `fmt.py:31-33` | `create_project` 도구 입력, 프로젝트 필드 목록 (`key` 없음) |
| 같은 저장소 `.claude/agents/orchestrator.md:91` | 에스컬레이션 goal 패턴 `Resolve repeated review rejection of TK-x` |
| 기존 git 브랜치 | 이 저장소: `mao/tk-0001`, `mao/tk-0002`, `mao/tk-0004`, `mao/tk-0008`. 태스크 `artifacts`에 `git+file://...#mao/tk-0008` URI로 기록됨 |

## 3. 선택지

### A. 전역 ID 유지 + 표시용 `ref` 필드 추가

`id`는 `TK-0001` 그대로, 응답에 `ref: "MS-12"`를 더한다.

- 장점: 마이그레이션 없음, 호환성 완벽.
- 단점: ID가 두 개라 사람과 에이전트가 섞어 쓴다. 브랜치·경로·depends는 여전히 `TK-`. 사용자의 "기존 태스크를 새 형식으로 옮긴다"는 결정과 맞지 않는다.

### B. `id`를 `<KEY>-<n>`으로 바꾸고 제자리 마이그레이션 + 옛 ID 별칭 (채택)

새 태스크는 프로젝트 키로 발급한다. 시작할 때 기존 프로젝트 태스크의 `id`를 바꾸고, `task_aliases(old_id -> new_id)`를 남겨 옛 ID로 오는 요청도 새 태스크로 풀어 준다.

- 장점: ID가 하나. 진행 중인 워커(heartbeat `TK-0008`), 문서·context에 적힌 옛 ID, artifacts의 브랜치 URI가 계속 동작한다.
- 단점: 첫 스키마 마이그레이션 코드가 생긴다. 모든 ID 입력 지점에 별칭 해석이 필요하다.

### C. B와 같되 별칭 없이 한 번에 전환

- 장점: 코드가 가장 단순하다.
- 단점: 마이그레이션 순간 들고 있던 lease, MCP 세션, context 속 ID가 404가 된다. 여러 팀이 공유하는 API를 깨뜨리므로 컨벤션("필드를 지우거나 바꾸지 않는다")에 어긋난다.

### 카운터 저장 위치 (B의 세부)

| 방법 | 평가 |
|---|---|
| `MAX(n)+1` 계산 | 마지막 태스크를 지우면 번호가 재사용된다. 현재 "삭제돼도 재사용 안 함" 규칙 위반 |
| `projects.task_seq` 컬럼 | 프로젝트를 지우고 같은 키로 다시 만들면 1부터 다시 세서 삭제된 태스크의 이력 ID와 겹친다 |
| `counters`에 키별 행 `key:<KEY>` (채택) | 프로젝트 삭제 뒤에도 남으므로 같은 키는 계속 이어서 센다. 기존 테이블 재사용 |

## 4. 결정

**B**를 택한다. 요구한 ID 형식을 지키면서 공유 API를 깨지 않는 유일한 안이다. 세부 결정:

- 프로젝트 태스크만 `<KEY>-<n>`. 프로젝트 없는 태스크는 지금처럼 `TK-<num:04d>`이고 마이그레이션 대상이 아니다. 키 `TK`는 예약어로 막는다. 그래서 옛 ID와 새 ID는 절대 겹치지 않는다.
- 카운터는 `counters`의 `key:<KEY>` 행. `num`(전역 생성 순서)은 그대로 두고 계속 정렬에 쓴다.
- `key`는 API에서 선택 입력이고, 생략하면 `id`에서 유도한다 (호환성. 7장 Q1).
- 기존 브랜치는 이름을 바꾸지 않는다. MCP가 옛 이름의 브랜치를 찾아 그대로 쓴다 (7장 Q5).

## 5. 명세

### 5.1 프로젝트 `key`

- 형식: `^[A-Z][A-Z0-9]{1,5}$`, 즉 영문 대문자로 시작하는 2~6자 영숫자. 입력은 대소문자를 가리지 않고 대문자로 바꿔 저장한다 (`ms` -> `MS`). 검증은 대문자로 바꾼 뒤에 한다.
- 예약어: `TK`. 쓰면 `422 VALIDATION_ERROR` (field `key`, message `key TK is reserved`).
- 유일: 다른 프로젝트가 쓰는 키면 `409 PROJECT_KEY_EXISTS` (field `key`, `project_id`에 그 키를 가진 프로젝트).
- 바꿀 수 없음: `ProjectPatch`에 `key`를 넣지 않는다. 보내면 기존 Strict 규칙대로 `422 VALIDATION_ERROR` (extra field).
- 생략 시 유도 (`derive_key(id, taken)`), 결정적:
  1. `parts` = `id`를 `-`로 나눈 비어 있지 않은 조각들.
  2. 조각이 2개 이상이면 각 조각의 첫 글자를 이어 붙이고, 하나면 그 조각 전체.
  3. 대문자로 바꾸고 앞 6자만.
  4. 첫 글자가 숫자면 앞에 `P`를 붙이고 다시 6자로 자른다.
  5. 1자면 뒤에 `X`를 붙인다.
  6. 결과가 `TK`이거나 `taken`에 있으면 `n = 2, 3, ...`에 대해 `base[:6-len(str(n))] + str(n)` 중 처음 비어 있는 것.
  - 예: `mao-server` -> `MS`, `multi-agent-orchestration` -> `MAO`, `calc` -> `CALC`, `frontend` -> `FRONTE`, `3d-viewer` -> `P3V`, `tk` -> `TK2`, `calc-api` -> `CA`.
- `key`를 직접 주고 그 키가 이미 쓰이면 유도하지 않고 409.
- 응답 `Project`에 `key: str` 필드를 더한다 (추가만).

### 5.2 기존 프로젝트의 키 채우기 (시작 시)

- 스키마: 새 DB는 `projects.key TEXT`를 바로 갖는다. 기존 DB는 `PRAGMA table_info(projects)`에 `key`가 없으면 `ALTER TABLE projects ADD COLUMN key TEXT`. 그 뒤 `CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_key ON projects(key)`. 인덱스는 `SCHEMA` 스크립트가 아니라 컬럼 확인 뒤에 만든다 (옛 DB에서 스크립트가 실패하므로).
- 시작할 때마다, 하나의 쓰기 트랜잭션에서 `key IS NULL`인 프로젝트를 `created_at, id` 순으로 채운다.
  - 새 env `MAO_PROJECT_KEYS` (예: `mao-server=MS,multi-agent-orchestration=MAO`)에 있으면 그 값, 없으면 5.1 유도.
  - env 값이 형식·예약어·중복 규칙을 어기면 시작을 실패시킨다 (`RuntimeError`, 메시지에 프로젝트와 이유). DB는 바뀌지 않는다. 없는 프로젝트 ID 항목은 경고 로그만 남긴다.
  - 키 채우기는 `version`·`updated_at`을 올리지 않는다 (스키마 보충이지 사용자 변경이 아니다).
- 채운 뒤에는 `key`가 NULL인 프로젝트가 없다. 이후 env는 무시된다 (키는 불변).

### 5.3 태스크 ID 형식

| 태스크 | 형식 | 예 |
|---|---|---|
| 프로젝트 태스크 | `<KEY>-<n>`, `n`은 1부터, 0 채움 없음 | `MS-1`, `MS-12`, `MAO-103` |
| 프로젝트 없는 태스크 | 그대로 `TK-<num:04d>` (전역 `num`) | `TK-0005` |

- 프로젝트 없는 태스크의 번호는 전역 `num`이라 프로젝트 태스크와 섞여 사이가 뜬다 (지금과 같은 성질).
- 정렬("ID 순", "오래된 순")은 계속 `num`. README의 "ID 순" 문구는 "생성 순"으로 고친다.
- 입력 검증 `TaskId`: `^[A-Za-z][A-Za-z0-9]{1,5}-\d+$` (옛 `TK-0001`, 새 `MS-12`, 소문자 `ms-12` 모두 통과). 실제 존재 여부는 5.5에서.

### 5.4 번호 발급 (동시성)

- `board/tasks/ids.py`의 `allocate(conn, project_id) -> (task_id, num)`:
  - `num`: 지금처럼 `UPDATE counters SET value = value + 1 WHERE name = 'task' RETURNING value`.
  - `project_id`가 없으면 `TK-{num:04d}`.
  - 있으면 프로젝트의 `key`를 읽고 `INSERT INTO counters (name, value) VALUES ('key:' || ?, 1) ON CONFLICT(name) DO UPDATE SET value = value + 1 RETURNING value` -> `f"{key}-{n}"`.
- 모든 쓰기는 `BEGIN IMMEDIATE` 트랜잭션(`board/core/db.py:99-104`)이라 발급은 직렬화된다. 실패한 요청은 savepoint 롤백(`board/core/deps.py:30-35`)으로 카운터도 되돌아가므로 번호 구멍은 삭제로만 생긴다.
- 삭제된 번호는 재사용하지 않는다. 프로젝트를 지워도 `key:<KEY>` 행은 남고, 같은 키로 다시 만든 프로젝트는 이어서 센다.
- 에스컬레이션 태스크(`board/workflow/service.py:120`)는 `dependents`에서 프로젝트를 물려받으므로 같은 키로 발급된다. 별도 처리 없음.

### 5.5 ID 해석 (옛 ID, 대소문자)

- 새 테이블:
  ```sql
  CREATE TABLE IF NOT EXISTS task_aliases (
      old_id TEXT PRIMARY KEY,
      new_id TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_task_aliases_new ON task_aliases(new_id);
  ```
  FK 없음 (태스크를 지워도 별칭은 남아 이력 조회가 된다).
- `ids.resolve(conn, raw) -> str`: `c = raw.upper()`. `tasks`에 `c`가 있으면 `c`, 아니면 `task_aliases`에 `old_id = c`가 있으면 그 `new_id`, 아니면 `c` (이후 `load`가 404를 낸다). 지운 태스크의 이력처럼 행이 없어도 이벤트가 있으면 그대로 동작한다.
- `resolve_many(conn, ids) -> list[str]`: 각각 resolve. 결과에 중복이 생기면 (`["TK-0008", "MS-8"]`) `422 INVALID_DEPENDS` (field는 입력 필드, message `duplicate task after id resolution: MS-8`).
- 적용 지점 (빠짐없이):
  - 경로: `GET/PATCH/DELETE /tasks/{id}`, `GET /tasks/{id}/history`, `POST /tasks/{id}/status`, `POST /tasks/{id}/heartbeat`. 각 라우트가 트랜잭션 안에서 먼저 `resolve`하고, 서비스에는 정식 ID만 넘긴다.
  - 쿼리: `GET /events?task_id=`.
  - 본문: `TaskCreate.depends`, `TaskCreate.dependents`, `TaskPatch.depends` (서비스 첫 줄에서 `resolve_many`, 그 뒤 자기참조·순환·존재 검증).
- 응답에는 항상 정식 ID만 나온다 (`id`, `depends`, `dependents`, `effective_priority_from`, `Lease.task_id`, 에러의 `missing`·`pending`·`other`). 저장도 정식 ID로만 한다.
- 응답 `Task`에 `former_ids: list[str]`를 더한다 (`task_aliases`에서 `new_id = id`, `old_id` 순). 보통 `[]` 또는 `["TK-0008"]`.

### 5.6 기존 태스크 마이그레이션 (시작 시 한 번)

- 스키마 버전: `PRAGMA user_version`. `0` = 옛 형식, `1` = 이 마이그레이션 완료. 이 프로젝트의 첫 마이그레이션 장치이며 이후 스키마 변경도 같은 번호를 이어 쓴다 (TK-0004 참고, 5.9).
- 위치: `board/core/migrations.py`의 `migrate(db)`. `create_app`이 `Database(...)` 직후, 5.2 키 채우기 다음, `reconcile` 전에 부른다.
- 하나의 `BEGIN IMMEDIATE` 트랜잭션. 트랜잭션 안에서 `user_version`을 다시 읽어 `>= 1`이면 아무것도 안 한다 (서버 두 개가 동시에 떠도 한 번만).
- 순서:
  1. `PRAGMA defer_foreign_keys = ON` (`task_depends` FK를 커밋 시점에 검사. 트랜잭션 안에서는 `foreign_keys`를 끌 수 없다).
  2. 대상: `project_id IS NOT NULL AND id GLOB 'TK-[0-9][0-9][0-9][0-9]*'`인 태스크를 `num` 순으로. 새 형식 ID는 건드리지 않는다.
  3. 각 대상에 `allocate`의 프로젝트 카운터 부분(5.4)으로 새 ID를 받는다 (`num`은 그대로). 프로젝트 안에서 옛 순서대로 `MS-1, MS-2, ...`.
  4. 각 `old -> new`:
     - `UPDATE tasks SET id = new, version = version + 1, updated_at = now WHERE id = old`
     - `UPDATE task_depends SET task_id = new WHERE task_id = old`, `... SET depends_on = new WHERE depends_on = old`
     - `UPDATE task_events SET task_id = new WHERE task_id = old` (이력이 새 ID 아래로 모인다)
     - `INSERT INTO task_aliases (old_id, new_id) VALUES (old, new)`
     - 이력 항목 하나 (`events.record`): type `id_changed`, actor `system`, version = 바뀐 뒤의 task version, `changes = {"id": [old, new]}`, `meta = null`.
  5. `PRAGMA user_version = 1`.
- 바꾸지 않는 것: 프로젝트 없는 태스크, 지운 태스크의 이벤트(`task_id`가 옛 ID로 남고 그 ID로 이력 조회 가능), 옛 이벤트의 `changes`·`meta` 안 ID (`trigger: "TK-0001"` 등, 기록 그대로. resolve로 찾을 수 있다), goal·context 같은 자유 텍스트, `artifacts` (브랜치 URI 포함), lease 필드.
- 실패하면 트랜잭션 전체가 롤백되고 시작이 실패한다. DB는 옛 상태 그대로.
- 새 DB: 대상이 없으므로 `user_version = 1`만 쓴다.
- README의 "스키마 마이그레이션은 없다" 문단을 이 동작으로 바꾼다.

예: 프로젝트 `mao-server`(키 `MS`)에 `TK-0001`, `TK-0002`, `TK-0004`, 프로젝트 없는 `TK-0003`.

| 전 | 후 |
|---|---|
| `TK-0001` (mao-server) | `MS-1`, `former_ids: ["TK-0001"]` |
| `TK-0002` (mao-server, depends `TK-0001`) | `MS-2`, depends `["MS-1"]` |
| `TK-0003` (프로젝트 없음) | `TK-0003` 그대로 |
| `TK-0004` (mao-server) | `MS-3`. 다음 새 태스크는 `MS-4` |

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

`GET /tasks/MS-2/history`의 마지막 항목:

```json
{ "id": 57, "task_id": "MS-2", "type": "id_changed", "actor": "system", "version": 4,
  "changes": {"id": ["TK-0002", "MS-2"]}, "meta": null, "at": "2026-12-01T09:00:00Z" }
```

`GET /projects/mao-server`: 기존 필드에 `"key": "MS"`가 더해진다.

### 5.7 브랜치와 worktree 이름 (MCP, Multi-Agent-Orchestration)

- 새 태스크: 지금 규칙 그대로 `mao/<id.lower()>` -> `mao/ms-12`, worktree `.mao-worktrees/ms-12[-review]`. 소문자라서 대소문자를 구분하지 않는 Windows 파일시스템에서도 안전하다.
- 옮겨진 태스크: `start_work`의 `_prepare`(`mao_mcp/work.py:189-221`)가 브랜치 이름을 이렇게 고른다. 후보는 `[task["id"], *task.get("former_ids", [])]`이고, 각각 `mao/<c.lower()>` 중 **이미 있는 첫 브랜치**를 쓴다. 없으면 `mao/<id.lower()>`로 새로 만든다. worktree 폴더 이름도 고른 후보에서 만든다 (`tk-0008`, `tk-0008-review`). 그래서 옛 worktree가 등록돼 있어도 충돌하지 않고, artifacts의 브랜치 URI와 이어서 하는 작업이 그대로 맞는다.
- 기존 `mao/tk-*` 브랜치는 자동으로 이름을 바꾸거나 지우지 않는다. 병합 뒤 정리는 사람이 한다.
- `former_ids`가 없는 옛 서버를 상대해도 `.get(..., [])`라서 지금과 같이 동작한다.

### 5.8 MCP 도구 입력

- `create_project`에 `key: str | None = None`. 도구 설명: `key: 2-6 chars [A-Z0-9], starts with a letter, immutable; omitted = derived from id`. `drop_none`으로 생략 시 보내지 않는다.
- `fmt.PROJECT_FIELDS`에 `key`를 더한다 (`project_line`에도 키 표시).
- 태스크 ID를 받는 도구(`get_task`, `update_task`, `change_status`, `task_history`, `finish_work`, `request_changes`, `release_work`, `block_work`, `drop_work`, `create_task(depends=...)`)는 문자열을 그대로 서버에 넘기므로 바꿀 것이 없다. 서버가 옛 ID·소문자를 해석한다.
- 세션이 들고 있는 작업(`_held`)은 `start_work` 때의 `task["id"]`를 키로 쓴다. 서버 업그레이드를 걸친 세션은 옛 ID로 들고 있고, heartbeat는 별칭으로 계속 성공한다. 이 세션의 도구에는 옛 ID를 써야 한다. 그래서 업그레이드 전에 진행 중인 작업을 비우기를 권한다 (7장 Q6).
- `.claude/agents/orchestrator.md:91`의 `TK-x`를 `<task>`로 바꾼다.
- `tests/integration`은 프로젝트 없는 태스크를 쓰므로 `TK-0001` 단언이 그대로 통과한다. 프로젝트 태스크를 쓰는 테스트만 새 ID에 맞춘다.

### 5.9 TK-0004(상태 설계)와 겹치는 곳

- 둘 다 `board/tasks/models.py`(Event `type` 주석, `Task` 모델), `README.md`의 이력 이벤트·태스크 표, `board/core/db.py`를 고칠 수 있다. 의미 충돌은 없다 (ID는 상태를 건드리지 않고, 마이그레이션은 `status`를 읽지도 쓰지도 않는다). 늦게 들어가는 쪽이 rebase한다.
- TK-0004가 기존 행의 상태 값을 옮겨야 하면 5.6의 `user_version` 장치를 같이 쓰고 다음 번호(`2`)를 쓴다. 두 설계가 각자 다른 장치를 만들지 않는다.
- `reconcile`은 마이그레이션 뒤에 돈다. TK-0004가 `reconcile`을 바꿔도 순서는 같다.

## 6. 구현 계획

순서: 1 -> 2 -> 3 -> 4, 5 (4와 5는 다른 저장소라 동시에 해도 된다).

### Step 1: Projects have an immutable, unique `key` (given or derived from id), and existing projects get one at startup
- depends: none
- files: board/core/db.py, board/core/config.py, board/core/fields.py, board/projects/keys.py, board/projects/models.py, board/projects/service.py, board/main.py, tests/projects/test_project_keys.py, README.md
- context: Implement docs/design/task-ids.md 5.1 and 5.2. Add `key` to ProjectCreate (optional), Project response, schema (fresh DB column; ALTER + unique index for old DBs). derive_key goes in board/projects/keys.py. Backfill NULL keys at startup in create_app from MAO_PROJECT_KEYS (new env in config.py) or derive_key. Task IDs do not change in this step.
- constraints: Do not change task ID allocation. Do not add `key` to ProjectPatch. Backfill must not bump project version. Existing project fields and error codes stay as they are.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. New tests cover: format/length/lowercase input, reserved TK, PROJECT_KEY_EXISTS, PATCH with key -> 422, every derive example in 5.1, backfill of an old DB without the column (with and without MAO_PROJECT_KEYS), invalid env -> startup error. README documents `key` and MAO_PROJECT_KEYS.

### Step 2: New project tasks get `<KEY>-<n>` IDs from a per-project counter; unscoped tasks keep TK-<num>
- depends: 1
- files: board/tasks/ids.py, board/tasks/service.py, board/core/fields.py, tests/tasks/test_task_ids.py, tests/projects/test_projects.py, README.md
- context: Implement docs/design/task-ids.md 5.3 and 5.4. Create board/tasks/ids.py with allocate(conn, project_id); create_task (board/tasks/service.py:43-44) uses it. Widen TaskId in board/core/fields.py:92 to the 5.3 pattern. `num` keeps global order. tests/projects/test_projects.py uses TK-000x for project tasks: switch them to the new IDs.
- constraints: Do not rename or reorder by anything other than `num`. No id resolution or aliases yet (step 3). Unscoped task IDs and existing tests for them must stay unchanged.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests: first task of key MS is MS-1, projects count independently, unscoped stays TK-000n, deleted numbers are not reused (also after project delete + re-create with same key), escalation task gets the project key, concurrent creates via `server_url` yield distinct gapless numbers.

### Step 3: Task IDs resolve case-insensitively and through `task_aliases`; tasks expose `former_ids`
- depends: 2
- files: board/core/db.py, board/tasks/ids.py, board/tasks/api.py, board/workflow/api.py, board/tasks/service.py, board/tasks/queries.py, board/tasks/models.py, tests/tasks/test_task_ids.py, README.md
- context: Implement docs/design/task-ids.md 5.5. Add task_aliases table; resolve/resolve_many in board/tasks/ids.py. Apply at every point listed in 5.5 (6 path routes, /events task_id, depends/dependents bodies). hydrate fills former_ids. Tests can insert alias rows directly with sqlite3 since the migration comes in step 4.
- constraints: Services receive only canonical IDs; responses and stored rows never contain an alias or lowercase ID. No migration logic here. Existing fields and error codes unchanged.
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests: lowercase id works on every route in 5.5; an alias row makes GET/PATCH/status/heartbeat/history/events and depends work under the old id, returning the new id; old+new of one task in depends -> 422 INVALID_DEPENDS; former_ids is [] for normal tasks.

### Step 4: Startup migration renames existing project tasks to `<KEY>-<n>` with an `id_changed` history entry
- depends: 3
- files: board/core/migrations.py, board/main.py, board/tasks/models.py, tests/core/test_migration.py, README.md
- context: Implement docs/design/task-ids.md 5.6 (PRAGMA user_version 0 -> 1). Call migrate after the key backfill and before reconcile in create_app (board/main.py:52-55). Tests build an old DB file with sqlite3 using a legacy DDL copy inside the test (old projects without key, TK- ids, depends, events, a deleted task) and then open it with create_app.
- constraints: One transaction; any failure leaves the DB untouched. Do not touch unscoped tasks, free text, artifacts, or old events' changes/meta. Do not touch statuses (TK-0004 overlap, 5.9).
- acceptance_criteria: `.venv\Scripts\python -m pytest` passes. Tests check the 5.6 example table: new ids in num order, depends rewritten, old events under new id, one id_changed event (changes {"id": [old,new]}, actor system), version+1, aliases work, next id continues, second startup is a no-op, deleted task history via old id. README: migration replaces "no migration".

### Step 5: MCP passes project `key` and reuses a migrated task's legacy `mao/tk-*` branch (Multi-Agent-Orchestration repo)
- depends: 3
- files: mao_mcp/server.py, mao_mcp/orchestrator.py, mao_mcp/fmt.py, mao_mcp/work.py, docs/mcp.md, .claude/agents/orchestrator.md, tests/integration/test_mcp_projects.py, tests/integration/test_mcp_work.py
- context: Work in the Multi-Agent-Orchestration repo. Implement docs/design/task-ids.md (MAO-server) 5.7 and 5.8: create_project `key` param, key in PROJECT_FIELDS, _prepare (mao_mcp/work.py:189-221) picks the first existing branch among the task id and former_ids. Integration tests run against a MAO-server checkout that includes steps 1-3.
- constraints: Do not rename, delete or move existing branches or worktrees. Keep working against a server without `former_ids`/`key` (use .get). Do not change other tool signatures.
- acceptance_criteria: `pytest` in that repo passes. Tests: create_project with and without key shows the key; start_work on a task with former_ids ["TK-0001"] and an existing branch mao/tk-0001 reuses it (worktree .mao-worktrees/tk-0001); a new project task gets mao/<key>-<n> lowercase.

## 7. 열린 질문

1. **`key`를 필수로 할까?** (a) 선택 입력, 생략하면 `id`에서 유도 (권장: 기존 클라이언트의 `POST /projects`가 깨지지 않는다. MCP는 키를 넘길 수 있다). (b) 필수: 사용자 결정 문구에 가장 가깝지만 `key` 없이 보내는 팀은 422가 된다. Step 1이 이 답을 따른다.
2. **기존 프로젝트의 키**: 유도하면 `mao-server` -> `MS`, `multi-agent-orchestration` -> `MAO`다. 다른 키를 원하면 업그레이드 전에 `MAO_PROJECT_KEYS`를 정해야 한다 (한 번 채우면 못 바꾼다). 실제 보드에 있는 프로젝트 목록과 원하는 키를 알려 달라. 권장: 유도 값 확인 후 그대로.
3. **프로젝트 없는 태스크**: (a) 지금처럼 `TK-0001` 유지 (권장: 마이그레이션·테스트 변경이 없고 `TK`를 예약해 옛 ID와 겹치지 않는다). (b) 예약 키(예: `X-1`)로 따로 센다: 이들도 옮겨야 하고 별칭이 늘어난다.
4. **키 최소 길이**: 2자(권장, `M-3`처럼 읽기 어려운 ID를 막는다) 또는 1자.
5. **옛 브랜치**: (a) 이름 그대로 두고 MCP가 찾아 쓴다 (권장: artifacts URI가 계속 맞고 git을 건드리지 않는다). (b) `git branch -m`으로 `mao/ms-8`로 바꾼다: 이름이 통일되지만 기록된 URI가 깨지고 열린 worktree를 옮겨야 한다.
6. **업그레이드 시점**: 진행 중(IN_PROGRESS·리뷰 중) 작업이 없을 때 서버를 바꾸기를 권한다. 별칭 덕분에 필수는 아니지만, 업그레이드를 걸친 MCP 세션은 그 작업을 옛 ID로만 다룰 수 있다 (5.8).
7. **옛 이벤트 안의 ID**: `changes`·`meta`에 남은 `TK-xxxx`를 (a) 그대로 둔다 (권장: 이력은 기록이고 resolve로 찾을 수 있다) 또는 (b) 마이그레이션 때 새 ID로 다시 쓴다.
