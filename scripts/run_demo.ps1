# 환불지기 Windows 실행 스크립트.
# 사용법(저장소 어디서든): powershell -ExecutionPolicy Bypass -File scripts\run_demo.ps1
# 하는 일: uv 확인 -> 가상환경·의존성 확인(없으면 uv sync) -> 환경 점검 -> 서버 실행(http://127.0.0.1:8000/).
# 네트워크는 uv sync가 패키지를 받을 때만 쓰이며, 모델·유료 API는 호출하지 않는다.
param(
    [switch]$SkipCheck,   # 환경 점검(scripts\check_env.py)을 건너뛴다
    [switch]$NoHagwon     # 학원·교습소 화면(제한 범위)을 끈다. 기본은 시연 편의를 위해 켠다(헬스장·PT 동작은 같다)
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:PYTHONUTF8 = "1"
# CLI 연결 상태만 확인한다. 자동 전송에는 화면 동의와 증빙별 가리기 승인이 필요하다.
if (-not $env:CLI_ENABLED) { $env:CLI_ENABLED = "true" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv를 찾지 못했습니다. https://docs.astral.sh/uv/ 에서 설치한 뒤 다시 실행하세요." -ForegroundColor Red
    exit 1
}

# 가상환경과 의존성이 없으면 README와 같은 명령으로 만든다.
if (-not (Test-Path (Join-Path $root ".venv\Scripts\python.exe"))) {
    Write-Host "가상환경이 없어 만듭니다: uv sync --locked --python 3.12" -ForegroundColor Yellow
    uv sync --locked --python 3.12
    if ($LASTEXITCODE -ne 0) { Write-Host "uv sync 실패" -ForegroundColor Red; exit 1 }
} else {
    uv run --no-sync python -c "import fastapi, uvicorn, refundkeeper" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "의존성이 부족해 맞춥니다: uv sync --locked --python 3.12" -ForegroundColor Yellow
        uv sync --locked --python 3.12
        if ($LASTEXITCODE -ne 0) { Write-Host "uv sync 실패" -ForegroundColor Red; exit 1 }
    }
}

if (-not $SkipCheck) {
    uv run --no-sync python -X utf8 scripts\check_env.py
    if ($LASTEXITCODE -ne 0) {
        Write-Host "필수 점검이 실패해 서버를 시작하지 않습니다." -ForegroundColor Red
        exit 1
    }
}

if (-not $NoHagwon) {
    $env:HAGWON_ENABLED = "true"
    Write-Host "학원·교습소 화면을 켰습니다(HAGWON_ENABLED=true). 끄려면 -NoHagwon 을 붙이세요." -ForegroundColor Cyan
}
Write-Host "환불지기를 시작합니다. 브라우저에서 http://127.0.0.1:8000/ 를 여세요. 종료는 Ctrl+C." -ForegroundColor Green
uv run --no-sync python -m refundkeeper.api
