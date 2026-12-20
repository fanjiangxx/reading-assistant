$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Start-ZhiyeEngine {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw '未找到 Docker 命令。请安装 Docker Desktop，重新打开启动器。'
    }
    $endpoint = docker context inspect --format '{{.Endpoints.docker.Host}}'
    if ($LASTEXITCODE -ne 0 -or $endpoint -notin @('npipe:////./pipe/dockerDesktopLinuxEngine','npipe:////./pipe/docker_engine') -or $env:DOCKER_HOST) {
        throw '请使用本机 Docker Desktop 的 Linux 容器环境，并清除外部 DOCKER_HOST 设置。'
    }
    # Windows PowerShell 5.1 turns redirected native stderr into a terminating error under Stop.
    $ErrorActionPreference = 'Continue'
    $engine = docker info --format '{{.OSType}}' 2>$null
    $ErrorActionPreference = 'Stop'
    if ($LASTEXITCODE -ne 0) {
        Write-Host '正在启动 Docker Desktop，请稍候…'
        docker desktop start --timeout 180 | Out-Host
        if ($LASTEXITCODE -ne 0) {
            throw 'Docker Desktop 未就绪，请手动打开它，等引擎运行后重新启动知页。'
        }
        $engine = docker info --format '{{.OSType}}'
    }
    if ($LASTEXITCODE -ne 0 -or 'linux' -notin $engine) {
        throw 'Docker 引擎未就绪，请在 Docker Desktop 切换到 Linux 容器。'
    }
}

function Test-ZhiyeListener([int]$Port) {
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    foreach ($socket in $listeners) {
        if ($socket.Port -eq $Port -and $socket.Address.Equals([Net.IPAddress]::Loopback)) { return $true }
    }
    return $false
}

function Get-ZhiyePort {
    $id = @(docker @compose ps -q api)
    if ($LASTEXITCODE -ne 0 -or $id.Count -ne 1) { throw '无法确认知页网页容器，请检查 Docker 状态。' }
    # Inspect only bindings and health. Full inspect output contains private configuration.
    $format = '{{json .HostConfig.PortBindings}}|{{json .NetworkSettings.Ports}}|{{.State.Health.Status}}'
    $row = docker inspect --format $format $id[0]
    if ($LASTEXITCODE -ne 0 -or -not $row) { throw '读取网页端口失败，请检查 Docker 状态。' }
    $configured, $runtime, $health = $row.Split('|')
    if ($health -ne 'healthy') { throw '网页容器尚未就绪，请查看 Docker Desktop 中的 api 服务。' }
    $binding = ($configured | ConvertFrom-Json).'8001/tcp'
    if ($binding.Count -ne 1 -or $binding[0].HostIp -ne '127.0.0.1' -or
        $binding[0].HostPort -notmatch '^[1-9][0-9]{0,4}$' -or
        [int]$binding[0].HostPort -gt 65535) { throw '请检查 ZHIYE_PORT 和本机端口绑定。' }
    $port = [int]$binding[0].HostPort
    $active = ($runtime | ConvertFrom-Json).'8001/tcp'
    if (-not $active) { return }
    if ($active.Count -ne 1 -or $active[0].HostIp -ne '127.0.0.1' -or $active[0].HostPort -ne "$port") {
        throw '实际端口与知页配置不一致，请检查 Docker Desktop 的端口映射。'
    }
    if (Test-ZhiyeListener $port) { return $port }
}

function Start-ZhiyeSite {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) { throw '项目目录中缺少 .env，请先恢复本机配置。' }
    # Only this child process uses the project's model settings.
    $env:DEEPSEEK_API_KEY = $null
    $env:DEEPSEEK_BASE_URL = $null
    $env:FINRAG_MODEL = $null
    $compose = @('compose','-p','zhiye','--env-file','.env','-f','compose.zhiye.yml')
    Start-ZhiyeEngine
    Write-Host '正在启动知页，首次构建耗时较长…'
    docker @compose up -d --build --wait --wait-timeout 240 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw '启动失败。请查看上方报错，检查端口占用、模型目录和 Docker 状态。' }
    foreach ($attempt in 1,2) {
        foreach ($poll in 1..5) {
            $port = Get-ZhiyePort
            if ($port) {
                Write-Host "知页服务健康，本机端口已监听。请打开 http://localhost:$port/ ，更新后按 Ctrl+F5。"
                return
            }
            if ($poll -lt 5) { Start-Sleep -Seconds 1 }
        }
        if ($attempt -eq 1) {
            Write-Host '网页端口未就绪，仅重建知页 api 服务一次…'
            docker @compose up -d --no-deps --force-recreate --wait --wait-timeout 120 api | Out-Host
            if ($LASTEXITCODE -ne 0) { throw '恢复网页服务失败，请检查端口占用和 Docker Desktop 状态。' }
        }
    }
    throw '容器已启动，但本机端口仍未就绪。请重启 Docker Desktop 后重试，保留现有数据卷。'
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
        Start-ZhiyeSite
    } catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
        exit 1
    }
}
