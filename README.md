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
| 클라우드 Claude | 구현, 정리, CI 실패 수정. 다른 세션이 깨뜨려 보기 |
| 사람 | 요청, `main` 병합 |

## 작업의 흐름

| 상태 | 뜻 | 다음으로 넘어가는 조건 |
|---|---|---|
| `queued` | 대기 | 같은 프로젝트에 진행 중인 작업이 없고 선행 작업이 `staging`에 있음 |
| `running` | 클라우드 세션이 작업 중 | `staging`으로 가는 PR이 열림 |
| `checking` | PR 검사 중 | 필수 검사와 깨뜨려 보기를 통과하면 서버가 병합 |
| `staged` | `staging`에 있음 | 서버가 연 `main` PR을 사람이 병합 |
| `released` | `main`에 있음 | 끝 |
| `failed` / `cancelled` | 실패 / 취소 | `retry` |

### 깨뜨려 보기

검사가 통과하면 **구현하지 않은 다른 세션**이 결과를 공격합니다. 작은 수정(`light`)은 건너뜁니다.

- 문제를 찾으면 **실패하는 테스트**를 같은 브랜치에 올립니다. 구현한 세션이 코드를 고쳐 통과해야 병합됩니다.
- 찾지 못하면 시도한 내용을 남기고, 공격한 커밋 그대로일 때만 병합됩니다.
- 공격 테스트를 고치거나 지웠거나, 판정이 오지 않으면 서버가 결정하지 않고 사람에게 남깁니다.

지키는 것:

- **검사한 커밋만 병합합니다.** 검사 뒤 새 커밋이 올라오면 GitHub이 병합을 거부합니다.
- **`.github/`을 바꾼 PR은 자동으로 병합하지 않습니다.** 검사 자체를 약하게 만들 수 있기 때문입니다.
- **같은 작업을 두 번 시작하지 않습니다.** 시작 요청의 응답을 잃어버려도 다시 보내지 않습니다.
- **GitHub의 상태가 기준입니다.** webhook은 확인을 앞당길 뿐이라 빠지거나 중복돼도 괜찮습니다.

### 수정 요청

`staging`에 있는 결과가 의도와 다르면 새 작업을 처음부터 쓰지 않고 수정을 요청합니다(`request_revision`,
`POST /jobs/{id}/revise`). 바꿀 점과 바뀐 뒤의 완료 조건만 주면, 서버가 원래 요청, 완료 조건, PR 내용을 붙여 새 작업으로
등록합니다. 새 작업은 원래 작업에 연결되어(`revises`, `revised_by`) "다시 시킨 횟수"로 셀 수 있습니다.

## 준비

1. **GitHub 계정:** 저장소 주인 계정을 claude.ai에 연결합니다. 클라우드 세션은 이 계정으로 push하고 PR을 엽니다.
2. **보호 규칙:** `main`과 `staging`은 PR과 검사 통과가 필수이고 예외가 없어야 합니다. 승인 필수는 걸지 않습니다.
   MAO가 저장소 주인 계정으로 PR을 열기 때문에, 자기 PR을 승인할 수 없습니다.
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
| `MAO_GITHUB_TOKEN` | **Claude 전용 계정**의 GitHub 토큰(classic). 공개 저장소는 `public_repo`, 비공개는 `repo` |
| `MAO_ROUTINE_TOKEN` | 모든 프로젝트가 함께 쓰는 루틴의 토큰. 루틴이 따로 있는 프로젝트는 `MAO_ROUTINE_TOKEN_<프로젝트>` (예: `MAO_ROUTINE_TOKEN_MAO_LAB`) |
| `MAO_GITHUB_WEBHOOK_SECRET` | webhook 비밀값. 없으면 webhook을 끄고 주기적으로만 확인 |
| `MAO_POLL_SECONDS` | 확인 주기(기본 120초) |
| `MAO_JOB_TIMEOUT_HOURS` | 작업 제한 시간(기본 6시간) |
| `MAO_BREAK_TIMEOUT_HOURS` | 깨뜨려 보기 제한 시간(기본 1시간) |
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

저장소 주인이 GitHub 화면에서 직접 만듭니다. MAO도 저장소 주인 계정으로 GitHub에 접근합니다. `MAO_GITHUB_TOKEN`은 그 계정의
fine-grained 토큰으로 만들고, Contents·Pull requests 쓰기만 주고 Administration 권한은 주지 않습니다. 그래야 저장된 토큰으로
`main` 보호를 풀 수 없습니다.

1. 공개 저장소를 만들고 첫 커밋에 `.github/CODEOWNERS`(`* @계정`)와 검사 `test`가 있는 workflow를 넣습니다.
2. `staging` 브랜치를 만들고 `main`, `staging`에 규칙을 겁니다: PR 필수, 검사 `test`, 삭제 금지, 강제 push 금지.
   MAO가 저장소 주인 계정으로 PR을 열기 때문에 승인 필수는 걸지 않습니다. GitHub에서는 자기 PR을 승인할 수 없습니다.
3. Settings → General에서 Automatically delete head branches를 켭니다.
4. webhook을 `https://<서버>/webhooks/github`, `application/json`, 비밀값 `MAO_GITHUB_WEBHOOK_SECRET`로 겁니다.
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
| `board/jobs`, `board/projects` | 작업, 프로젝트 |
| `board/measures` | 측정 기록과 결과표 |
| `board/mcp.py` | 일반 Claude가 쓰는 도구 |
| `board/auth`, `board/core` | 토큰, DB, 설정, 기록 |
