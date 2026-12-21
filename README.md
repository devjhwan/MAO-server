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
| `checking` | PR 검사 중 | 필수 검사와 QA(`qa.yml`)를 통과하면 서버가 병합 |
| `staged` | `staging`에 있음 | 서버가 연 `main` PR을 사람이 병합 |
| `released` | `main`에 있음 | 끝 |
| `failed` / `cancelled` | 실패 / 취소 | `retry` |

`queued`, `running`, `checking`, `failed` 작업은 `cancel`로 `cancelled`가 됩니다(이유는 선택). 실패한 채 다시 시도하지 않을
작업도 취소해 정리할 수 있고, 취소한 작업은 언제든 `retry`로 다시 대기열에 넣을 수 있습니다. `staged`, `released`,
`cancelled` 작업의 취소는 409 `WRONG_STATE`로 거부됩니다. 결과표의 `interventions.cancelled`는 사람이 멈춘 작업만 세므로
`failed` 작업의 취소는 세지 않습니다(그 작업의 `failed`는 그대로 1번 셉니다).

### 단계(`stage`)

REST API와 MCP가 돌려주는 모든 작업(`GET /jobs`의 각 항목, `GET /jobs/{id}`, 등록·취소·재시도 등 작업 경로의 응답,
`get_job`, `search_jobs` 등)에는 `state`와 함께 `stage`가 있습니다. 작업이 있는 단계이고, `failed`와 `cancelled` 작업은 멈춘 단계입니다.
서버가 상태를 바꿀 때마다 스스로 정하므로 `detail`로 짐작할 필요가 없습니다.

| `stage` | 뜻 |
|---|---|
| `implement` | `queued`나 `running`: 구현 세션이 아직 서버가 검사할 PR을 내지 않음 |
| `ci` | PR의 필수 검사(`test`, `gitleaks` 등)를 기다리거나 검사가 실패함(초안 PR 포함) |
| `qa` | 필수 검사를 통과했고 QA 세션이나 QA 검사(`qa.yml`)가 진행 중이거나 실패함. 구현 세션이 실패한 QA 테스트가 틀렸다고 해서 사람에게 남긴 경우(`needs a person to merge: the implement session says a QA test is wrong`) 포함. QA가 없는 프로젝트(`qa = false`)와 `light` 작업에는 없음 |
| `merge` | 검사(와 QA)를 통과해 `staging`에 병합하는 중. GitHub가 병합을 거부했거나 사람이 병합해야 하는 경우(`detail`이 `needs a person to merge`로 시작, 위의 QA 테스트 이의는 빼고) 포함 |
| `release` | `staged`: `staging`에 있고 `main` PR을 기다림 |
| `done` | `released` |

`retry`로 다시 대기열에 든 작업과 수정 작업은 `implement`부터 시작하고, 검사 중에 새 커밋이 오면 `ci`로 돌아갑니다.
`stage`가 생기기 전에 저장된 작업은 DB를 올릴 때 이렇게 정합니다. `queued`/`running`은 `implement`, `staged`는 `release`,
`released`는 `done`입니다. `checking`, `failed`, `cancelled`는 기록(`events`)과 마지막 구현 세션(`runs`)을 봅니다. 마지막으로
시작한(`running`) 뒤 다시 대기열에 들었거나(`queued`, 예: `retry` 뒤 시작 전에 취소) 그 세션에 PR이 없으면 `implement`,
`checking`이면서 `detail`이 `needs a person to merge`로 시작하면 `merge`, 그 세션 뒤의 QA 세션이 있으면(QA를 받는 작업만)
그 PR 머리 커밋에서 통과한 `qa.yml` 검사(`qa_checks`)가 있을 때 `merge`, 없을 때 `qa`, 그 밖에는 `ci`입니다.

### 요약(`summary`)

`request`는 구현 세션이 읽는 영어 명세이고, `summary`는 `/work` 사이트 등에서 사람이 읽는 짧은 한국어 요약입니다. 작업이 무엇을
왜 바꾸는지 적습니다. 줄바꿈을 포함한 일반 텍스트로 준 그대로 저장하며 최대 1000자, 기본값은 `""`입니다.

- 등록(`register_job`, `POST /jobs`)할 때 선택으로 줍니다. `null`, 문자열이 아닌 값, 1000자를 넘는 값은 400 `INVALID_REQUEST`입니다.
- `stage`처럼 REST API와 MCP가 돌려주는 모든 작업에 있습니다.
- 구현·QA 세션에 보내는 글에는 절대 들어가지 않고, 작업의 흐름에도 영향을 주지 않습니다.
- `amend_job`(`PATCH /jobs/{id}`)으로 바꿉니다(빼면 그대로, `""`면 지움). 요약만 바꿀 때는 작업 내용이 바뀌지 않으므로
  `staged`, `released` 작업도 됩니다(`cancelled`는 409).
- 이 필드가 생기기 전에 저장된 작업은 DB를 올릴 때 `""`가 됩니다.

### 거부된 시작 다시 시도

루틴 API에 닿지 못했거나 429로 답하면 세션이 시작되지 않은 것이므로 서버가 스스로 다시 시도합니다. 그동안 작업은
`queued`이고, `detail`에 마지막 거부 이유가, `start_refused_at`에 처음 거부된 때가, `start_retry_at`에 다음 시도 때가 있습니다.

- 10분마다 다시 시도합니다. 429 응답에 `Retry-After`(초 또는 HTTP 날짜)가 있으면 그때까지 기다립니다.
- 처음 거부된 뒤 `MAO_JOB_TIMEOUT_HOURS`(기본 6시간)가 지나도 시작하지 못하면 마지막 이유로 `failed`가 됩니다.
- 다른 거부(그 밖의 3xx/4xx)는 바로 `failed`입니다. 답이 없거나 5xx, 알 수 없는 답이면 세션이 돌 수 있으므로 다시 보내지 않고 `running`으로 둡니다.
- 기다리는 동안 그 프로젝트의 다른 작업은 시작하지 않습니다. 기다리는 작업을 취소하면 시작하지 않습니다. 사람이 다시
  `retry`하면 처음부터 셉니다.
- 거부된 시도는 세션(`runs`)도 `running` 기록도 남기지 않습니다. 다시 시도할 때마다 `start_retried` 기록(이유: 직전 거부)이
  남고, 결과표에서는 사람의 개입(`interventions`)이 아니라 `automatic.start_retried`로 셉니다.

### 세션 재개 기록

사용 한도로 멈춘 구현·QA 세션에 계속하라고 알리는 별도의 Claude 예약 작업은 그 사실을 `record_resume`
(`POST /jobs/{id}/resumed`, 선택 `{"reason": "..."}`, `write` 범위)으로 남깁니다. `running`이나 `checking`인 작업만 받고,
그 밖에는 409 `WRONG_STATE`, 없는 작업은 404입니다. 상태는 바뀌지 않고 `resumed` 기록에 이유가 남으며, 결과표의
`automatic.resumed`로 셉니다. `automatic`은 `interventions`에 들지 않으므로 `alone`에 영향이 없습니다.

### QA 세션

구현 세션은 자기가 바꾸거나 더한 함수와 모듈의 단위 테스트만 씁니다. QA 테스트는 프로젝트 저장소가 아니라 모든 프로젝트가
함께 쓰는 **QA 저장소**(`MAO_QA_REPO`, 예: `devjhwan/mao-qa`)의 `projects/<프로젝트 id>/`에 있습니다. QA 저장소의
`qa.yml`은 `project`와 `sha`를 받아 run-name `QA <project> <sha>`로 돌고, 결과를 `qa-result` artifact의
`qa-result.json`에 남깁니다.

1. PR의 필수 검사가 통과하면 **구현하지 않은 다른 세션**이 QA를 합니다. PR의 head 커밋을 띄워 요청과 완료 조건,
   회귀, 통합, 보안을 확인하고, 확인한 테스트를 QA 저장소의 `main`에서 만든 `qa/job-<작업 id>` 브랜치에 올립니다
   (찾은 버그는 실패하는 테스트로, 나머지는 통과하는 회귀 테스트로). 프로젝트 PR에는 아무것도 올리지 않고,
   `MAO-QA <키> DONE <본 커밋>`으로 시작하는 댓글을 남기고 끝냅니다. 올릴 테스트가 없으면 아무것도 올리지 않아도 됩니다.
2. 서버가 QA 저장소의 `qa.yml`을 `qa/job-<작업 id>`(없으면 `main`)에서 PR의 현재 head로 시작하고, 결과를 읽어 PR에
   댓글로 남깁니다(통과/실패, 실행 링크, 실패한 테스트와 메시지).
3. **통과하면 병합합니다.** 실패하면 구현 세션이 고쳐 올리기를 기다리고, 새 head마다 필수 검사와 `qa.yml`을 같은 ref로
   다시 돌려 둘 다 통과하면 병합합니다. 고친 커밋에는 QA 세션을 새로 시작하지 않습니다.
   구현 세션이 실패한 QA 테스트가 틀렸고(요청과 어긋나거나 코드 밖의 이유로 실패) 코드가 맞다고 판단하면, 고치지 않고
   첫 줄이 정확히 `MAO-QA-DISPUTE <실패한 head 커밋 40자>`인 댓글에 어느 테스트가 왜 틀렸는지 남깁니다. 서버는 그
   head의 검사가 실패했을 때 그 커밋의 이의 댓글이 있으면 기다리지 않고 사람에게 남깁니다(`detail`
   `needs a person to merge: the implement session says a QA test is wrong`, `stage` `qa`). 키가 없는 대신 이의는
   작업을 사람에게 넘길 뿐입니다. 다른 커밋의 이의나 통과한 검사에 대한 이의는 무시하고, 새 커밋이 오면 그 head에서
   같은 ref로 `qa.yml`을 다시 돌리며 이전 커밋의 이의는 적용하지 않습니다.
   실패한 QA 테스트가 틀렸는지는 사람이 `judge_qa_test`(`POST /jobs/{id}/qa-test/judge`,
   `{"wrong": true|false, "reason": "..."}`, 이유 필수)로 판단합니다. `checking`이고 PR의 현재 head에 대한 현재 QA 세션의
   마지막 `qa.yml` 검사가 테스트 실패로 끝나, 고치기를 기다리거나(`the QA tests failed: waiting for a fix`) 이의로 멈춘
   작업만 받고, 그 밖에는(검사 전·중, 통과, 오류, 이미 판단함, 고치는 QA 세션이 도는 중, 새 head) 409 `WRONG_STATE`입니다.
   작업 기록 `qa_judged`에 `wrong: <이유>` 또는 `right: <이유>`가 남고, 결과표의 `interventions.qa_judged`로 셉니다.
   판단은 그 head 커밋에 적용되어, 판단한 head에 대한 이의 댓글은 더 이상 작업을 멈추지 않습니다.
   - `wrong: true`: 서버가 새 QA 세션을 시작해, 실패한 테스트와 메시지, 사람의 이유를 주고 기존 QA 브랜치에서 그
     테스트만 요청을 맞게 검사하도록 고치게 합니다(다른 테스트와 QA 지시문의 규칙은 그대로). 세션이 같은 head 커밋으로
     DONE 댓글을 남기면 새 커밋 없이 그 head에서 QA 브랜치로 `qa.yml`을 다시 돌립니다. 또 실패하면 평소처럼 고치기를 기다립니다.
   - `wrong: false`: 서버가 PR에 첫 줄이 `MAO-QA-JUDGED <커밋> right`이고 "A person checked the failing QA tests: they
     are right. Fix the code."와 이유가 담긴 댓글을 한 번 남기고, 작업은 고치기를 기다립니다. 구현 세션의 다음 커밋은 평소처럼 검사합니다.
4. 실패 전에 PR에 새 커밋이 오면 QA 세션을 다시 시작합니다(QA 세션은 모두 3번까지).
5. `qa.yml`을 시작하지 못하거나, 실행을 찾지 못하거나, 결과를 읽지 못하거나, QA 세션이 `MAO_QA_TIMEOUT_HOURS` 안에
   DONE 댓글을 남기지 않으면 서버가 결정하지 않고 사람에게 남깁니다.
   `qa.yml` 검사가 오류로 끝나 멈춘 작업은 사람이 원인(예: 서버 토큰 권한)을 고친 뒤 `retry_qa_check`
   (`POST /jobs/{id}/qa-check/retry`, 선택 `{"reason": "..."}`)로 다시 돌립니다. 오류로 끝난 검사는 이력으로 남고,
   같은 QA 세션, 같은 커밋, 같은 ref로 새 검사를 만들어 서버가 다음 확인 때 `qa.yml`을 다시 시작합니다. QA 세션은 새로
   시작하지 않습니다. `checking`이고 PR의 현재 head에 대한 마지막 검사가 결과 없이 오류로 끝나 멈춘 작업만 받고, 그 밖에는
   (검사가 도는 중, 테스트가 통과·실패함, head에 검사가 없음, `.github/`·`.claude/`·gitleaks 설정 변경이나 QA 세션 무응답처럼 다른 이유로 멈춤) 409입니다.
   `qa_retried` 기록에 이유가 남고, 결과표의 `interventions.qa_retried`로 셉니다. 실패한 작업을 다시 대기열에 넣는 `retry`와는 다릅니다.
6. 작업이 `staging`에 병합되면 서버가 `qa/job-<작업 id>`를 QA 저장소의 `main`으로 PR을 열고, QA 저장소의 검사 `test`가
   통과하면 병합한 뒤 브랜치를 지웁니다. 충돌이나 검사 실패는 작업 기록(`qa_needs_person`)에 남기고 PR은 사람에게 둡니다.
   진행은 `qa_pr_opened`, `qa_merged`, `qa_no_branch` 기록으로 남습니다. 취소한 작업의 QA 브랜치는 그대로 둡니다.

작은 수정(`light`)과 `qa`가 `false`인 프로젝트(예: QA 저장소 자신)의 작업은 QA 없이 필수 검사만 통과하면 병합합니다.
`MAO_QA_REPO`가 없으면 QA가 필요한 작업은 QA 단계에서 멈추고(`checking`) 절대 병합하지 않습니다.

지키는 것:

- **검사한 커밋만 병합합니다.** 검사 뒤 새 커밋이 올라오면 GitHub이 병합을 거부합니다.
- **`.github/`, `.claude/`, `.gitleaksignore`, `.gitleaks.toml`을 바꾼 PR은 자동으로 병합하지 않습니다.** 검사 자체(비밀 스캔 설정 포함)를 약하게 만들거나, 작업 세션도 이 저장소를 받으므로 메인 세션의 지시(`.claude/`)를 바꿀 수 있기 때문입니다.
- **같은 작업을 두 번 시작하지 않습니다.** 시작 요청의 응답을 잃어버려도 다시 보내지 않습니다. 확실히 거부된 시작만 다시 시도합니다.
- **GitHub의 상태가 기준입니다.** webhook은 확인을 앞당길 뿐이라 빠지거나 중복돼도 괜찮습니다.

### QA가 찾은 문제 분류

QA 세션의 첫 `qa.yml` 검사(QA 세션이 본 커밋)에서 실패한 테스트 하나가 문제 하나입니다. 결과 없이 오류로 끝난 검사는
건너뛰므로, 결과가 있는 첫 검사가 기준입니다. 구현 세션이 고치는 동안의 재검사에서 실패한 테스트는 세지 않습니다. 실패한 테스트마다 판정 기록(`add_note`, `POST /jobs/{id}/notes`)을 남깁니다.

```
{"kind": "verdict", "label": "real", "text": "0으로 나누면 오류여야 함", "run_id": 31, "test": "tests/test_calc.py::test_divide"}
```

- `label`: `real`(실제 버그를 잡음), `minor`(버그지만 사소함), `wrong`(테스트가 틀림)
- `test`: `qa-result.json`의 `failures[].test` 그대로. 그 QA 세션의 첫 검사에서 실패한 테스트여야 합니다.
- 같은 테스트를 다시 기록하면 결과에는 마지막 기록이 쓰이고, 앞의 기록은 이력으로 남습니다.
- 거부(400): QA 세션에 `test` 없이(`TEST_NEEDED`), 첫 검사에서 실패하지 않은 테스트(결과가 아직 없을 때도,
  `TEST_NOT_FAILED`), `break` 세션에 `test`(`TEST_ON_BREAK`), 판정이 아닌 기록에 `test`(`NO_TEST`).

결과표(`job_results`, `GET /projects/{id}/results`)의 `attacks`에서 QA 세션은 이렇게 보입니다. `verdict`는 첫 검사가
통과하면 `HELD`, 실패하면 `BROKEN`, 결과가 있는 검사가 없으면 `null`입니다. 줄인 버그 수는 `counts.real`입니다.

```
{"run_id": 31, "verdict": "BROKEN", "found": [{"test": "...", "class": "real"}, {"test": "...", "class": null}],
 "counts": {"real": 1, "minor": 0, "wrong": 0, "unclassified": 1}}
```

QA 세션이 이렇게 불리기 전의 `break` 세션은 그대로 `test` 없이 세션 전체를 분류하고, 결과도 `{"run_id", "verdict", "class"}`
(요약의 판정과 첫 기록)입니다.

### 통계

`get_stats`(`GET /stats?unit=day|week|month&project_id=...`, `read` 범위)는 최근 기간을 Europe/Madrid 시간으로 나눈 묶음별
합계를 줍니다. `project_id`를 빼면 모든 프로젝트입니다. `unit`이 틀리면 400, 없는 프로젝트는 404입니다.

- `day`: 최근 30일, `week`: 최근 12주(월요일 시작), `month`: 최근 12개월. 마지막 묶음은 지금 진행 중인 기간입니다.
- `buckets`는 오래된 것부터, 빈 묶음도 0으로 모두 있습니다. `start`는 현지 날짜(그날, 그 주의 월요일, 그 달의 1일)입니다.
- 묶음과 기간 전체(`totals`)마다 `jobs: {registered, released}`, `minutes: {waiting, working, attacking, total}`,
  `usage: {implement, qa}`(각각 `input_tokens`, `output_tokens`, `cache_write_tokens`, `cache_read_tokens`, `cost_usd`)가 있습니다.
- 넣는 묶음: `registered`는 작업의 `created_at`, `released`는 `released`가 된 때, `minutes`는 `staging`에 간 때(값은
  결과표의 `minutes`), `usage`는 세션의 `started_at`과 종류(`break` 세션은 `qa`로). 사용량이 기록되지 않은 세션은 0입니다.

```
{"unit": "week", "project_id": null, "timezone": "Europe/Madrid", "totals": {...},
 "buckets": [{"start": "2026-09-28", "jobs": {"registered": 3, "released": 1}, "minutes": {...}, "usage": {...}}, ...]}
```

### 수정 요청

`staging`에 있는 결과가 의도와 다르면 새 작업을 처음부터 쓰지 않고 수정을 요청합니다(`request_revision`,
`POST /jobs/{id}/revise`). 바꿀 점과 바뀐 뒤의 완료 조건만 주면, 서버가 원래 요청, 완료 조건, PR 내용을 붙여 새 작업으로
등록합니다. 새 작업은 원래 작업에 연결되어(`revises`, `revised_by`) "다시 시킨 횟수"로 셀 수 있습니다.

### 요청 고치기

아직 `staging`에 가지 않은 작업(`queued`, `running`, `checking`, `failed`)은 요청과 완료 조건을 고칠 수 있습니다(`amend_job`,
`PATCH /jobs/{id}`). `request`, `criteria`, `summary` 중 보낸 것만 바뀌고 상태는 그대로입니다. `summary`만 보내면
`staged`, `released` 작업도 고칠 수 있습니다. 고친 뒤 시작하는 세션(QA, 재시도)은 새
내용을 받지만, 이미 일하는 세션은 예전 내용 그대로이므로 `send_message`로 직접 알려야 합니다. 고칠 때마다 `amended` 기록에 바뀐
항목의 이전 값이 남습니다.

### 이슈

이슈는 해야 할 일 하나(문제, 개선, 아이디어)를 MAO의 DB에 남긴 것입니다. 새 세션은 MAO만 보고 무엇이 남았는지 알 수
있습니다. 작업은 이슈를 세션에 넘기는 단위입니다. 이슈 하나에 작업이 여럿 이어질 수 있고, 작업 없이 닫을 수도 있습니다.

| 도구 | REST | 하는 일 |
|---|---|---|
| `create_issue` | `POST /issues` | `project_ids`, `title`, `body`, 선택 `parent_id`로 만들기 |
| `list_issues` | `GET /issues` | 최신순. `project_id`, `state`, `q`, `parent_id`(바로 아래 자식만), `top_level`(`true`면 부모 없는 이슈만)로 거르고 `page`, `size`로 나눔 |
| `get_issue` | `GET /issues/{id}` | 이슈와 이어진 작업(`id`, `title`, `state`), 바로 아래 자식 이슈(`children`: `id`, `title`, `state`), 기록(`events`, 아래 [기록](#기록)) |
| | `GET /issues/{id}/revisions` | 제목·본문 이력. 오래된 순으로 `id`, `title`, `actor`, `at`(본문 없음) |
| | `GET /issues/{id}/revisions/{rev}` | 이력 하나의 `title`, `body`. 이슈나 이력이 없거나 다른 이슈의 이력이면 404 |
| `update_issue` | `PATCH /issues/{id}` | `title`, `body`, `project_ids`, `parent_id` 바꾸기. `parent_id`는 `null`이면 부모에서 떼어냄 |
| `close_issue` | `POST /issues/{id}/close` | `{"reason": "done" \| "dropped"}`. 이어진 작업이 대기·진행 중이거나 열린 자식 이슈가 있으면 409 |
| `reopen_issue` | `POST /issues/{id}/reopen` | 다시 열기. 부모가 닫혀 있으면 409 |
| `set_job_issue` | `PUT /jobs/{id}/issue` | `{"issue_id": 3}`로 잇고 `null`로 끊기 |

이슈는 나무를 이룹니다. 큰 이슈가 부모이고 그 부분들이 자식 이슈입니다(`parent_id`, 없으면 `null`인 최상위 이슈).
모든 이슈 응답에 `parent_id`가 있습니다. 부모와 자식의 프로젝트는 달라도 됩니다.

- 깊이는 최상위를 1로 세어 8단계까지입니다. 부모를 바꾸면 아래 이슈가 모두 함께 옮겨지므로, 옮긴 뒤 가장 깊은 자손이
  8단계를 넘으면 거부합니다. 8단계 이슈 아래에 만들 수도 없습니다(400 `ISSUE_TOO_DEEP`).
- 자기 자신이나 자기 자손을 부모로 둘 수 없습니다(A→B→C→A 포함, 400 `ISSUE_CYCLE`).
- 닫힌 이슈 아래에 열린 이슈가 있을 수 없습니다. 열린 자식이 있으면 닫을 수 없고(409 `ISSUE_HAS_OPEN_CHILD`), 부모가 닫혀
  있으면 다시 열 수 없으며, 닫힌 이슈를 열린 이슈의 부모로 두거나 닫힌 이슈 아래에 새로 만들 수도 없습니다(409 `ISSUE_PARENT_CLOSED`).
- 없는 부모는 404 `ISSUE_NOT_FOUND`입니다.

작업은 등록할 때 `issue_id`를 줄 수 있고, 수정 작업은 원래 작업의 이슈를 물려받습니다. 작업의 프로젝트가 이슈의
`project_ids`에 있어야 이을 수 있습니다. 작업 목록(`search_jobs`, `GET /jobs`)은 최신순이고 `project_id`, `state`, `q`,
`issue_id`(그 이슈에 이어진 작업만)로 거르며(모두 맞아야 함) `page`, `size`로 나눕니다. 없는 이슈나 작업이 없는 이슈는 빈 페이지(200)이고,
정수가 아닌 `issue_id`는 400입니다. 모든 경로는 입력이 잘못된 요청에 400, 대상이 없으면 404, 상태가 허락하지 않으면 409로 답합니다.

### 기록

프로젝트, 작업, 이슈에 일어난 일은 모두 한 기록(`events`)에 남습니다. 항목마다 `id`, `item_type`(`project`, `job`,
`issue`), `item_id`(그 항목의 id를 문자열로), `action`(일어난 일), `detail`, `actor`, `at`이 있습니다. `actor`는 바꾼 토큰의
이름이고, 서버가 스스로 한 일은 `system`입니다. 그래서 `system`이라는 이름의 토큰은 만들 수 없습니다(400). 측정 기록(`grades`,
`notes`)과 이슈 이력의 `actor`도 같습니다.

- 작업(`GET /jobs/{id}`, `get_job`의 `events`): `queued`, `running`, `checking`, `staged`, `released`, `failed`,
  `cancelled`, `amended`, `resumed`, `qa_retried`, `qa_judged`, `start_retried`, `issue_set`, `note`, `grade`, `usage`, `qa_*` 등.
- 프로젝트(`GET /projects/{id}`의 `events`): `created`, `updated`(바뀐 값).
- 이슈: `created`, `edited`(제목이나 본문이 실제로 바뀐 때만, `revision <n>`), `parent_changed`(`<전> → <후>`, 부모가
  없으면 `none`), `projects_changed`(`<전 목록> → <후 목록>`, `, `로 이음), `closed`(`done`/`dropped`), `reopened`.

이슈의 `events`(`GET /issues/{id}`, `get_issue`)는 오래된 순으로 그 이슈의 기록과, 이어진 작업들의 `queued`, `staged`,
`released`, `failed`, `cancelled`, 사람이 병합해야 해서 멈춘 `checking`(`detail`이 `needs a person to merge`로 시작)을
섞어 보여 줍니다. 이슈의 제목과 본문은 만들 때와 바뀔 때마다 통째로 이력(`issue_revisions`)에 남습니다.

### ETag와 동시 수정

모든 `GET` 응답에는 응답 본문의 SHA-256으로 만든 강한 `ETag`(예: `"3f2a…"`, `W/` 없음)가 붙습니다. 요청의
`If-None-Match`가 그 값과 맞으면(`*`, 여러 값, `W/` 붙은 값도 됨) 본문 없이 `304 Not Modified`와 같은 `ETag`로 답합니다.
서버가 하는 일은 그대로이고 전송과 클라이언트의 일만 줄어듭니다. 오류 응답에도 `ETag`는 붙지만 304가 되지는 않습니다.

모든 `PATCH`(`/issues/{id}`, `/jobs/{id}`, `/projects/{id}`)는 선택으로 `If-Match`를 받습니다. 지금 그 항목의 상세 `GET`
(`GET /issues/{id}`, `GET /jobs/{id}`)이 돌려줄 `ETag`와 비교해(`W/` 붙은 값도 됨, `*`는 항상 맞음) 다르면 아무것도 바꾸지 않고
`412 PRECONDITION_FAILED`로 답합니다. 프로젝트는 `events`가 없는, `GET /projects` 목록에 나오는 그 프로젝트의 JSON 객체를
같은 방식(공백 없는 UTF-8 JSON)으로 해시한 값과 비교합니다. `If-Match`가 없으면 전과 똑같이 동작합니다.
Cloudflare 같은 프록시는 받은 강한 `ETag`를 `W/"…"`로 바꿔 클라이언트에 넘기므로, 받은 값을 그대로 돌려보내도 맞도록
`W/`는 무시합니다. `ETag`가 본문 전체의 해시라 값이 같으면 내용도 같아 안전합니다. 해시가 다르면 `W/`가 있든 없든 412입니다.

MCP에서는 `get_issue`, `get_job`의 결과에 `etag`(같은 항목의 `GET` 응답 `ETag`와 같은 값)가 있고, `update_issue`,
`amend_job`은 선택 인자 `if_match`를 받아 같은 규칙으로 거부합니다. 이슈 본문을 읽고 덧붙여 통째로 저장할 때 그 사이 다른
사람이 고친 내용을 모르고 지우지 않도록, 읽은 `etag`를 `if_match`로 넘깁니다.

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
| `MAO_JOB_TIMEOUT_HOURS` | 작업 제한 시간(기본 6시간). 작업의 마지막 진행(그 작업의 가장 최근 세션(구현·QA) 시작, 가장 최근 `resumed` 기록, PR head 커밋의 committer 시각 중 가장 늦은 때. 커밋 시각을 읽지 못하면 빼고 봄)부터 셉니다. 그 뒤로 진행이 없으면 PR이 없을 때 `no pull request in time`, 있을 때 `not ready in time: ...`으로 `failed`가 됩니다. 거부된 시작을 다시 시도하는 기간도 같습니다 |
| `MAO_QA_REPO` | QA 저장소(`owner/name`). 기본값 없음. 없으면 QA가 필요한 작업은 병합하지 않습니다. `MAO_GITHUB_TOKEN`에 이 저장소의 Contents·Pull requests 쓰기와 Actions 쓰기를 줍니다 |
| `MAO_QA_TIMEOUT_HOURS` | QA 세션이 DONE 댓글을 남길 제한 시간(기본 1시간) |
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

`qa`(기본 `true`)를 `false`로 주면 그 프로젝트의 작업은 QA 없이 병합합니다. `description`(기본 `""`)은 프로젝트의
짧은 설명입니다. 일반 텍스트로 줄바꿈을 그대로 두며 최대 500자이고, `null`이나 500자를 넘는 값은 `400`으로 거절합니다.
`GET /projects`와 MCP `list_projects`가 돌려주고, 설명이 없던 프로젝트는 `""`입니다. `GET /projects/{id}`는 프로젝트 하나와
그 기록(`events`)을 돌려줍니다. `PATCH /projects/{id}`로 `name`,
`routine_id`, `checks`, `qa`, `description`을 바꿀 수 있습니다(`""`로 지우기).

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
| `board/measures` | 측정 기록, 결과표, 통계 |
| `board/mcp.py` | 일반 Claude가 쓰는 도구 |
| `board/auth`, `board/core` | 토큰, DB, 설정, 기록 |
