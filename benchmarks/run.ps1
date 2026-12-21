param([switch]$ReportOnly, [switch]$SeparateResults)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$output = Join-Path $PSScriptRoot 'results'
$oldTarget = $env:AUVER_RESULTS
Push-Location $root

function Assert-AuVerSuccess([string]$Step) {
    if ($LASTEXITCODE -ne 0) { throw "$Step failed ($LASTEXITCODE)" }
}

try {
    if (-not (Test-Path -LiteralPath $python)) {
        python -m venv (Join-Path $PSScriptRoot '.venv')
        Assert-AuVerSuccess 'Creating the Python environment'
    }
    & $python -m pip install --disable-pip-version-check -r (Join-Path $PSScriptRoot 'requirements.txt')
    Assert-AuVerSuccess 'Installing Matplotlib'
    $work = $output
    if ($SeparateResults -or -not $ReportOnly) {
        $work = Join-Path $PSScriptRoot ('.work-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $work | Out-Null
        Write-Host "Intermediate results: $work"
    }
    if ($ReportOnly -and $SeparateResults) {
        foreach ($file in 'raw_results.csv','environment.json') {
            Copy-Item -LiteralPath (Join-Path $output $file) -Destination $work
        }
    }
    if (-not $ReportOnly) {
        docker compose up -d --wait --wait-timeout 180
        Assert-AuVerSuccess 'Starting AuVer'
        docker compose run --rm --no-deps -T -v "${PSScriptRoot}:/bench:ro" -v "${work}:/bench/results" `
            -e PYTHONPATH=/app:/database:/bench backend python /bench/run_benchmark.py
        Assert-AuVerSuccess 'Benchmark'
    }
    $env:AUVER_RESULTS = $work
    $path = Join-Path $work 'environment.json'
    $info = Get-Content -Raw -Encoding utf8 -LiteralPath $path | ConvertFrom-Json
    if (-not $info.host) {
        foreach ($field in 'started_utc', 'finished_utc') {
            if ($info.$field -is [datetime]) {
                $info.$field = $info.$field.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.ffffff+00:00")
            }
        }
        $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
        $system = Get-CimInstance Win32_ComputerSystem
        $os = Get-CimInstance Win32_OperatingSystem
        $hostInfo = [ordered]@{
            os = $os.Caption
            cpu = $cpu.Name
            cores = $cpu.NumberOfCores
            threads = $cpu.NumberOfLogicalProcessors
            ram_bytes = $system.TotalPhysicalMemory
            docker_engine = (docker version --format '{{.Server.Version}}')
            docker_compose = (docker compose version --short)
            docker_os = (docker info --format '{{.OperatingSystem}}')
            docker_ram_bytes = [long](docker info --format '{{.MemTotal}}')
            docker_cpus = [int](docker info --format '{{.NCPU}}')
            python_analysis = (& $python -c 'import platform; print(platform.python_version())')
            matplotlib = (& $python -c 'import matplotlib; print(matplotlib.__version__)')
        }
        $info | Add-Member -NotePropertyName host -NotePropertyValue $hostInfo
        [IO.File]::WriteAllText($path, ($info | ConvertTo-Json -Depth 10) + "`n", [Text.UTF8Encoding]::new($false))
    }
    & $python -X utf8 benchmarks/analyze_results.py
    Assert-AuVerSuccess 'Validating results'
    & $python -X utf8 benchmarks/generate_charts.py
    Assert-AuVerSuccess 'Generating charts'
    if ($SeparateResults) {
        $output = $work
    } elseif (-not $ReportOnly) {
        New-Item -ItemType Directory -Force -Path (Join-Path $output 'charts') | Out-Null
        foreach ($file in 'raw_results.csv','summary.csv','environment.json','verification.txt') {
            Copy-Item -LiteralPath (Join-Path $work $file) -Destination $output -Force
        }
        Copy-Item -Path (Join-Path $work 'charts\*.png') -Destination (Join-Path $output 'charts') -Force
    }
    Write-Host "Results: $output"
} finally {
    $env:AUVER_RESULTS = $oldTarget
    Pop-Location
}
