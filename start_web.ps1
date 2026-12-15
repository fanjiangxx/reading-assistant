[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()]
    [string]$Python
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

# -File starts in the OS directory. A running shell owns its own location.
$base = $ExecutionContext.SessionState.Path.CurrentFileSystemLocation.ProviderPath
if ($MyInvocation.ScriptLineNumber -eq 0 -and [IO.Path]::IsPathRooted($MyInvocation.InvocationName)) {
    if ([IO.Path]::GetFullPath($MyInvocation.InvocationName) -ne $PSCommandPath) {
        throw 'PowerShell selected a different script entry. Use a literal ExternalScript command.'
    }
    $base = [Environment]::CurrentDirectory
}

$windowsHost = [IO.Path]::DirectorySeparatorChar -eq '\'
if (-not $PSBoundParameters.ContainsKey('Python')) {
    $Python = if ($windowsHost) { '.venv\Scripts\python.exe' } else { '.venv/bin/python' }
    $base = $PSScriptRoot
}
$fullPath = [IO.Path]::GetFullPath([IO.Path]::Combine($base, $Python))
if (-not [IO.File]::Exists($fullPath) -or ($windowsHost -and [IO.Path]::GetExtension($fullPath) -ne '.exe')) {
    throw 'Specify an existing Python executable with -Python.'
}

# Invoke the verified command object. Resolving the string again can expand wildcards.
$name = [System.Management.Automation.WildcardPattern]::Escape($fullPath)
$commands = @(Get-Command -Name $name -CommandType Application)
if ($commands.Count -ne 1 -or $commands[0].Path -cne $fullPath) {
    throw 'Cannot resolve the exact Python executable.'
}
$interpreter = $commands[0]

Push-Location -LiteralPath $PSScriptRoot
try {
    & $interpreter (Join-Path $PSScriptRoot 'project_env.py')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    & $interpreter (Join-Path $PSScriptRoot 'main.py')
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
