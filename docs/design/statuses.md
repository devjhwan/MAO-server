# 사용자 정의 태스크 상태와 전이

상태: **폐기됨**. 스키마 v2(`docs/design/workflow-model.md`)에서 Task·Workflow 상태를 고정하면서 이 기능(`/statuses`, `/transitions`)은 제거되었다. 기록으로만 남긴다. (원래: 설계안 TK-0004)

## 1. 문제

태스크 상태 6개(`WAITING`, `TODO`, `IN_PROGRESS`, `REVIEW`, `PAUSED`, `DONE`)와 수동 전이 9개가 코드에 고정되어 있다.

- 상태는 `Status` enum이다 (`board/tasks/models.py:15-21`). API 모델(`Task.status`, `StatusChange.to`, `GET /tasks?status=`)이 이 enum으로 검증하므로 다른 이름은 422가 된다.
- 수동 전이는 `ALLOWED_TRANSITIONS` 집합이다 (`board/workflow/service.py:29-39`). 전이마다 붙는 동작(반려 시 `review_notes` 필수, 재제출 검사, 리뷰 게이트)은 `(src, dst)` 쌍을 직접 비교하는 코드다 (`board/workflow/service.py:51-104`).
- 보드 응답은 6개 컬럼이 박힌 모델이다 (`board/tasks/models.py:111-117`).

그래서 팀이 `TESTING`(두 번째 진행 단계)나 `BACKLOG`(두 번째 대기열) 같은 상태를 쓰려면 서버 코드를 고쳐야 한다. 상태 의미(어떤 상태가 의존성을 만족시키나, 어디서 lease가 생기나)가 상태 이름 비교로 흩어져 있어 이름을 추가하는 것만으로는 동작하지 않는다.

## 2. 현재 동작

`board/`에서 `Status|WAITING|PAUSED|REVIEW|IN_PROGRESS|DONE|TODO|status`를 grep한 결과 전부. "kind"는 5.1의 종류(같은 의미를 갖는 상태 묶음)이며 새 설계에서 그 줄이 무엇으로 바뀌는지 적었다.

| 위치 | 하는 일 | 새 설계 (kind 기준) |
|---|---|---|
| `board/tasks/models.py:15-21` | `Status` enum, 6개 이름 | DB 테이블 `statuses` (5.2) |
| `board/tasks/models.py:31-35` | 상수 `WAITING..DONE`, `AUTOMATIC=(WAITING,PAUSED)`, `STARTED=(IN_PROGRESS,PAUSED)` | `StatusSet` 헬퍼의 kind 질의 (5.5) |
| `board/tasks/models.py:85` | `Task.status: Status` | `str` + 새 필드 `status_kind` (5.8) |
| `board/tasks/models.py:111-117` | `Board` 모델: 6개 고정 컬럼 | 상태마다 컬럼 하나 (5.9) |
| `board/tasks/models.py:123` | 이벤트 type 목록 (`waiting`, `paused`, `ready` ...) | 그대로 (`waiting`/`paused`는 kind 이름) |
| `board/tasks/api.py:20,24` | `GET /tasks?status=`를 `Status`로 검증 | DB 기준 검증 + `kind=` 필터 (5.9) |
| `board/tasks/queries.py:19-41` | 실효 priority: `DONE`이 아닌 태스크만 상속 | kind `done` 아님 |
| `board/tasks/queries.py:98-112` | `list_tasks`의 `status` 필터 (`status.value`) | 5.9 |
| `board/tasks/queries.py:115-120` | 보드: `{s.value: [] for s in Status}` | `statuses` 순서대로 (5.9) |
| `board/tasks/graph.py:3-7` | 대기 불변식 설명 | kind로 다시 서술 |
| `board/tasks/graph.py:39-40` | `IN_PROGRESS`가 아닌 status 쓰기는 lease를 지움 | kind `active`가 아닌 상태 (K5) |
| `board/tasks/graph.py:60-66` | `pending_deps`: `status != DONE` | kind `done`이 아닌 상태 (K8) |
| `board/tasks/graph.py:69-75` | `_statuses`: id -> status 조회 | 그대로 (kind는 호출자가 판단) |
| `board/tasks/graph.py:115-124` | dependents가 `DONE`이면 `DEPENDENT_DONE`, `REVIEW`면 `DEPENDENT_IN_REVIEW` | kind `done` / `review` (K9) |
| `board/tasks/graph.py:145-157` | `sync_waiting`: DONE·REVIEW는 그대로, 미완료 의존성이면 STARTED → PAUSED, 그 외 → WAITING, 해소되면 AUTOMATIC → TODO | kind 기준, 목표는 kind의 기본 상태 (K7) |
| `board/tasks/graph.py:165-168` | `reconcile`: DONE이 아닌 태스크 전부 | kind `done` 아님 (K8) |
| `board/tasks/service.py:47` | 생성 시 `WAITING if pending else TODO` | `waiting` 상태 / `ready` 기본 상태 (K1) |
| `board/tasks/service.py:59-60` | dependents는 WAITING/PAUSED가 됨 (주석) | 그대로 (K7을 거침) |
| `board/workflow/models.py:11` | `StatusChange.to: Status` | `str`, DB 기준 검증 (5.6) |
| `board/workflow/service.py:24` | `LEASED = (IN_PROGRESS, REVIEW)` | kind `active`, `review` (K11, K12) |
| `board/workflow/service.py:29-39` | `ALLOWED_TRANSITIONS` 9개 | DB 테이블 `transitions` (5.3) |
| `board/workflow/service.py:51-67` | `_check_transition`: AUTOMATIC으로 가기 금지, WAITING/PAUSED에서 나가기 금지, 표 조회, 재제출 검사(`NO_REVIEWER`, `NOTHING_TO_REVIEW`), `review_notes` 필수/금지 | K2, K3, K13 + 규칙 `resubmit`, `reject` (5.4, 5.6) |
| `board/workflow/service.py:79-83` | `IN_PROGRESS→DONE`이고 reviewer가 있으면 REVIEW로, `to: TODO`에 미완료 의존성이면 WAITING으로 | 규칙 `review_gate`, K4 |
| `board/workflow/service.py:86-88` | IN_PROGRESS로 들어가면 새 lease | K5 |
| `board/workflow/service.py:90-101` | 반려: notes·횟수·차단기 / 승인·재제출: notes 비움, 재제출 meta | 규칙 `reject`, `approve`, `resubmit` |
| `board/workflow/service.py:104-105` | DONE 경계를 넘으면 `sync_dependents` | kind `done` 경계 (K6) |
| `board/workflow/service.py:141-155` | claim-next: `TODO`+assignee → `IN_PROGRESS`, 잡히지 않은 `REVIEW`+reviewer → lease만 | kind `ready` → `active` 기본 상태, kind `review` (K10) |
| `board/workflow/service.py:159-174` | lease 만료: `IN_PROGRESS` → `TODO`, `REVIEW`는 lease만 지움 | kind `active` → `ready` 기본 상태 (K11) |
| `board/workflow/service.py:180` | heartbeat는 LEASED 상태에서만 | K12 |
| `board/core/db.py:10,38-39` | `tasks.status TEXT`, status 인덱스 | 그대로, 새 테이블 2개 추가 (5.2, 5.3) |
| `board/main.py:54-55` | 시작 시 `reconcile` | 그 전에 시드·검사 (5.7) |
| `board/core/config.py:34` | lease 주석 (IN_PROGRESS → TODO) | 주석만, 새 설정값 추가 (5.1) |
| `README.md` "Task"·"상태 전이"·"claim-next"·"lease"·"리뷰 단계" | 6개 상태와 9개 전이를 문서화 | 기본값 설명 + 새 API (각 단계) |
| `tests/scripts/test_test_changed.py:21-27` | 도메인 import 그래프를 고정값으로 검사 | `statuses` 도메인 추가 (단계 1, 3, 4) |

## 3. 선택지

입력으로 정해진 것: 상태·전이는 API로 추가·수정·삭제, DB에 저장, 비어 있으면 JSON 기본값 파일로 시드. 상태마다 고정 kind(`waiting`, `ready`, `active`, `review`, `paused`, `done`), 전이는 코드에 있는 규칙 이름을 붙인다. 사용 중인 상태 삭제는 409. 남은 설계 문제는 **한 kind에 상태가 여럿일 때 서버가 자동으로 옮길 목표를 어떻게 정하느냐**다 (생성, claim, lease 만료, 의존성 해소, 리뷰 게이트).

### A. kind마다 상태 하나

상태는 kind당 정확히 하나. API로 바꿀 수 있는 것은 이름(`label`), 설명, 순서뿐.

- 장점: 자동 목표가 자명하다. 검증이 거의 없다.
- 단점: "추가"가 사실상 불가능하다 (6개 고정). 정해진 요구(추가·삭제)를 만족하지 못한다.

### B. kind마다 여러 상태, kind별 기본 상태 하나 (`default`)

`ready`, `active`, `review`, `done`은 여러 개 가능하고 각 kind에 `default: true`가 정확히 하나. 서버의 자동 이동은 항상 목표 kind의 기본 상태로 간다. `waiting`, `paused`는 자동 전용이므로 정확히 하나씩.

- 장점: 수동 전이로 원하는 상태를 고르고(예: `IN_PROGRESS → TESTING`), 자동 동작은 지금과 같다. 검증 규칙이 작다 (kind별 개수, 기본 하나).
- 단점: 자동 이동 목표를 상태별로 다르게 할 수 없다 (예: `TESTING`이 lease 만료되면 `TODO`가 아니라 `TESTING_QUEUE`로). kind `ready`는 모두 claim 대상이다.
- 호환: 기본값 6개는 kind당 하나씩이라 현재 동작과 같다.

### C. 자동 이동도 전이 표에 저장

전이 행에 `trigger`(`manual`, `claim`, `lease_expired`, `deps_pending`, `deps_done`, `review_gate`)를 두고 자동 이동도 표에서 찾는다.

- 장점: 가장 유연하다 (상태별 만료 목표, claim 대상 선택).
- 단점: 모든 자동 경로에 "표에 행이 없으면?"이라는 실패 모드가 생긴다 (lease 만료가 갈 곳이 없으면 태스크가 영원히 잡혀 있다). 시드·검증이 크게 늘고, 잘못된 설정이 의존성 불변식을 깰 수 있다. 위험이 크다.

## 4. 결정

**B**를 택한다. 자동 동작(의존성 대기, lease, claim)은 보드를 공유하는 모든 팀의 안전장치라 사용자가 깰 수 없어야 하고, 수동 전이만 자유로우면 요구(새 진행·대기 단계 추가)를 채운다. C의 유연성은 필요가 생기면 B 위에 "상태별 목표" 필드를 추가하는 식으로 확장할 수 있다 (API 추가만으로).

kind별 의미는 코드(K1-K13, 5.5)에 남기고, 전이별 동작은 이름 붙은 규칙 4개(5.4)로 둔다. 새 규칙은 서버 변경이다.

## 5. 명세

### 5.1 kind, 규칙 이름, 설정값

kind (고정, 코드의 `Kind` enum, `board/statuses/models.py`):

| kind | 의미 | 개수 | 기본 상태 |
|---|---|---|---|
| `waiting` | 시작 전, 의존성 대기. 자동 전용 | 정확히 1 | 그 하나 |
| `ready` | 시작 가능. assignee의 claim 대상 | 1 이상 | 정확히 1 |
| `active` | 진행 중, lease 있음 | 1 이상 | 정확히 1 |
| `review` | 리뷰 대기·리뷰 중 (reviewer의 claim 대상) | 1 이상 | 정확히 1 |
| `paused` | 시작했다가 의존성 때문에 멈춤. 자동 전용 | 정확히 1 | 그 하나 |
| `done` | 끝. 의존성을 만족시킨다 | 1 이상 | 정확히 1 |

규칙 (고정, `Rule` enum): `review_gate`, `approve`, `reject`, `resubmit` (5.4).

새 설정값 (`board/core/config.py`):

| 이름 | 값 | 설명 |
|---|---|---|
| `STATUS_DEFAULTS_PATH` | env `MAO_STATUS_DEFAULTS`, 기본 `board/statuses/defaults.json` | 시드 파일 |
| `STATUS_LABEL_MAX_BYTES` | 64 | |
| `STATUS_DESCRIPTION_MAX_BYTES` | 300 | 상태·전이 공통 |
| `STATUSES_MAX` | 32 | 상태 개수 상한 (`422 TOO_MANY_STATUSES`) |
| `TRANSITIONS_MAX` | 128 | 전이 개수 상한 (`422 TOO_MANY_TRANSITIONS`) |

### 5.2 상태 (`statuses` 테이블, `Status` 응답)

```sql
CREATE TABLE IF NOT EXISTS statuses (
    id          TEXT PRIMARY KEY,           -- tasks.status 값
    kind        TEXT NOT NULL,
    label       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    position    INTEGER NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0,  -- 0/1
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
```

| 필드 | 규칙 |
|---|---|
| `id` | `^[A-Z][A-Z0-9_]{0,31}$`. 생성 후 바꿀 수 없다 (태스크 행이 이 값을 가진다) |
| `kind` | 5.1의 6개 중 하나. 생성 후 바꿀 수 없다 (다른 kind가 필요하면 새 상태를 만들고 옮긴다) |
| `label` | 한 줄, 비지 않음, ≤64B. 생략하면 `id` |
| `description` | ≤300B, 기본 `""` |
| `position` | 정수, 보드 컬럼·목록 순서 (같으면 `id` 순). 생략하면 현재 최댓값 + 10 |
| `default` | bool. API 필드 이름은 `default`, 컬럼은 `is_default`. `waiting`/`paused`는 항상 `true` |
| `version`, `created_at`, `updated_at` | 프로젝트와 같음 |

`tasks.status`에 FK는 걸지 않는다 (마이그레이션 없음 원칙). 무결성은 서비스가 지킨다: 삭제 시 사용 검사(5.6), 시작 시 검사(5.7).

### 5.3 전이 (`transitions` 테이블, `Transition` 응답)

```sql
CREATE TABLE IF NOT EXISTS transitions (
    id          TEXT PRIMARY KEY,           -- 이름, 예: "approve"
    from_status TEXT NOT NULL REFERENCES statuses(id) ON DELETE CASCADE,
    to_status   TEXT NOT NULL REFERENCES statuses(id) ON DELETE CASCADE,
    rules       TEXT NOT NULL DEFAULT '[]',  -- JSON array of rule names
    description TEXT NOT NULL DEFAULT '',
    version     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (from_status, to_status)
);
```

| 필드 | 규칙 |
|---|---|
| `id` | `^[a-z][a-z0-9_-]{0,31}$`, 바꿀 수 없음 |
| `from_status`, `to_status` | 있는 상태 id. 바꿀 수 없음 (지우고 새로 만든다). 같은 값 허용 (예: `REVIEW → REVIEW` 반납) |
| `rules` | 5.4 규칙 이름 목록, 중복 없음. 기본 `[]` |
| `description` | ≤300B |

전이 정의 검증 (생성·수정·시드 공통):

- `to_status`의 kind가 `waiting`/`paused`이면 `422 AUTOMATIC_STATUS` (field `to_status`).
- `from_status`의 kind가 `waiting`이면 `422 AUTOMATIC_STATUS` (field `from_status`). kind `paused`에서는 kind `ready`로만 갈 수 있다 (아니면 같은 코드).
- 규칙마다 5.4의 kind 조건을 만족해야 한다. 아니면 `422 RULE_NOT_APPLICABLE` (field `rules`, `rule`에 이름).
- 같은 `(from_status, to_status)`나 같은 `id`가 있으면 `409 TRANSITION_EXISTS`.

### 5.4 규칙

| 규칙 | 허용 kind (from → to) | 검사 | 효과 |
|---|---|---|---|
| `review_gate` | `active` → `done` | 없음 | 태스크에 `reviewer`가 있으면 목표가 kind `review`의 기본 상태로 바뀐다. 이벤트 `meta = {"reviewer": ...}` |
| `approve` | `review` → `done` | 없음 | `review_notes = ""` |
| `reject` | `review` → `ready` | `review_notes` 필수 (`422 REVIEW_NOTES_REQUIRED`) | `review_notes` 저장, `review_rejected_count + 1`, 차단기 (`MAO_REVIEW_MAX_REJECTIONS`의 배수면 에스컬레이션, `meta.escalated`) |
| `resubmit` | `ready` → `review` | `artifacts` 없으면 `409 NOTHING_TO_REVIEW` | `review_notes = ""`, `meta = {"resubmitted": true, "reviewer": ...}` |

`review_notes`는 `reject` 규칙이 있는 전이에서만 보낼 수 있다. 그 밖에는 `422 REVIEW_NOTES_NOT_ALLOWED` (메시지는 `"review_notes is only for transitions with the reject rule"`).

### 5.5 kind 불변식 (코드, 설정으로 못 바꿈)

`StatusSet`(`board/statuses/service.py`)은 한 트랜잭션 안에서 `statuses`를 한 번 읽은 값이다: `kind(id)`, `default(kind)`, `ids(*kinds)`, `waiting`, `paused` (각 singleton의 id). 캐시하지 않는다 (상태 수정이 같은 DB 트랜잭션 순서로 바로 보이도록).

- **K1 생성**: 미완료 의존성이 있으면 `waiting` 상태, 없으면 `default(ready)`.
- **K2** `to`의 kind가 `waiting`/`paused`이면 `409 INVALID_TRANSITION` ("... is set automatically from dependency state").
- **K3** 현재 kind가 `waiting`이거나, `paused`인데 `to`가 kind `ready`가 아니면 `409 DEPENDENCIES_NOT_DONE` (`pending` 포함).
- **K4** 목표 kind가 `ready`이고 미완료 의존성이 있으면 `waiting` 상태에 내린다 (`meta.pending`).
- **K5 lease**: kind `active`가 아닌 상태에서 `active` 상태로 들어가면 새 lease (`lease_seconds` 적용). `active → active`(다른 active 상태 사이)는 lease를 유지하고, `lease_seconds`를 주면 만료만 heartbeat처럼 다시 잡는다. kind `active`가 아닌 상태로 status를 쓰면 lease를 지운다 (`graph.update`; `review → review` 반납 포함).
- **K6** kind `done` 경계를 넘으면(들어가거나 나가면) `sync_dependents`.
- **K7 대기 동기화** (`sync_waiting`): kind `done`/`review`는 건드리지 않는다. 미완료 의존성이 있으면 kind `active`/`paused`는 `paused` 상태로, 그 밖은 `waiting` 상태로 (이벤트 type은 kind 이름 `paused`/`waiting`). 없으면 kind `waiting`/`paused`는 `default(ready)`로 (이벤트 `ready`).
- **K8** 의존성은 kind `done`에서만 만족된다: `pending_deps`, 실효 priority(kind `done`은 상속하지 않고 물려주지도 않음), `reconcile`(kind `done`이 아닌 태스크 전부).
- **K9** blocker 생성의 dependents: kind `done`이면 `409 DEPENDENT_DONE`, kind `review`면 `409 DEPENDENT_IN_REVIEW`.
- **K10 claim-next**: 후보는 kind `ready` 상태(어느 것이든) + `assignee` 일치 → `default(active)`로 + lease, 그리고 kind `review` 상태 + `reviewer` 일치 + lease 없음 → 상태 유지, lease만. 프로젝트·순서 규칙은 지금과 같다.
- **K11 lease 만료**: kind `active`는 `default(ready)`로 (`lease_expired_count + 1`), kind `review`는 상태 유지·lease만 지움.
- **K12 heartbeat**: kind `active`/`review`이고 `lease_id`가 맞을 때만, 아니면 `409 LEASE_LOST`.
- **K13** kind `review`가 아닌 상태에서 kind `review` 상태로 들어가는 수동 전이(`review_gate`로 바뀐 경우는 이미 reviewer가 있음)는 태스크에 `reviewer`가 없으면 `409 NO_REVIEWER`.

### 5.6 HTTP API

새 라우터 `board/statuses/api.py`. 쓰기는 모두 `write()` 트랜잭션, `expected_version` 지원 (`409 VERSION_CONFLICT`). 상태·전이 변경은 `task_events`에 기록하지 않는다 (프로젝트와 같음). 알 수 없는 필드는 422.

| Method | Path | 본문 / 응답 |
|---|---|---|
| GET | `/statuses` | `list[Status]`, `position`, `id` 순 |
| POST | `/statuses` | `{"id", "kind", "label"?, "description"?, "position"?, "default"?}` → 201 `Status` |
| GET | `/statuses/{id}` | `Status` |
| PATCH | `/statuses/{id}` | `{"label"?, "description"?, "position"?, "default"?, "expected_version"?}` → `Status` |
| DELETE | `/statuses/{id}?expected_version=` | 204 |
| GET | `/transitions` | `list[Transition]`, `from_status`의 position, `to_status`의 position, `id` 순 |
| POST | `/transitions` | `{"id", "from_status", "to_status", "rules"?, "description"?}` → 201 `Transition` |
| GET | `/transitions/{id}` | `Transition` |
| PATCH | `/transitions/{id}` | `{"rules"?, "description"?, "expected_version"?}` → `Transition` |
| DELETE | `/transitions/{id}?expected_version=` | 204 |

`Status` 응답 예: `{"id": "TODO", "kind": "ready", "label": "TODO", "description": "...", "position": 20, "default": true, "version": 1, "created_at": "...", "updated_at": "..."}`. `Transition` 응답 예: `{"id": "approve", "from_status": "REVIEW", "to_status": "DONE", "rules": ["approve"], "description": "...", "version": 1, ...}`.

동작과 에러:

- 없는 상태·전이: `404 STATUS_NOT_FOUND` / `404 TRANSITION_NOT_FOUND`. 전이의 `from_status`/`to_status`가 없는 상태면 `422 UNKNOWN_STATUS` (field, `status`에 값).
- 같은 id로 상태 생성: `409 STATUS_EXISTS`. kind `waiting`/`paused` 상태 추가: `409 KIND_IS_SINGLETON`.
- `default: true`로 생성·수정하면 같은 kind의 이전 기본 상태는 `default: false`가 된다 (그 행도 version +1). 기본 상태에 `default: false`를 주면 `422 DEFAULT_REQUIRED` (다른 상태를 `true`로 만들어 바꾼다). 기본이 아닌 상태에 `false`는 변화 없음.
- 삭제 순서: 404 → version → 기본 상태면 `409 STATUS_IS_DEFAULT` (kind의 유일한 상태도 기본이므로 여기서 막힌다) → 그 상태의 태스크가 있으면 `409 STATUS_IN_USE` (`tasks`에 개수) → 삭제. 그 상태를 쓰는 전이는 함께 지워진다 (FK cascade).
- 상태 수정·삭제는 태스크를 옮기지 않는다. 기본 상태 변경은 이후의 자동 이동에만 영향을 준다.

태스크 쪽 API 변화:

- `POST /tasks/{id}/status`의 `to`: 문자열. 없는 상태면 지금처럼 `422 VALIDATION_ERROR` 형식 (`details: [{"field": "to", "type": "unknown_status", "message": "unknown status 'X'"}]`). 기존 클라이언트가 보던 코드를 유지하려는 것이다.
- 전이 처리 순서 (`change_status`): 버전·lease 펜싱 → `to` 검증 → K2 → K3 → `transitions`에서 `(현재, to)` 조회, 없으면 `409 INVALID_TRANSITION` → K13 → 규칙 검사(`resubmit`, `reject`/notes) → 최종 상태(`review_gate`, K4) → 값(K5, 규칙 효과, `artifacts`, `assignee`) → `update` → K6 → 차단기.

### 5.7 시드와 시작

`create_app` 순서: `Database(path)`(새 테이블 포함 스키마) → 한 쓰기 트랜잭션에서 `seed_statuses(conn)` → `check_task_statuses(conn)` → `reconcile(conn)`.

- `seed_statuses`: `statuses`가 비어 있을 때만 `STATUS_DEFAULTS_PATH`를 읽어 검증하고 넣는다 (`version 1`). `transitions`만 비어 있는 경우는 시드하지 않는다 (사용자가 다 지웠을 수 있음).
- 파일 검증 = API 검증(5.2, 5.3) + 집합 검증: kind 6개가 모두 있고, `waiting`/`paused`는 정확히 1개, 나머지 kind는 `default: true`가 정확히 1개, 개수 상한. singleton의 `default` 값은 무시하고 `true`로 넣는다. 실패하면 `RuntimeError("invalid status defaults <path>: <이유>")`로 서버가 뜨지 않는다.
- 기존 DB: 새 테이블이 비어 있으므로 기본값 6개·전이 9개가 들어가고 동작은 지금과 같다.
- `check_task_statuses`: `statuses`에 없는 `tasks.status` 값이 있으면 `RuntimeError("tasks use unknown statuses: X (n), ...; add them to the defaults file or fix the rows")`. 다른 기본값 파일로 예전 DB를 열 때 일어날 수 있다.
- 테스트가 다른 파일을 쓰려면 `config.STATUS_DEFAULTS_PATH`를 monkeypatch한다 (`create_app`이 호출 시점에 읽는다).

### 5.8 기본값 파일 (`board/statuses/defaults.json`, 전체)

현재 6개 상태·9개 전이·보드 컬럼 순서와 같다. `pyproject.toml`에 `[tool.setuptools.package-data] "board.statuses" = ["defaults.json"]`, 패키지 목록에 `board.statuses`를 추가한다 (Dockerfile은 `board/`를 통째로 복사하므로 그대로).

```json
{
  "statuses": [
    {"id": "WAITING", "kind": "waiting", "label": "WAITING", "position": 10, "default": true,
     "description": "Not started; waiting on dependencies (automatic)"},
    {"id": "TODO", "kind": "ready", "label": "TODO", "position": 20, "default": true,
     "description": "Ready to start; in the assignee's claim-next queue"},
    {"id": "IN_PROGRESS", "kind": "active", "label": "IN_PROGRESS", "position": 30, "default": true,
     "description": "Being worked on under a lease"},
    {"id": "REVIEW", "kind": "review", "label": "REVIEW", "position": 40, "default": true,
     "description": "Work finished; waiting for or under review by the reviewer"},
    {"id": "PAUSED", "kind": "paused", "label": "PAUSED", "position": 50, "default": true,
     "description": "Was started, then a dependency became unfinished (automatic)"},
    {"id": "DONE", "kind": "done", "label": "DONE", "position": 60, "default": true,
     "description": "Finished (after review, if any); satisfies dependents"}
  ],
  "transitions": [
    {"id": "start", "from_status": "TODO", "to_status": "IN_PROGRESS", "rules": [],
     "description": "Start work (takes a lease)"},
    {"id": "complete", "from_status": "IN_PROGRESS", "to_status": "DONE", "rules": ["review_gate"],
     "description": "Finish; goes to REVIEW when the task has a reviewer"},
    {"id": "release", "from_status": "IN_PROGRESS", "to_status": "TODO", "rules": [],
     "description": "Give the task back to the assignee's queue"},
    {"id": "release-paused", "from_status": "PAUSED", "to_status": "TODO", "rules": [],
     "description": "Release a paused task (lands in WAITING)"},
    {"id": "reopen", "from_status": "DONE", "to_status": "TODO", "rules": [],
     "description": "Reopen finished work"},
    {"id": "approve", "from_status": "REVIEW", "to_status": "DONE", "rules": ["approve"],
     "description": "Approve the review"},
    {"id": "reject", "from_status": "REVIEW", "to_status": "TODO", "rules": ["reject"],
     "description": "Reject with review_notes; back to the assignee"},
    {"id": "release-review", "from_status": "REVIEW", "to_status": "REVIEW", "rules": [],
     "description": "Drop a claimed review's lease; stays queued"},
    {"id": "resubmit", "from_status": "TODO", "to_status": "REVIEW", "rules": ["resubmit"],
     "description": "Send existing artifacts to review again"}
  ]
}
```

### 5.9 태스크 응답, 목록 필터, 보드

- `Task.status`: `str` (값은 그대로). 새 읽기 전용 필드 `status_kind` (예: `"ready"`). `hydrate`가 `StatusSet` 한 번으로 채운다. 이벤트의 `changes.status`도 상태 id 그대로.
- `GET /tasks?status=X`: `X`가 `statuses`에 없으면 `422 VALIDATION_ERROR` (`details[0] = {"field": "status", "type": "unknown_status", ...}`). 지금도 enum 밖 값은 같은 코드의 422다.
- `GET /tasks?kind=K` (새, 선택): `K`는 kind enum (밖이면 일반 `422 VALIDATION_ERROR`). `status IN (kind K의 상태들)`. `status`, `assignee`, `priority`, `reviewer`, `project_id`와 AND로 묶인다. 예: `?kind=ready&assignee=coder`는 그 워커의 claim 대상 전부.
- `GET /board`: 응답은 상태 id → 태스크 목록 객체. 키는 `statuses` 전부(빈 컬럼 포함), `position` 다음 `id` 순서. 컬럼 안 정렬은 지금과 같다 (실효 priority, 그다음 ID). 응답 모델은 `dict[str, list[Task]]`. 기본값에서는 키와 순서(`WAITING, TODO, IN_PROGRESS, REVIEW, PAUSED, DONE`)가 지금과 같다. 컬럼 메타데이터(label, kind)는 `GET /statuses`에서 얻는다 (보드 객체에 다른 키를 넣으면 상태 id와 부딪칠 수 있다).

### 5.10 호환성

- 기본값에서는 모든 기존 요청·응답·에러 코드가 그대로다. 추가만 있다: 필드 `status_kind`, 필터 `kind`, 엔드포인트 `/statuses`, `/transitions`, 새 에러 코드.
- OpenAPI 스키마에서 `status`/`to`가 enum에서 string이 된다. 클라이언트가 enum 목록을 하드코딩했다면 `GET /statuses`를 쓰도록 바꿔야 한다 (래퍼, 6장 끝).
- DB: `CREATE TABLE IF NOT EXISTS`만 추가하므로 기존 파일을 지울 필요가 없다.

## 6. 구현 계획

순서: `1 -> 2 -> 3 -> 4 -> 5`. 모든 단계가 README와 `tests/scripts/test_test_changed.py` 또는 `board/main.py`를 건드리므로 병렬 단계가 없다.

### Step 1: Statuses and transitions are stored in the DB and seeded from board/statuses/defaults.json at startup
- depends: none
- files: board/statuses/__init__.py, board/statuses/models.py, board/statuses/service.py, board/statuses/defaults.json, board/core/db.py, board/core/config.py, board/main.py, pyproject.toml, tests/statuses/test_seed.py, tests/scripts/test_test_changed.py, README.md
- context: Implement docs/design/statuses.md 5.1 (Kind, Rule, config), 5.2-5.3 tables and definition checks, 5.5 StatusSet (load only; no callers yet), 5.7 seed + startup check, 5.8 defaults file and package-data. Startup order in board/main.py:54. Nothing else reads the tables yet. README: new env var MAO_STATUS_DEFAULTS, statuses/ in layout.
- constraints: No HTTP routes yet. Don't touch tasks/ or workflow/. Validation code must be reusable by the API in step 2 (one function per check, ApiError codes as in 5.3/5.6).
- acceptance_criteria: Tests show: empty DB gets the 6 statuses and 9 transitions of 5.8; an existing DB is seeded once and not again; an invalid defaults file (missing kind, two defaults, bad rule kind) raises RuntimeError; a task with an unknown status fails startup. Full `.venv\Scripts\python -m pytest` passes.

### Step 2: /statuses and /transitions CRUD endpoints work as in design 5.6
- depends: 1
- files: board/statuses/api.py, board/statuses/models.py, board/statuses/service.py, board/main.py, tests/statuses/test_api.py, README.md
- context: Implement docs/design/statuses.md 5.6 (first table and its errors) using the checks from step 1. Delete-in-use counts tasks by SQL (no import of board.tasks). Default switching updates both rows. README: new API rows and a short status/transition section in Korean.
- constraints: Task endpoints stay unchanged in this step. No task_events for status edits. Follow board/projects/ for router/service/model style.
- acceptance_criteria: tests/statuses/test_api.py covers every error code in 5.6 (STATUS_NOT_FOUND, TRANSITION_NOT_FOUND, UNKNOWN_STATUS, STATUS_EXISTS, KIND_IS_SINGLETON, DEFAULT_REQUIRED, STATUS_IS_DEFAULT, STATUS_IN_USE, TRANSITION_EXISTS, AUTOMATIC_STATUS, RULE_NOT_APPLICABLE, VERSION_CONFLICT), default switch, cascade delete. Full pytest passes.

### Step 3: Task creation, dependency sync, list filters and the board use status kinds from the DB
- depends: 2
- files: board/tasks/models.py, board/tasks/api.py, board/tasks/queries.py, board/tasks/graph.py, board/tasks/service.py, tests/tasks/test_status_kinds.py, tests/scripts/test_test_changed.py, README.md
- context: Implement docs/design/statuses.md K1, K5 (graph.update lease drop), K7, K8, K9 and 5.9 (status_kind, ?status= check, ?kind=, dynamic board). Rows in section 2 for board/tasks/*. Keep the old Status constants in tasks/models.py until step 4 (workflow still imports them).
- constraints: No change in workflow/. Existing behavior tests pass unchanged (only the import-graph test may change). Unknown ?status= keeps 422 VALIDATION_ERROR.
- acceptance_criteria: New tests: after PATCH /statuses making a new ready status BACKLOG default, a new task lands in BACKLOG with status_kind=ready, appears under ?status=BACKLOG and ?kind=ready, and /board has a BACKLOG column at its position; GET /tasks?status=NOPE gives 422 VALIDATION_ERROR. Full pytest passes.

### Step 4: Status changes, claim-next, leases and review rules follow the transitions table and kinds
- depends: 3
- files: board/workflow/models.py, board/workflow/service.py, board/tasks/models.py, tests/workflow/test_custom_transitions.py, tests/scripts/test_test_changed.py, README.md
- context: Implement docs/design/statuses.md 5.4 rules, K2-K6, K10-K13 and the change_status order in 5.6. Replace ALLOWED_TRANSITIONS, LEASED and the (src, dst) comparisons (section 2, workflow rows). Then drop the Status enum and constants from tasks/models.py. README: state transitions section describes defaults + rules.
- constraints: Existing workflow tests pass unchanged (they are the default-set contract; only the import-graph test may change). Unknown `to` keeps 422 VALIDATION_ERROR. No new rule names beyond 5.4.
- acceptance_criteria: New tests: IN_PROGRESS -> TESTING (2nd active) keeps lease_id; missing transition gives INVALID_TRANSITION; claim-next picks a task in a 2nd ready status; lease expiry from TESTING returns to default ready; reject rule on a custom review->ready transition needs review_notes; a dependency in a 2nd done status counts as done. Full pytest passes.

### Step 5: POST /statuses/reset restores the defaults file when no task uses a removed status
- depends: 4
- files: board/statuses/api.py, board/statuses/service.py, tests/statuses/test_reset.py, README.md
- context: Only if open question 7.2 is answered "yes". Implement docs/design/statuses.md 7.2 (recommended form): one write transaction deletes both tables and re-runs the step 1 seed; 409 STATUS_IN_USE with `statuses` listing ids still used by tasks but missing from the file.
- constraints: Never moves or edits tasks. Same file and validation as startup seeding (5.7).
- acceptance_criteria: Tests: after adding a status and a transition, reset returns the 5.8 set; reset with a task in a custom status gives 409 STATUS_IN_USE and changes nothing. Full pytest passes.

### Multi-Agent-Orchestration 저장소 (별도 프로젝트, 상세 설계 안 함)

서버 단계 4 이후, 그 저장소의 프로젝트에 태스크로 올린다.

- W1: `mao_mcp`에서 상태 이름을 enum으로 하드코딩한 곳(도구 입력 스키마의 `to`, `status` 필터)을 문자열로 바꾸고, 설명에 `GET /statuses`를 가리킨다.
- W2: 읽기 도구 `list_statuses`, `list_transitions` 추가. 쓰기 도구(상태·전이 편집)는 오케스트레이터 전용으로 둘지 그쪽에서 정한다.
- W3: `status_kind`, `?kind=`를 쓰는 곳 갱신(예: 오케스트레이터의 보드 요약이 컬럼 이름 대신 kind로 묶기), `docs/mcp.md` 갱신, `tests/integration`을 새 서버에 대고 실행.

## 7. 열린 질문

### 7.1 상태 집합: 전역 하나 vs 프로젝트별

- 전역 (권장): 보드 하나에 집합 하나. 구현이 위 그대로이고, 프로젝트 없는 태스크·blocker·에스컬레이션(프로젝트를 물려받음)에 특별한 처리가 없다. 팀마다 다른 단계가 필요하면 상태를 추가하고 그 팀만 전이를 쓰면 된다.
- 프로젝트별: `statuses`/`transitions`에 `project_id`(null = 전역 기본) 추가, 태스크 상태 검증·보드·claim이 프로젝트 집합을 본다. 프로젝트 생성 시 복사 또는 상속 규칙, 프로젝트 없는 태스크의 집합, 교차 프로젝트 의존성 없음과의 관계를 더 설계해야 한다.
- 권장: 전역. 지금 테이블 설계는 나중에 `project_id` 컬럼을 추가하는 것을 막지 않는다. 단계 1-5는 전역을 가정한다.

### 7.2 기본값 되돌리기 API

- 예 (권장): `POST /statuses/reset` (본문 없음) → 200 `{"statuses": [...], "transitions": [...]}`. 두 테이블을 지우고 5.7 시드를 다시 실행. 파일에 없는 상태를 쓰는 태스크가 있으면 `409 STATUS_IN_USE` (`statuses`에 id 목록), 아무것도 바꾸지 않는다. 잘못 편집한 보드를 한 번에 복구하는 수단이 된다.
- 아니오: 사용자가 API로 하나씩 되돌린다. 단계 5를 만들지 않는다.
- 단계 5는 이 답에 달려 있다.

### 7.3 래퍼 저장소 작업

6장 끝 W1-W3을 Multi-Agent-Orchestration 프로젝트의 태스크로 따로 올릴지, 이 설계 승인 뒤 별도 설계 태스크로 다룰지. 권장: 서버 단계 4가 끝난 뒤 W1-W3을 그 프로젝트의 coder 태스크로 바로 올린다 (API 변화가 추가뿐이라 상세 설계가 필요 없다).
