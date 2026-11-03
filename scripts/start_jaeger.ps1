[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$BinaryPath,
    [ValidateRange(1, 65535)][int]$OtlpPort = 4318,
    [ValidateRange(1, 65535)][int]$UiPort = 16686,
    [ValidateRange(1, 65535)][int]$HealthPort = 13133
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$binary = (Resolve-Path -LiteralPath $BinaryPath).Path
if (@($OtlpPort, $UiPort, $HealthPort | Select-Object -Unique).Count -ne 3) {
    throw 'Choose three distinct ports.'
}
foreach ($port in @($OtlpPort, $UiPort, $HealthPort)) {
    $probe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
    try { $probe.Start() }
    catch { throw "PORT_IN_USE: $port. Existing processes were not stopped." }
    finally { $probe.Stop() }
}
$template = Join-Path $projectRoot 'deploy/observability/jaeger.yaml'
$configuration = [System.IO.File]::ReadAllText($template)
$configuration = $configuration.Replace('0.0.0.0:4318', "127.0.0.1:$OtlpPort")
$configuration = $configuration.Replace('0.0.0.0:16686', "127.0.0.1:$UiPort")
$configuration = $configuration.Replace('0.0.0.0:13133', "127.0.0.1:$HealthPort")
$folder = Join-Path $projectRoot 'private-evidence/observability-local'
[System.IO.Directory]::CreateDirectory($folder) | Out-Null
$configPath = Join-Path $folder ("jaeger-" + [guid]::NewGuid().ToString('N') + '.yaml')
[System.IO.File]::WriteAllText($configPath, $configuration, [System.Text.UTF8Encoding]::new($false))
Write-Host "Jaeger: http://127.0.0.1:$UiPort/ ; OTLP: http://127.0.0.1:$OtlpPort/v1/traces"
Write-Host 'Demo memory storage; stop with Ctrl+C. Only loopback listeners are configured.'
& $binary --config $configPath
exit $LASTEXITCODE
