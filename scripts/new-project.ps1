<#
새 프로젝트를 공개 GitHub 저장소로 만들고 MAO-server에 연결한다.
저장소 주인이 직접 실행한다. GitHub 로그인과 MAO 토큰은 이 창의 메모리에만 있고 저장되지 않는다.
중간에 멈추면 다시 실행해도 된다. 이미 된 단계는 건너뛴다.

  powershell -ExecutionPolicy Bypass -File scripts\new-project.ps1 -Path C:\Users\me\Projects\my-app
#>
param(
    [Parameter(Mandatory)] [string] $Path,  # 폴더 이름이 저장소와 프로젝트 이름이 된다
    [string] $Owner = 'devjhwan',
    [string] $Claude = 'devjhwan-claude',
    [string] $Routine = 'trig_01XC2ZhJzFTHk7xJodUiwFnp',
    [string] $Mao = 'https://mao-server.onrender.com'
)
$ErrorActionPreference = 'Stop'
$OutputEncoding = [Text.Encoding]::ASCII
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Stop-Setup([string] $message) {
    Write-Host "멈춤: $message" -ForegroundColor Red
    exit 1
}

function Read-Secret([string] $prompt) {
    (New-Object Net.NetworkCredential('', (Read-Host $prompt -AsSecureString))).Password.Trim()
}

# Every API list below fits in one page of 100.
function Invoke-Api([string] $method, [string] $url, $headers, $body) {
    $call = @{ Method = $method; Uri = $url; Headers = $headers; UseBasicParsing = $true }
    if ($null -ne $body) {
        $call.ContentType = 'application/json'
        $call.Body = ConvertTo-Json $body -Depth 10
    }
    Invoke-RestMethod @call
}

function Test-Api([string] $url, $headers) {
    try { Invoke-Api GET $url $headers | Out-Null; $true }
    catch [Net.WebException] {
        if ([int] $_.Exception.Response.StatusCode -ne 404) { throw }
        $false
    }
}

function Invoke-Git {
    git -C $Path @args
    if ($LASTEXITCODE -ne 0) { Stop-Setup "git $args" }
}

# --- 폴더 확인

if (-not (Test-Path "$Path\.git")) { Stop-Setup "git 저장소가 아닙니다: $Path" }
$Path = (Resolve-Path $Path).Path
$name = Split-Path $Path -Leaf
if ($name -cnotmatch '^[a-z0-9][a-z0-9-]{0,31}$') { Stop-Setup "폴더 이름은 영문 소문자, 숫자, -만 됩니다: $name" }
if ((Invoke-Git branch --show-current) -ne 'main') { Stop-Setup 'main 브랜치에서 실행하세요.' }
if (Invoke-Git status --porcelain) { Stop-Setup '커밋하지 않은 변경이 있습니다.' }
Invoke-Git rev-parse --verify --quiet HEAD | Out-Null
$owners = "$Path\.github\CODEOWNERS"
if (-not (Test-Path $owners) -or (Get-Content $owners) -notcontains "* @$Owner") {
    Stop-Setup ".github\CODEOWNERS에 '* @$Owner' 줄이 필요합니다."
}
if (-not (Select-String -Path "$Path\.github\workflows\*.yml" -Pattern '^  test:\s*$' -Quiet)) {
    Stop-Setup ".github\workflows에 검사 'test'가 필요합니다."
}

$origin = "git@github.com:$Owner/$name.git"
$repo = "https://api.github.com/repos/$Owner/$name"
$remotes = @(Invoke-Git remote)
if ($remotes -contains 'origin' -and (Invoke-Git remote get-url origin) -ne $origin) {
    Stop-Setup "origin이 $origin 이 아닙니다."
}
Write-Host "공개 저장소 $Owner/$name 을 만들고 MAO에 연결합니다. 누구나 코드를 볼 수 있습니다."
if ((Read-Host '계속할까요? (y/n)') -ne 'y') { Stop-Setup '취소했습니다.' }

# --- 로그인

Write-Host "브라우저에서 $Owner 계정으로 로그인하세요."
# `fill` does not store what it gets, and the namespace keeps it from finding a stored login.
$env:GCM_NAMESPACE = 'mao-new-project'
$env:GCM_GITHUB_AUTHMODES = 'browser'
$login = "protocol=https`nhost=github.com`nusername=$Owner`n" |
    git -c credential.helper= -c credential.helper=manager credential fill
if ($LASTEXITCODE -ne 0) { Stop-Setup 'GitHub에 로그인하지 못했습니다.' }
$token = ($login | Where-Object { $_ -like 'password=*' }) -replace '^password=', ''
$github = @{ Authorization = "Bearer $token"; Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = '2022-11-28' }
$user = (Invoke-Api GET 'https://api.github.com/user' $github).login
if ($user -ne $Owner) { Stop-Setup "$Owner 이 아니라 $user 로 로그인했습니다." }

$admin = @{ Authorization = "Bearer $(Read-Secret 'Render의 MAO_ADMIN_TOKEN')" }
try { Invoke-Api GET "$Mao/auth/tokens" $admin | Out-Null }
catch { Stop-Setup "MAO 관리자 토큰을 확인하지 못했습니다: $($_.Exception.Message)" }

# --- 저장소

if (-not (Test-Api $repo $github)) {
    Invoke-Api POST 'https://api.github.com/user/repos' $github @{ name = $name; private = $false } | Out-Null
}
if ($remotes -notcontains 'origin') { Invoke-Git remote add origin $origin }
foreach ($branch in 'main', 'staging') {
    if (-not (Test-Api "$repo/branches/$branch" $github)) { Invoke-Git push --quiet origin "main:refs/heads/$branch" }
}
Invoke-Api PATCH $repo $github @{ default_branch = 'main' } | Out-Null
Write-Host '저장소: 완료'

# --- 보호 규칙. Claude를 초대하기 전에 건다.

$existing = @((Invoke-Api GET "$repo/rulesets?per_page=100" $github) | ForEach-Object { $_.name })
foreach ($branch in 'main', 'staging') {
    if ($existing -contains "protect-$branch") { continue }
    $person = $branch -eq 'main'
    Invoke-Api POST "$repo/rulesets" $github @{
        name = "protect-$branch"; target = 'branch'; enforcement = 'active'; bypass_actors = @()
        conditions = @{ ref_name = @{ include = @("refs/heads/$branch"); exclude = @() } }
        rules = @(
            @{ type = 'deletion' }
            @{ type = 'non_fast_forward' }
            @{ type = 'pull_request'; parameters = @{
                required_approving_review_count = [int] $person
                dismiss_stale_reviews_on_push = $person
                require_code_owner_review = $person
                require_last_push_approval = $false
                required_review_thread_resolution = $false } }
            @{ type = 'required_status_checks'; parameters = @{
                strict_required_status_checks_policy = $false
                required_status_checks = @(@{ context = 'test'; integration_id = 15368 }) } }  # GitHub Actions
        )
    } | Out-Null
}
Write-Host '보호 규칙: 완료'

Invoke-Api PUT "$repo/collaborators/$Claude" $github @{ permission = 'push' } | Out-Null
Write-Host "초대: 완료 ($Claude)"

# --- 알림

$hook = "$Mao/webhooks/github"
$hooks = @((Invoke-Api GET "$repo/hooks?per_page=100" $github) | ForEach-Object { $_.config.url })
if ($hooks -notcontains $hook) {
    $secret = Read-Secret 'Render의 MAO_GITHUB_WEBHOOK_SECRET (Enter만 누르면 알림 없이 2분마다 확인)'
    if ($secret) {
        Invoke-Api POST "$repo/hooks" $github @{
            events = @('pull_request', 'check_run', 'issue_comment')
            config = @{ url = $hook; content_type = 'json'; secret = $secret }
        } | Out-Null
    }
}
Write-Host '알림: 완료'

# --- MAO

$projects = @((Invoke-Api GET "$Mao/projects" $admin) | ForEach-Object { $_.id })
if ($projects -notcontains $name) {
    Invoke-Api POST "$Mao/projects" $admin @{
        id = $name; name = $name; repo = "$Owner/$name"; routine_id = $Routine; checks = @('test')
    } | Out-Null
}
Write-Host 'MAO 등록: 완료'

Write-Host "`n끝났습니다. 남은 일 두 가지:" -ForegroundColor Green
Write-Host "1. $Claude 계정으로 초대 수락: https://github.com/$Owner/$name/invitations"
Write-Host "2. 루틴에 저장소 추가: https://claude.ai/code/routines/$Routine (Claude에게 맡겨도 됩니다)"
