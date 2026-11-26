[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int]$Port = 8000,
    [ValidateSet('127.0.0.1', '0.0.0.0', '::1', '::')][string]$BindHost = '127.0.0.1',
    [switch]$CheckOnly,
    [switch]$Bootstrap,
    [switch]$EnableMemory,
    [switch]$EnableRateLimit,
    [switch]$EnableMcp,
    [switch]$AdaptiveAgent,
    [switch]$EnableObservability,
    [switch]$AsyncIngest,
    [switch]$EnableMetrics,
    [switch]$EnableSupport,
    [switch]$StructureChunks
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$listener = $null
try {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Parse($BindHost), $Port)
    $listener.Start()
}
catch {
    Write-Error 'PORT_IN_USE: choose another -Port; existing processes were not stopped.'
    exit 1
}
finally {
    if ($null -ne $listener) { $listener.Stop() }
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error 'UV_MISSING: install uv, then run this script again.'
    exit 1
}

$previousMemory = [Environment]::GetEnvironmentVariable('MEMORY_ENABLED', 'Process')
$previousRateLimit = [Environment]::GetEnvironmentVariable('RATE_LIMIT_ENABLED', 'Process')
$previousMcp = [Environment]::GetEnvironmentVariable('MCP_READ_ENABLED', 'Process')
$previousPolicy = [Environment]::GetEnvironmentVariable('AGENT_POLICY', 'Process')
$previousObservability = [Environment]::GetEnvironmentVariable('OBSERVABILITY_ENABLED', 'Process')
$previousAsync = [Environment]::GetEnvironmentVariable('ASYNC_INGEST_ENABLED', 'Process')
$previousMetrics = [Environment]::GetEnvironmentVariable('METRICS_ENABLED', 'Process')
$previousSupport = [Environment]::GetEnvironmentVariable('SUPPORT_AGENT_ENABLED', 'Process')
$previousChunkStrategy = [Environment]::GetEnvironmentVariable('CHUNK_STRATEGY', 'Process')
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot '.env'))) {
    Write-Host 'ENV_FILE_MISSING: run uv run --locked python -m retrieval_graph.init_env and fill the reported fields. Process environment configuration is also supported.'
}
$previousTracing = [Environment]::GetEnvironmentVariable('LANGSMITH_TRACING', 'Process')
$exitCode = 1
Push-Location -LiteralPath $projectRoot
try {
    $env:LANGSMITH_TRACING = 'false'
    if ($EnableMemory) { $env:MEMORY_ENABLED = 'true' }
    if ($EnableRateLimit) { $env:RATE_LIMIT_ENABLED = 'true' }
    if ($EnableMcp) { $env:MCP_READ_ENABLED = 'true' }
    if ($AdaptiveAgent) { $env:AGENT_POLICY = 'adaptive' }
    if ($EnableObservability) { $env:OBSERVABILITY_ENABLED = 'true' }
    if ($AsyncIngest) { $env:ASYNC_INGEST_ENABLED = 'true' }
    if ($EnableMetrics) { $env:METRICS_ENABLED = 'true' }
    if ($EnableSupport) { $env:SUPPORT_AGENT_ENABLED = 'true' }
    if ($StructureChunks) { $env:CHUNK_STRATEGY = 'structure' }
    $runOptions = @('run', '--locked')
    if ($EnableObservability -or $env:OBSERVABILITY_ENABLED -eq 'true') { $runOptions += @('--extra', 'observability') }
    if ($Bootstrap -and -not $CheckOnly) {
        & uv @runOptions python -m retrieval_graph.bootstrap
        if ($LASTEXITCODE -ne 0) { throw 'BOOTSTRAP_FAILED: check the redacted report above.' }
    }
    & uv @runOptions python -m retrieval_graph.delivery --host $BindHost --port $Port
    if ($LASTEXITCODE -ne 0) {
        throw 'PREFLIGHT_FAILED: fill the reported fields in local .env, or run -Bootstrap after configuring the dedicated project database. No model call was made.'
    }
    if ($CheckOnly) { $exitCode = 0 }
    else {
        $displayHost = if ($BindHost -in @('0.0.0.0', '127.0.0.1')) { '127.0.0.1' } else { '[::1]' }
        Write-Host "TraceMind API: http://${displayHost}:$Port/docs (single worker). Start web separately: npm --prefix frontend run dev (port 5173). Press Ctrl+C to stop API."
        & uv @runOptions uvicorn retrieval_graph.api.app:app --host $BindHost --port $Port --workers 1
        $exitCode = $LASTEXITCODE
    }
}
catch {
    Write-Error $_.Exception.Message -ErrorAction Continue
}
finally {
    [Environment]::SetEnvironmentVariable('CHUNK_STRATEGY', $previousChunkStrategy, 'Process')
    [Environment]::SetEnvironmentVariable('SUPPORT_AGENT_ENABLED', $previousSupport, 'Process')
    [Environment]::SetEnvironmentVariable('METRICS_ENABLED', $previousMetrics, 'Process')
    [Environment]::SetEnvironmentVariable('ASYNC_INGEST_ENABLED', $previousAsync, 'Process')
    [Environment]::SetEnvironmentVariable('AGENT_POLICY', $previousPolicy, 'Process')
    [Environment]::SetEnvironmentVariable('OBSERVABILITY_ENABLED', $previousObservability, 'Process')
    [Environment]::SetEnvironmentVariable('MEMORY_ENABLED', $previousMemory, 'Process')
    [Environment]::SetEnvironmentVariable('RATE_LIMIT_ENABLED', $previousRateLimit, 'Process')
    [Environment]::SetEnvironmentVariable('MCP_READ_ENABLED', $previousMcp, 'Process')
    [Environment]::SetEnvironmentVariable('LANGSMITH_TRACING', $previousTracing, 'Process')
    Pop-Location
}
exit $exitCode
