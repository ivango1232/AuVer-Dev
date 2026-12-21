param([Parameter(Mandatory = $true)][guid]$DatasetId)

$ErrorActionPreference = 'Stop'
$versions = "http://127.0.0.1:8001/api/datasets/$DatasetId/versions"

function Get-AuVerHybridHistory {
    $history = Invoke-RestMethod -Uri "${versions}?view=history&page_size=10" -TimeoutSec 30
    if ($history.total -ne 7 -or $history.items.Count -ne 7) {
        throw 'Expected the seven-version Hybrid demonstration'
    }
    $depths = @(0, 1, 2, 3, 4, 0, 1)
    foreach ($v in $history.items) {
        $n = [int]$v.version_number
        $depth = $depths[$n - 1]
        $storage = if ($depth -eq 0) { 'snapshot' } else { 'delta' }
        $records = if ($depth -eq 0) { 1000 } else { 1 }
        $check = Invoke-RestMethod -Uri "$versions/$($v.id)/verify" -TimeoutSec 30
        if ($v.versioning_method -ne 'hybrid' -or $v.storage_method -ne $storage -or
            $v.stored_records -ne $records -or $v.chain_length -ne $depth -or
            $v.row_count -ne 1000 -or $check.actual_row_count -ne 1000 -or
            $check.status -ne 'verified' -or $check.computed_checksum_sha256 -ne $v.checksum_sha256) {
            throw "Unexpected metadata or integrity result for v$n"
        }
        "v$n $($v.id) $storage depth=$depth records=$records rows=$($check.actual_row_count) $($check.computed_checksum_sha256)"
    }
}

$before = Get-AuVerHybridHistory
docker compose restart
if ($LASTEXITCODE -ne 0) { throw 'Compose restart failed' }
docker compose up -d --wait --wait-timeout 180
if ($LASTEXITCODE -ne 0) { throw 'Health checks failed' }
$after = Get-AuVerHybridHistory
if (($before -join '|') -ne ($after -join '|')) { throw 'Hybrid history changed after restart' }
$after
Write-Output 'PASS all seven Hybrid versions before and after Compose restart'
