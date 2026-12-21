# No Docker daemon, configuration or network needed. Run in a separate PowerShell process.
. "$PSScriptRoot/../tools/start_zhiye.ps1"
$env:DOCKER_HOST = $null
$script:calls = @()
$script:expected = '{"8001/tcp":[{"HostIp":"127.0.0.1","HostPort":"9475"}]}'
function Test-ZhiyeListener([int]$Port) {
    if ($Port -ne 9475) { throw 'unexpected port' }
    return $script:case -ne 'no-listener'
}
function Start-Sleep([int]$Seconds) { }
function docker {
    $line = $args -join ' '
    if ($line -like 'compose *') {
        foreach ($key in 'DEEPSEEK_API_KEY','DEEPSEEK_BASE_URL','FINRAG_MODEL') {
            if (Test-Path -LiteralPath "Env:$key") { throw "Inherited setting reached Compose: $key" }
        }
    }
    $script:calls += $line
    $global:LASTEXITCODE = 0
    switch -Wildcard ($line) {
        'context inspect *' {
            if ($script:case -eq 'context-fail') { $global:LASTEXITCODE = 1; return }
            if ($script:case -eq 'remote') { return 'tcp://example.invalid:2376' }
            return 'npipe:////./pipe/dockerDesktopLinuxEngine'
        }
        'info *' {
            if ($script:case -eq 'windows') { return 'windows' }
            if ($script:case -like 'cold*' -and -not $script:started) { $global:LASTEXITCODE = 1; return }
            return 'linux'
        }
        'desktop start --timeout 180' {
            $script:started = $true
            if ($script:case -eq 'cold-fail') { $global:LASTEXITCODE = 1 }
            return
        }
        'compose -p zhiye --env-file .env -f compose.zhiye.yml config --format json worker' {
            if ($script:case -eq 'bad-config') { $global:LASTEXITCODE=1; return }
            $folder = switch ($script:case) {
                'missing-folder' { 'missing' }
                'partial' { 'partial' }
                'bad-hash' { '.models/bge-small-zh-v1.5' }
                default { 'custom' }
            }
            $bind = @{type='bind'; target='/models/bge-small-zh-v1.5'; source=(Join-Path $PWD $folder); read_only=$true}
            return (@{services=@{worker=@{volumes=@($bind)}}} | ConvertTo-Json -Depth 7)
        }
        'compose -p zhiye --env-file .env -f compose.zhiye.yml up -d --build --wait --wait-timeout 240' {
            if ($script:case -eq 'build-fail') { $global:LASTEXITCODE = 1 }
            return
        }
        'compose -p zhiye --env-file .env -f compose.zhiye.yml up -d --no-deps --force-recreate --wait --wait-timeout 120 api' {
            $script:repairs++
            if ($script:case -eq 'repair-fail') { $global:LASTEXITCODE = 1 }
            return
        }
        'compose -p zhiye --env-file .env -f compose.zhiye.yml ps -q api' { return 'fake-id' }
        'inspect --format * fake-id' {
            $script:checks++
            $runtime = $script:expected
            if (($script:case -eq 'missing' -and !$script:repairs) -or $script:case -eq 'repair-fail' -or
                ($script:case -eq 'delayed' -and $script:checks -lt 3)) { $runtime = '{}' }
            if ($script:case -eq 'mismatch') { $runtime = $runtime.Replace('9475','9476') }
            if ($script:case -eq 'public') { $runtime = $runtime.Replace('127.0.0.1','0.0.0.0') }
            if ($script:case -eq 'inspect-fail') { $global:LASTEXITCODE = 1; return }
            return "$script:expected|$runtime|healthy"
        }
        default { throw "unexpected Docker invocation $line" }
    }
}

function Assert-ZhiyeCase($Name, $Success, $Repairs, $Checks, $Started = $false) {
    $script:case = $Name
    $script:started = $false
    $script:checks = $script:repairs = 0
    $script:calls = @()
    $env:FINRAG_MODEL = $env:DEEPSEEK_API_KEY = $env:DEEPSEEK_BASE_URL = 'inherited'
    $ok = $true
    $reason = ''
    try { Start-ZhiyeSite } catch { $ok = $false; $reason = $_.Exception.Message }
    if ($ok -ne $Success -or $script:repairs -ne $Repairs -or $script:checks -ne $Checks -or
        $script:started -ne $Started -or $reason -like 'unexpected*') {
        throw "Failed $Name ($ok / $script:repairs / $script:checks / $script:started) $reason"
    }
    if ($Name -eq 'context-fail' -and ($reason -like '*DOCKER_HOST*' -or $script:calls.Count -ne 1)) {
        throw "Unexpected context diagnosis: $reason"
    }
    if ($Name -eq 'bad-hash' -and $reason -notlike '*1_Pooling/config.json*') { throw "Hash check: $reason" }
    if ($Name -eq 'partial' -and $reason -notlike '*model.safetensors*') { throw "File check: $reason" }
    if ($Name -eq 'missing-env') {
        if ($script:calls.Count) { throw 'Docker invoked without project configuration' }
    } elseif ($env:DEEPSEEK_API_KEY -or $env:DEEPSEEK_BASE_URL -or $env:FINRAG_MODEL) { throw 'model override' }
}
Assert-ZhiyeCase missing-env $false 0 0
New-Item -ItemType File -Path '.env' | Out-Null
foreach ($folder in 'partial','custom','.models/bge-small-zh-v1.5') {
    New-Item -ItemType Directory -Path "$folder/1_Pooling" -Force | Out-Null
    $manifest = Get-Content "$PSScriptRoot/../tools/bge.json" -Raw | ConvertFrom-Json
    foreach ($name in $manifest.files.PSObject.Properties.Name) {
        if ($folder -eq 'partial' -and $name -eq 'model.safetensors') { continue }
        Set-Content -LiteralPath "$folder/$name" -Value 'fixture'
    }
}
foreach ($caseName in 'missing-folder','partial','bad-hash','bad-config') {
    Assert-ZhiyeCase $caseName $false 0 0
    if ($script:calls -match ' up ') { throw "startup attempted after failed check: $caseName" }
}
$CheckOnly = $true
Assert-ZhiyeCase healthy $true 0 0
if ($script:calls -match ' up ') { throw 'check started the site' }
$CheckOnly = $false
Assert-ZhiyeCase healthy $true 0 1
Assert-ZhiyeCase cold $true 0 1 $true
Assert-ZhiyeCase cold-fail $false 0 0 $true
Assert-ZhiyeCase windows $false 0 0
Assert-ZhiyeCase context-fail $false 0 0
Assert-ZhiyeCase remote $false 0 0
Assert-ZhiyeCase build-fail $false 0 0
Assert-ZhiyeCase missing $true 1 6
Assert-ZhiyeCase delayed $true 0 3
Assert-ZhiyeCase repair-fail $false 1 5
Assert-ZhiyeCase no-listener $false 1 10
Assert-ZhiyeCase mismatch $false 0 1
Assert-ZhiyeCase public $false 0 1
Assert-ZhiyeCase inspect-fail $false 0 1
Write-Output 'launcher scenarios passed'
