param(
    [int]$Users = 30,
    [int]$SpawnRate = 5,
    [int]$Seconds = 40,
    [string]$Tag = "local"
)

# P3：一条命令跑完并落 CSV。先装 locust：
#   uv pip install -r loadtest/requirements.txt
# 只压读路径（登录态/书库/会话），不把外部 LLM 算进 QPS。
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $csv = "loadtest/results/$Tag"
    .\.venv\Scripts\python.exe -m locust `
        -f loadtest/locustfile.py `
        --headless `
        -u $Users `
        -r $SpawnRate `
        -t "$($Seconds)s" `
        --host http://127.0.0.1:8001 `
        --csv $csv `
        --only-summary `
        --stop-timeout 10s
    Write-Host "CSV: $csv`_stats.csv"
} finally {
    Pop-Location
}