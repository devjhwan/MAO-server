# MAO-server

개발 작업을 클라우드의 Claude에게 맡기고, 검사를 통과한 결과만 `staging`에 올리는 서버입니다.
`main`에 내보낼지는 사람이 결정합니다.

```
사용자 ↔ 일반 Claude ──(MCP)──▶ MAO-server ──(루틴 API)──▶ 클라우드 Claude
                                   ▲  │                        │
                          webhook  │  └─ 검사 통과 시 병합       │ PR
                                   └────────── GitHub ◀────────┘
```

| 역할 | 하는 일 |
|---|---|
| MAO-server | 작업 순서와 진행 상황 기억, 다음 단계 시작, 기록 |
| GitHub | 코드 보관, Actions 검사, `main` 보호 |
| 클라우드 Claude | 구현, 단위 테스트, 정리, CI 실패 수정. 다른 세션이 QA |
| 사람 | 요청, `main` 병합 |

## 작업의 흐름

| 상태 | 뜻 | 다음으로 넘어가는 조건 |
|---|---|---|
| `queued` | 대기 | 같은 프로젝트에 진행 중인 작업이 없고 선행 작업이 `staging`에 있음 |
| `running` | 클라우드 세션이 작업 중 | `staging`으로 가는 PR이 열림 |
| `checking` | PR 검사 중 | 필수 검사와 QA 세션을 통과하면 서버가 병합 |
| `staged` | `staging`에 있음 | 서버가 연 `main` PR을 사람이 병합 |
| `released` | `main`에 있음 | 끝 |
| `failed` / `cancelled` | 실패 / 취소 | `retry` |

### QA 세션

구현 세션은 자기가 바꾸거나 더한 함수와 모듈의 단위 테스트만 씁니다. 검사가 통과하면 **구현하지 않은 다른 세션**이
QA를 합니다. 전체 테스트를 먼저 돌리고, 요청과 완료 조건, 기존 기능이 깨지지 않았는지(회귀), 다른 기능과 함께
동작하는지(통합), 보안(잘못된 입력, 권한, 데이터 노출)을 확인합니다. 작은 수정(`light`)은 건너뜁니다.

- 문제를 찾으면 **실패하는 테스트**를 같은 브랜치에 올립니다. 구현한 세션이 코드를 고쳐 통과해야 병합됩니다.
- 찾지 못하면 확인한 회귀·통합·보안 테스트 중 기존 테스트와 겹치지 않는 것을 **새 파일만 더하는 커밋 하나**로 올리고
  그 커밋을 판정에 적습니다. 그 커밋이 확인한 커밋 바로 위에서 새 파일만 더했고, PR이 아직 그 커밋이며, 필수 검사를 통과해야 병합됩니다.
- 더할 테스트가 없으면 아무것도 올리지 않고 확인한 커밋을 판정에 적습니다. 그 커밋 그대로일 때만 병합됩니다.
- 판정 뒤 PR에 새 커밋이 오면 QA 세션을 다시 시작합니다(QA 세션은 모두 3번까지).
- QA 테스트를 고치거나 지웠거나, 기존 파일을 바꿨거나, 판정이 오지 않으면 서버가 결정하지 않고 사람에게 남깁니다.

지키는 것:

- **검사한 커밋만 병합합니다.** 검사 뒤 새 커밋이 올라오면 GitHub이 병합을 거부합니다.
- **`.github/`을 바꾼 PR은 자동으로 병합하지 않습니다.** 검사 자체를 약하게 만들 수 있기 때문입니다.
- **같은 작업을 두 번 시작하지 않습니다.** 시작 요청의 응답을 잃어버려도 다시 보내지 않습니다.
- **GitHub의 상태가 기준입니다.** webhook은 확인을 앞당길 뿐이라 빠지거나 중복돼도 괜찮습니다.

### 수정 요청

`staging`에 있는 결과가 의도와 다르면 새 작업을 처음부터 쓰지 않고 수정을 요청합니다(`request_revision`,
`POST /jobs/{id}/revise`). 바꿀 점과 바뀐 뒤의 완료 조건만 주면, 서버가 원래 요청, 완료 조건, PR 내용을 붙여 새 작업으로
등록합니다. 새 작업은 원래 작업에 연결되어(`revises`, `revised_by`) "다시 시킨 횟수"로 셀 수 있습니다.

### 요청 고치기

아직 `staging`에 가지 않은 작업(`queued`, `running`, `checking`, `failed`)은 요청과 완료 조건을 고칠 수 있습니다(`amend_job`,
`PATCH /jobs/{id}`). `request`, `criteria` 중 보낸 것만 바뀌고 상태는 그대로입니다. 고친 뒤 시작하는 세션(QA, 재시도)은 새
내용을 받지만, 이미 일하는 세션은 예전 내용 그대로이므로 `send_message`로 직접 알려야 합니다. 고칠 때마다 `amended` 기록에 바뀐
항목의 이전 값이 남습니다.

### 이슈

이슈는 해야 할 일 하나(문제, 개선, 아이디어)를 MAO의 DB에 남긴 것입니다. 새 세션은 MAO만 보고 무엇이 남았는지 알 수
있습니다. 작업은 이슈를 세션에 넘기는 단위입니다. 이슈 하나에 작업이 여럿 이어질 수 있고, 작업 없이 닫을 수도 있습니다.

| 도구 | REST | 하는 일 |
|---|---|---|
| `create_issue` | `POST /issues` | `project_ids`, `title`, `body`로 만들기 |
| `list_issues` | `GET /issues` | 최신순. `project_id`, `state`, `q`로 거르고 `page`, `size`로 나눔 |
| `get_issue` | `GET /issues/{id}` | 이슈와 이어진 작업(`id`, `title`, `state`) |
| `update_issue` | `PATCH /issues/{id}` | `title`, `body`, `project_ids` 바꾸기 |
| `close_issue` | `POST /issues/{id}/close` | `{"reason": "done" \| "dropped"}`. 이어진 작업이 대기·진행 중이면 409 |
| `reopen_issue` | `POST /issues/{id}/reopen` | 다시 열기 |
| `set_job_issue` | `PUT /jobs/{id}/issue` | `{"issue_id": 3}`로 잇고 `null`로 끊기 |

작업은 등록할 때 `issue_id`를 줄 수 있고, 수정 작업은 원래 작업의 이슈를 물려받습니다. 작업의 프로젝트가 이슈의
`project_ids`에 있어야 이을 수 있습니다. 모든 경로는 입력이 잘못된 요청에 400, 대상이 없으면 404, 상태가 허락하지 않으면 409로 답합니다.

## 준비

1. **GitHub 계정:** 저장소 주인 계정을 claude.ai에 연결합니다. 클라우드 세션은 이 계정으로 push하고 PR을 엽니다.
2. **보호 규칙:** 프로젝트 저장소의 `main`과 `staging`에 PR 필수, 검사(`test`) 통과 필수, 삭제 금지, 강제 push 금지를
   예외 없이 겁니다. 승인 필수는 걸지 않습니다. MAO가 저장소 주인 계정으로 PR을 열기 때문에, 자기 PR을 승인할 수 없습니다.
3. **루틴:** claude.ai/code/routines에서 만들고 API 트리거를 추가합니다. 저장소는 하나 이상 넣어야 합니다.
   저장소가 없으면 세션에 `add_repo` 도구가 생기지 않아 프로젝트 저장소를 붙일 수 없습니다. 세션은 지시문을 받고
   프로젝트 저장소를 스스로 붙이므로, 프로젝트마다 루틴에 저장소를 넣을 필요는 없습니다. 프롬프트:

   ```
   함께 전달된 텍스트는 저장소 주인이 MAO-server에 등록한 작업이다. 그 지시대로 수행해라.
   전달된 작업이 없으면 아무것도 하지 마라.
   ```

## 설정

| 환경 변수 | 내용 |
|---|---|
| `MAO_ADMIN_TOKEN` | 관리자 토큰. 32자 이상 |
| `MAO_GITHUB_TOKEN` | 저장소 주인 계정의 fine-grained 토큰. Contents·Pull requests 쓰기만 주고 Administration은 주지 않습니다. 그래야 이 토큰으로 `main` 보호를 풀 수 없습니다 |
| `MAO_ROUTINE_TOKEN` | 모든 프로젝트가 함께 쓰는 루틴의 토큰. 루틴이 따로 있는 프로젝트는 `MAO_ROUTINE_TOKEN_<프로젝트>` (예: `MAO_ROUTINE_TOKEN_MAO_LAB`) |
| `MAO_GITHUB_WEBHOOK_SECRET` | webhook 비밀값. 없으면 webhook을 끄고 주기적으로만 확인 |
| `MAO_POLL_SECONDS` | 확인 주기(기본 120초) |
| `MAO_JOB_TIMEOUT_HOURS` | 작업 제한 시간(기본 6시간) |
| `MAO_QA_TIMEOUT_HOURS` | QA 세션 제한 시간(기본 1시간) |
| `MAO_JOBS_DB_PATH`, `MAO_HOST`, `MAO_PORT` | 기본 `data/jobs.db`, `127.0.0.1`, `8000` |

## 실행

`.env.example`을 `.env`로 복사해 채운 뒤:

```
docker compose up -d --build
```

프로젝트를 등록합니다(관리자 토큰).

```
POST /projects
{"id": "mao-lab", "name": "MAO lab", "repo": "devjhwan/mao-lab", "routine_id": "trig_...", "checks": ["test"]}
```

일반 Claude에 줄 토큰을 만들고(`POST /auth/tokens`, `{"name": "claude", "scope": "write"}`) 연결합니다.

```
claude mcp add --transport http mao http://127.0.0.1:8000/mcp --header "Authorization: Bearer <토큰>"
```

`write` 토큰으로는 작업을 등록·조회·취소·재시도할 수 있고, 프로젝트와 토큰은 바꿀 수 없습니다.

## Render 배포

`render.yaml`이 서비스와 디스크를 만듭니다. 대시보드에서 `MAO_ADMIN_TOKEN`, `MAO_GITHUB_TOKEN`,
`MAO_GITHUB_WEBHOOK_SECRET`, `MAO_ROUTINE_TOKEN`을 넣습니다.

DB를 Cloudflare R2에 백업하려면 `LITESTREAM_REPLICA_URL`, `LITESTREAM_ENDPOINT`,
`LITESTREAM_ACCESS_KEY_ID`, `LITESTREAM_SECRET_ACCESS_KEY`도 넣습니다.

## 새 프로젝트

저장소 주인이 GitHub 화면에서 직접 만듭니다. 새 저장소를 `MAO_GITHUB_TOKEN`의 저장소 목록에 넣습니다.

1. 공개 저장소를 만들고 첫 커밋에 검사 `test`가 있는 workflow를 넣습니다.
2. `staging` 브랜치를 만들고 `main`, `staging`에 [준비](#준비) 2의 보호 규칙을 겁니다.
3. Settings → General에서 Automatically delete head branches를 켭니다.
4. webhook을 `https://<서버>/webhooks/github`, `application/json`, 비밀값 `MAO_GITHUB_WEBHOOK_SECRET`로 겁니다.
   이벤트는 Pull requests, Check runs, Issue comments를 고릅니다.
5. `POST /projects`(관리자 토큰)로 MAO에 등록합니다. 루틴은 그대로 둡니다. 루틴에는 저장소가 하나 이상 있어야 하지만,
   프로젝트 저장소일 필요는 없습니다.

## 개발

```
pip install -e .[dev]
pytest -q
```

| 위치 | 내용 |
|---|---|
| `board/flow` | 작업을 다음 단계로 넘기는 엔진, GitHub·루틴 호출, webhook |
| `board/jobs`, `board/issues`, `board/projects` | 작업, 이슈, 프로젝트 |
| `board/measures` | 측정 기록과 결과표 |
| `board/mcp.py` | 일반 Claude가 쓰는 도구 |
| `board/auth`, `board/core` | 토큰, DB, 설정, 기록 |
