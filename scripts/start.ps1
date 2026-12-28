<#
.SYNOPSIS
Starts everything: Postgres, the CRM API, the voice gateway, the worker and the web app.

.DESCRIPTION
Ctrl+C stops what this script started, child processes included. Postgres stays up.
Logs are in services\backend\var\logs.

.PARAMETER Build
Build the web app again, even if a build exists.

.PARAMETER DryRun
Check everything and start nothing.
#>
[CmdletBinding()]
param(
    [int]$ApiPort = 8100,
    [int]$GatewayPort = 8090,
    [int]$WebPort = 3100,
    [switch]$Build,
    [switch]$DryRun
)

# "Continue": with "Stop", PowerShell 5.1 treats anything a program writes to stderr as an error.
$ErrorActionPreference = 'Continue'

$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'services\backend'
$web = Join-Path $root 'apps\web'
$compose = Join-Path $root 'docker-compose.yml'
$logs = Join-Path $backend 'var\logs'
$envFile = Join-Path $backend '.env'
$next = 'node_modules\next\dist\bin\next'

function Get-Setting([string]$Name) {
    # As the backend reads it: the environment first, then services\backend\.env.
    $value = [Environment]::GetEnvironmentVariable($Name, 'Process')
    if ($null -ne $value) { return $value.Trim() }
    if (-not (Test-Path -LiteralPath $envFile)) { return '' }
    $found = ''
    foreach ($line in Get-Content -LiteralPath $envFile -Encoding UTF8) {
        if ($line -match "^\s*(export\s+)?$Name\s*=(.*)$") {
            $found = ($Matches[2] -replace '\s+#.*$', '').Trim().Trim('"', "'")
        }
    }
    return $found
}

function Find-Program([string]$Name, [string]$Help) {
    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $command) { throw "$Name was not found. $Help" }
    return $command.Source
}

function Find-Docker {
    $command = Get-Command docker -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $command) { return $command.Source }
    $bin = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin'
    $exe = Join-Path $bin 'docker.exe'
    if (-not (Test-Path -LiteralPath $exe)) {
        throw 'Docker was not found. Install Docker Desktop, then run this again.'
    }
    # Docker looks for its helpers on the PATH.
    $env:PATH = "$bin;$env:PATH"
    return $exe
}

function Test-Listening([int]$Port) {
    $found = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    return $null -ne $found
}

function Assert-PortsFree([int[]]$Ports) {
    $taken = @()
    foreach ($port in $Ports) {
        $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($null -ne $listener) {
            $owner = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
            $taken += "Port $port is taken by $($owner.ProcessName) (process $($listener.OwningProcess))."
        }
    }
    if ($taken.Count -gt 0) {
        throw (($taken -join "`n") + "`nStop that program, or choose other ports. Nothing was started.")
    }
}

function Stop-Tree($Process) {
    # Twice, in case a child was being started while the first pass looked.
    foreach ($pass in 1..2) {
        $all = @(Get-CimInstance Win32_Process)
        $since = $Process.StartTime.AddSeconds(-1)
        $ids = @($Process.Id)
        for ($i = 0; $i -lt $ids.Count; $i++) {
            $ids += @($all | Where-Object {
                    $_.ParentProcessId -eq $ids[$i] -and $_.CreationDate -ge $since -and
                    $ids -notcontains $_.ProcessId
                } | ForEach-Object { [int]$_.ProcessId })
        }
        # Children first. The first id is ours while we hold its handle, so it cannot be reused.
        [array]::Reverse($ids)
        foreach ($id in $ids) {
            if ($id -eq $Process.Id -and $Process.HasExited) { continue }
            Stop-Process -Id $id -Force -Confirm:$false -ErrorAction SilentlyContinue
        }
    }
}

$names = 'PATH', 'OUTBOUND_MODE', 'BROWSER_CALL_URL', 'WEB_ORIGINS', 'API_URL', 'PYTHONUNBUFFERED'
$before = @{}
foreach ($name in $names) { $before[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
$started = @()
$exitCode = 0

try {
    $ports = @($ApiPort, $GatewayPort, $WebPort)
    if (($ports | Sort-Object -Unique).Count -ne 3) { throw 'The three ports must differ.' }

    $docker = Find-Docker
    & $docker info --format '{{.ServerVersion}}' *> $null
    if ($LASTEXITCODE -ne 0) {
        $desktop = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\Docker Desktop.exe'
        throw ("Docker is not running. Start Docker Desktop ($desktop, or from the Start menu), " +
            'wait until it says it is running, then run this again.')
    }
    & $docker compose -f $compose config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose cannot read $compose." }

    $uv = Find-Program 'uv' 'Install it from https://docs.astral.sh/uv/.'
    $node = Find-Program 'node' 'Install Node.js.'
    if (-not (Test-Path -LiteralPath (Join-Path $web $next))) {
        throw "The web app's packages are not installed. Run 'pnpm install' in $web."
    }
    if (-not (Test-Path -LiteralPath $envFile)) {
        throw "There is no $envFile. Copy .env.example to .env and fill it in."
    }
    foreach ($name in 'DATABASE_URL', 'DATABASE_OWNER_URL', 'OPENAI_API_KEY') {
        if (-not (Get-Setting $name)) { throw "$name is not set in $envFile." }
    }
    $mode = Get-Setting 'OUTBOUND_MODE'
    if (-not $mode) { $mode = 'off' }
    if (@('off', 'dev', 'test', 'live') -cnotcontains $mode) {
        throw 'OUTBOUND_MODE must be off, dev, test or live.'
    }
    Assert-PortsFree $ports

    $buildNeeded = $Build -or -not (Test-Path -LiteralPath (Join-Path $web '.next\BUILD_ID'))
    if (-not $buildNeeded) {
        # The API's address is fixed into the web app when it is built.
        $manifest = Join-Path $web '.next\routes-manifest.json'
        if (-not (Select-String -LiteralPath $manifest -SimpleMatch ":$ApiPort/api/" -Quiet)) {
            Write-Warning "The web build does not forward /api to port $ApiPort. Run with -Build."
        }
    }

    # One mode for all three servers.
    $env:OUTBOUND_MODE = $mode
    $env:BROWSER_CALL_URL = "ws://localhost:$GatewayPort/ws/browser"
    if ($WebPort -ne 3100) { $env:WEB_ORIGINS = "http://localhost:$WebPort" }
    $env:API_URL = "http://127.0.0.1:$ApiPort"
    $env:PYTHONUNBUFFERED = '1'

    $services = @(
        @{ Name = 'api'; Exe = $uv; Dir = $backend; Port = $ApiPort
            Args = "run --no-sync uvicorn app.api.main:app --host 127.0.0.1 --port $ApiPort" }
        @{ Name = 'gateway'; Exe = $uv; Dir = $backend; Port = $GatewayPort
            Args = "run --no-sync uvicorn app.gateway:app --host 127.0.0.1 --port $GatewayPort" }
        @{ Name = 'worker'; Exe = $uv; Dir = $backend; Port = 0
            Args = 'run --no-sync python -m app.worker' }
        @{ Name = 'web'; Exe = $node; Dir = $web; Port = $WebPort
            Args = "$next start -H 127.0.0.1 -p $WebPort" }
    )

    Write-Host "Checks passed. Callbacks (OUTBOUND_MODE): $mode."
    if ($DryRun) {
        Write-Host 'Dry run: nothing was started. A real run would:'
        Write-Host '  start Postgres and migrate the database'
        if ($buildNeeded) { Write-Host '  build the web app' }
        foreach ($service in $services) {
            Write-Host "  run $($service.Name): $(Split-Path -Leaf $service.Exe) $($service.Args)"
        }
    }
    else {
        Write-Host 'Starting Postgres...'
        & $docker compose -f $compose up -d --wait postgres
        if ($LASTEXITCODE -ne 0) { throw 'Postgres did not start.' }

        Write-Host 'Migrating the database...'
        Push-Location -LiteralPath $backend
        try { & $uv run alembic upgrade head; $migrated = $LASTEXITCODE }
        finally { Pop-Location }
        if ($migrated -ne 0) { throw 'The database migration failed.' }

        if ($buildNeeded) {
            Write-Host 'Building the web app...'
            Push-Location -LiteralPath $web
            try { & $node $next build; $built = $LASTEXITCODE }
            finally { Pop-Location }
            if ($built -ne 0) { throw 'The web app did not build.' }
        }

        # Again: the steps above take a while.
        Assert-PortsFree $ports
        New-Item -ItemType Directory -Force -Path $logs | Out-Null
        foreach ($service in $services) {
            $process = Start-Process -FilePath $service.Exe -ArgumentList $service.Args `
                -WorkingDirectory $service.Dir -NoNewWindow -PassThru -ErrorAction Stop `
                -RedirectStandardOutput (Join-Path $logs "$($service.Name).log") `
                -RedirectStandardError (Join-Path $logs "$($service.Name).err.log")
            $null = $process.Handle
            $service.Process = $process
            $started += $process
        }

        $ready = $false
        $deadline = (Get-Date).AddSeconds(120)
        while ($true) {
            foreach ($service in $services) {
                if ($service.Process.HasExited) {
                    # Not the log's text, which could hold something private.
                    throw "The $($service.Name) stopped. See $logs\$($service.Name).err.log"
                }
            }
            if (-not $ready) {
                $waiting = @($services | Where-Object { $_.Port -and -not (Test-Listening $_.Port) })
                if ($waiting.Count -eq 0) {
                    $ready = $true
                    Write-Host ''
                    Write-Host "The CRM is at http://localhost:$WebPort"
                    Write-Host "Logs: $logs"
                    Write-Host 'Press Ctrl+C to stop.'
                }
                elseif ((Get-Date) -gt $deadline) {
                    $late = ($waiting | ForEach-Object { $_.Name }) -join ', '
                    throw "Not ready after two minutes: $late. See $logs"
                }
            }
            Start-Sleep -Seconds 1
        }
    }
}
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    $exitCode = 1
}
finally {
    if ($started.Count -gt 0) {
        Write-Host 'Stopping...'
        foreach ($process in $started) { Stop-Tree $process }
        Write-Host 'Stopped.'
    }
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $before[$name], 'Process')
    }
}
exit $exitCode
