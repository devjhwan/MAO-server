# 측정하는 방법

[측정 기준](metrics.md)을 실제로 따르는 순서입니다. 기준은 고정이지만, 이 문서는 도구가 바뀌면 고칩니다.
아래 도구는 MCP(`mao`)와 REST 두 가지로 쓸 수 있습니다. 작업을 나누고 등록하는 Claude가 합니다.

| 할 일 | MCP 도구 | REST |
|---|---|---|
| 메모 남기기 | `add_note` | `POST /jobs/{id}/notes` |
| 채점 결과 | `add_grade` | `POST /jobs/{id}/grades` |
| 세션 사용량 | `record_usage` | `PUT /runs/{id}/usage` |
| 결과표 | `job_results` | `GET /projects/{id}/results` |
| 취소·재시도 이유 | `cancel_job`, `retry_job`의 `reason` | `POST /jobs/{id}/cancel`, `/retry`에 `{"reason": ...}` |

## 작업을 등록하기 전

1. 요청과 완료 조건을 확정합니다.
2. 숨긴 시험을 `devjhwan/mao-hidden-tests`의 `<프로젝트>/`에 쓰고 커밋해 push합니다. 파일 이름에 작업이 드러나게
   씁니다(예: `test_b4_booking.py`).
3. 사용자에게 숨긴 시험을 보여 줍니다.
4. 작업을 등록한 뒤 바로 메모를 남깁니다: `add_note(kind="hidden_tests", label="reviewed" 또는 "not_reviewed",
   text="<mao-hidden-tests 커밋>: <파일>")`

## 작업이 `staging`에 들어간 뒤

### 사용량
`get_job`의 `runs`마다 `session_url`의 세션 기록을 읽습니다. 주소의 `cse_`를 `session_`으로 바꾼 것이 세션 id입니다.
세션의 **마지막** `result` 이벤트에 있는 `modelUsage`는 세션 전체의 누적값입니다. 모델이 여럿이면 더해서 넣습니다.

| `record_usage` | `modelUsage` |
|---|---|
| `input_tokens` | `inputTokens` |
| `output_tokens` | `outputTokens` |
| `cache_write_tokens` | `cacheCreationInputTokens` |
| `cache_read_tokens` | `cacheReadInputTokens` |
| `cost_usd` | `costUSD` |

### 채점
결과표(`job_results`)의 `commits.before`와 `commits.final`에 숨긴 시험을 돌립니다. 같은 커밋이면 한 번만 돌리고 둘 다 기록합니다.

```
python scripts/grade.py --repo https://github.com/devjhwan/<프로젝트> --commit <커밋> \
    --tests <mao-hidden-tests 체크아웃>/<프로젝트> --setup "<의존성 설치 명령>" [--invalid <무효 목록>]
```

출력의 `commit_sha`, `tests_commit`, `passed`, `failed`, `invalid`를 `add_grade`에 넣습니다(`code`는 `before`, `final`).
DB 같은 준비가 필요한 프로젝트는 `--setup`에서 준비합니다. 숨긴 시험은 커밋된 것만 채점합니다.

무효인 숨긴 시험은 `--invalid` 파일에 적고, 이유를 `add_note(kind="hidden_tests", label="invalid")`로 남깁니다.
숨긴 시험 파일 자체는 고치지 않습니다.

### 깨뜨려 보기 판정
결과표의 `attacks`에서 `verdict`가 `BROKEN`인 것마다 분류해 `add_note(kind="verdict", label="real"|"minor"|"wrong",
run_id=<그 run>)`로 남깁니다. 분류는 사용자에게 확인받습니다.

### 사람 개입
취소, 재시도, 사람이 대신 한 병합은 서버가 셉니다. 그 밖에 사람이나 MAO 밖의 세션이 코드를 고쳤으면
`add_note(kind="intervention", label="direct_fix")`, 다른 개입은 `label="other"`로 남깁니다.

## 사용자가 `staging`을 확인한 뒤

- 사용자가 버그를 찾으면 `add_note(kind="bug", label="person")`
- 최종 코드에서 실패한 숨긴 시험은 `add_note(kind="bug", label="hidden_test")`로, 원인이 같은 것은 하나로 남깁니다.
- 결과가 의도와 달라 다시 시키면 `request_revision`으로 등록합니다. 결과표의 `revised_by`로 셉니다.

## 단일 세션 비교

MAO 작업이 시작한 `staging` 커밋에서 브랜치를 만들고, 같은 요청문으로 새 세션 하나에 맡깁니다. 결과 커밋을 채점해
원래 작업에 `add_grade(code="single")`로 남기고, 그 세션의 사용량은 결과표 밖에 따로 적습니다.
