# 포트폴리오 진행 계획

MAO가 실제 서비스를 얼마나 잘 만드는지 [측정 기준](metrics.md)대로 재는 것이 목표입니다. 이 문서는 정한 것과 다음 할 일을
적습니다. 일이 진행되면 고칩니다. 새 세션은 여기서 시작하고, 실제 상태는 `mao` 도구와 GitHub에서 확인합니다.

## 정한 것

### 시험 서비스: `mao-booking`
| 항목 | 내용 |
|---|---|
| 무엇을 | 회의실 여러 개를 30분 단위로 예약 |
| 누가 | 가입한 사용자가 예약하고, 관리자가 회의실을 관리 |
| 첫 버전 | 가입·로그인, 빈 시간 보기, 예약, 취소, 내 예약 목록 (결제와 알림은 제외) |
| 기술 | FastAPI + PostgreSQL + 간단한 웹 화면. 겹치는 예약은 DB가 직접 막음 |
| 저장소 | 공개, `devjhwan/mao-booking` |

MAO 작업 순서(각각 앞의 것이 `staging`에 있어야 시작):

| # | 작업 |
|---|---|
| B1 | 가입·로그인, 사용자/관리자 역할 |
| B2 | 회의실 관리(관리자) |
| B3 | 빈 시간 보기(30분 단위) |
| B4 | 예약: 겹침은 DB가 막고, 동시 요청도 처리 |
| B5 | 취소와 내 예약 목록 |
| B6 | 웹 화면 |

작업마다 세부 동작은 등록할 때 사용자에게 묻고, 숨긴 시험을 먼저 만듭니다([측정 방법](measuring.md)).

### 숨긴 시험
비공개 저장소 `devjhwan/mao-hidden-tests` 하나에 프로젝트별 폴더로 둡니다. 루틴의 저장소 목록에는 넣지 않습니다.
`main`은 강제 push와 삭제를 막습니다. 프로젝트가 끝나면 공개해 기록을 증거로 씁니다.

### GitHub 계정
- `devjhwan`: 사람. 저장소 주인, `main` 병합
- `devjhwan-claude`: Claude. 각 저장소의 협업자(쓰기)

Claude가 쓸 수 있는 저장소는 `devjhwan-claude`가 협업자이고, devjhwan 계정의 Claude GitHub 앱이 허용한 저장소입니다
(앱은 All repositories). Claude는 `main` 보호를 풀 수 있는 권한을 갖지 않습니다.

### 새 프로젝트 만들기
`scripts/new-project.ps1`은 PC에서만 돌아서, MAO-server의 GitHub Actions 워크플로로 바꿉니다.
- 프로젝트 이름만 받아 저장소 생성, 첫 커밋(CODEOWNERS `* @devjhwan`, 검사 `test` 워크플로, README), `main`·`staging`
  브랜치와 보호 규칙, `devjhwan-claude` 초대, webhook, MAO 등록까지 합니다.
- devjhwan의 fine-grained 토큰, `MAO_ADMIN_TOKEN`, webhook 비밀값은 `new-project` Environment에만 둡니다. 승인자는
  devjhwan, 실행은 `main`에서만 됩니다. Claude가 실행을 요청하고 devjhwan이 승인합니다.
- 스크립트는 Python으로 다시 쓰고 `new-project.ps1`은 지웁니다.

## 다음 할 일

1. **사용자:** `mao-hidden-tests` 만들기(Private, README 포함), `devjhwan-claude` 초대, `main` 보호 규칙 (휴대폰 가능)
2. **Claude + 사용자(PC):** New project 워크플로 만들기. 사용자는 토큰을 만들고 Environment를 설정한 뒤 PR을 병합
3. 워크플로로 `mao-booking` 만들기
4. B1부터: 세부 동작 묻기 → 숨긴 시험 작성·공개 → 작업 등록 → 측정 기록

## 기억할 것
- `MAO_GITHUB_TOKEN`(devjhwan-claude, classic)은 2027-01-07쯤 만료됩니다. 만료되면 서버가 알림 없이 멈춥니다.
- MCP 도구 목록은 대화를 시작할 때 받아 옵니다. 서버를 배포한 뒤 새 도구는 새 대화에서 보입니다.
