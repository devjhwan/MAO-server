# Task ID (`<KEY>-<n>`)

현재 규칙. 코드: `board/tasks/ids.py`, `board/core/fields.py` `ProjectKey`, `board/projects/`. Workflow ID는 `docs/design/workflow-model.md` 2.

## 1. 프로젝트 `key`

- `POST /projects`에서 필수. 영문 대문자로 시작하는 2-6자 영숫자(`^[A-Z][A-Z0-9]{1,5}$`). 입력은 대문자로 바꾼 뒤 검증한다.
- 보드 안에서 유일(`409 PROJECT_KEY_EXISTS`)하고 바꿀 수 없다.
- `TK`는 예약어다(`422`). 옛 ID `TK-0001`과 새 ID가 겹치지 않게 한다.
- 예약 프로젝트 `inbox`(키 `INBOX`)는 어느 프로젝트에도 안 맞는 일을 위한 것이다. 시작할 때 만들고 수정·삭제할 수 없다(`409 PROJECT_RESERVED`). 저장소가 없으며 쓰지 않기를 권한다.

## 2. 번호

- Task ID는 `<KEY>-<n>`. `n`은 키마다 1부터, 0 채움 없음(`MS-1`, `MAO-103`).
- 카운터는 `counters('key:<KEY>')`. 프로젝트를 지워도 남으므로 번호는 재사용하지 않고, 같은 키로 다시 만든 프로젝트는 이어서 센다.
- 발급은 쓰기 트랜잭션 안에서 해서 직렬화되고, 실패한 요청은 카운터도 되돌아간다.
- `tasks.num`은 보드 전체의 생성 순서다. 정렬에는 ID 문자열이 아니라 `position`, `num`을 쓴다.

## 3. ID 해석

- `/tasks/{id}`로 시작하는 경로, Task의 `after`, `GET /events?task_id=`는 대소문자를 무시하고, `task_aliases`의 옛 ID(`TK-0001`)도 새 ID로 바꿔 받는다.
- 응답과 저장에는 정식 ID만 쓴다. Task 응답의 `former_ids`에 옛 ID가 나온다.
