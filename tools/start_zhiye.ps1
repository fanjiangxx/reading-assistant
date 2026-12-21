param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Start-ZhiyeEngine {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw '未找到 Docker 命令。请安装 Docker Desktop，重新打开启动器。'
    }
    if ($env:DOCKER_HOST) {
        throw '请清除外部 DOCKER_HOST 设置后再启动本机站点。'
    }
    try {
        $endpoint = docker context inspect --format '{{.Endpoints.docker.Host}}'
        if ($LASTEXITCODE -ne 0 -or -not $endpoint) { throw 'context' }
    } catch {
        throw '无法读取 Docker 上下文。请确认 Docker Desktop 能正常运行，检查内存和磁盘空间后重试。'
    }
    if ($endpoint -notin @('npipe:////./pipe/dockerDesktopLinuxEngine','npipe:////./pipe/docker_engine')) {
        throw '请切换到本机 Docker Desktop 的 Linux 容器环境。'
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

function Get-ZhiyeModelDirectory {
    # Ask Compose to resolve .env, process overrides and relative paths just as it will for up.
    # The worker's configuration excludes the API credentials. Never print the resolved JSON.
    $previous = [Console]::OutputEncoding
    $ErrorActionPreference = 'Continue'
    try {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $json = docker @compose config --format json worker 2>$null
        if ($LASTEXITCODE -ne 0) { throw 'Compose config' }
        $ErrorActionPreference = 'Stop'
        $config = ($json -join [Environment]::NewLine) | ConvertFrom-Json
        $model = @($config.services.worker.volumes | Where-Object {
            $_.type -eq 'bind' -and $_.target -eq '/models/bge-small-zh-v1.5' -and $_.read_only
        })
        if ($model.Count -ne 1 -or -not $model[0].source) { throw 'model mount' }
        return $model[0].source
    } catch {
        throw '无法解析检索模型挂载。请检查 Docker Compose 版本、.env 及 compose.zhiye.yml。'
    } finally {
        [Console]::OutputEncoding = $previous
    }
}

function Get-ZhiyeFileDigest([string]$Path) {
    $file = [IO.File]::OpenRead($Path)
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($hash.ComputeHash($file)).Replace('-', '')
    } finally {
        $hash.Dispose()
        $file.Dispose()
    }
}

function Assert-ZhiyeModel {
    $folder = Get-ZhiyeModelDirectory
    $hint = '首次安装请按 README 运行 python tools/prepare_model.py，并核对 ZHIYE_BGE_DIR。'
    if (-not (Test-Path -LiteralPath $folder -PathType Container)) {
        throw "检索模型目录不存在。$hint"
    }
    $portable = Join-Path (Get-Location).Path '.models\bge-small-zh-v1.5'
    $pinned = [IO.Path]::GetFullPath($folder).TrimEnd('\','/') -eq $portable
    $files = (Get-Content -LiteralPath "$PSScriptRoot/bge.json" -Encoding UTF8 -Raw | ConvertFrom-Json).files
    if ($pinned) {
        $required = $files.PSObject.Properties.Name
    } else {
        $required = @('config.json', 'model.safetensors')
        if (-not (Test-Path -LiteralPath (Join-Path $folder 'tokenizer.json') -PathType Leaf)) {
            $required += 'vocab.txt'
        } else { $required += 'tokenizer.json' }
    }
    foreach ($name in $required) {
        $path = Join-Path $folder $name
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -eq 0) {
            throw "检索模型文件缺失或为空 $name。$hint"
        }
        if ($pinned -and (Get-ZhiyeFileDigest $path) -ne $files.$name) {
            throw "检索模型文件校验失败 $name。请保留原目录，检查模型版本或重新准备干净目录。"
        }
    }
    if ($pinned) { Write-Host '本地检索模型版本和文件校验通过。' }
    else { Write-Host '自定义检索模型的必需文件存在，未核对版本。' }
}

function Start-ZhiyeSite {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) { throw '项目目录中缺少 .env。首次安装请运行 Copy-Item env.example .env，已有书库请恢复原配置。' }
    # Only this child process uses the project's model settings.
    $env:DEEPSEEK_API_KEY = $null
    $env:DEEPSEEK_BASE_URL = $null
    $env:FINRAG_MODEL = $null
    $compose = @('compose','-p','zhiye','--env-file','.env','-f','compose.zhiye.yml')
    Start-ZhiyeEngine
    Assert-ZhiyeModel
    if ($CheckOnly) {
        Write-Host '启动环境检查通过。未构建或启动站点，未调用在线模型。'
        return
    }
    Write-Host '正在启动知页，首次构建耗时较长…'
    docker @compose up -d --build --wait --wait-timeout 240 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw '启动失败。若拉取或安装超时，请检查 Docker Hub、Debian、PyTorch 与 PyPI 的网络连接。若网页端口被占用，请检查 ZHIYE_PORT。' }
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
