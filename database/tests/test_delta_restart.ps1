param([string]$DatabaseUser = 'auver')

$ErrorActionPreference = 'Stop'
$testDatabase = 'auver_delta_test_' + [guid]::NewGuid().ToString('N')

function Invoke-AuVerTestSql([string]$Query) {
    $result = $Query | docker compose exec -T db psql -X -qAt -v ON_ERROR_STOP=1 -U $DatabaseUser -d $testDatabase
    if ($LASTEXITCODE -ne 0) { throw 'Test SQL failed' }
    return $result
}

$check = @'
SELECT v.id, h.status, h.computed_checksum_sha256, h.actual_row_count,
       (SELECT count(*) FROM version_deltas WHERE version_id=v.id),
       (SELECT count(*) FROM version_rows),
       (SELECT count(*) FROM auver_version_rows(v.dataset_id,v.id))
FROM versions v CROSS JOIN LATERAL auver_verify_snapshot(v.dataset_id,v.id) h
WHERE v.version_number=2 AND v.storage_method='delta';
'@

docker compose exec -T db createdb -U $DatabaseUser $testDatabase
if ($LASTEXITCODE -ne 0) { throw 'Could not create temporary database' }
try {
    docker compose exec -T -e "PGDATABASE=$testDatabase" backend python /database/migrate.py
    if ($LASTEXITCODE -ne 0) { throw 'Migration failed' }
    Invoke-AuVerTestSql @'
SELECT auver_import('restart', '', '["code","city"]',
    jsonb_agg(jsonb_build_object('code', i::text, 'city', 'A') ORDER BY i),
    'restart.json','json') FROM generate_series(0,999) AS i;
SELECT auver_create_version(id, 'Full', 'snapshot') FROM datasets;
UPDATE dataset_rows SET data=jsonb_set(data,'{city}','"B"') WHERE row_position=0;
SELECT auver_create_version(id, 'One cell', 'delta') FROM datasets;
'@ | Out-Null
    $before = Invoke-AuVerTestSql $check
    $expected = '908572abfa13b0678dea7c9cc4af6fb88496738f9e3ea4f19d4a01180e11f65d'
    if ($before -notlike "*|verified|$expected|1000|1|1000|1000") { throw "Invalid state: $before" }
    Write-Output "Before restart: $before"
    docker compose restart
    if ($LASTEXITCODE -ne 0) { throw 'Compose restart failed' }
    docker compose up -d --wait --wait-timeout 180
    if ($LASTEXITCODE -ne 0) { throw 'Health checks failed' }
    $after = Invoke-AuVerTestSql $check
    Write-Output "After restart:  $after"
    if ($after -ne $before) { throw 'Version changed after restart' }
    Write-Output 'PASS Delta ID, SHA-256, 1 change and 1000 rows preserved after Compose restart'
} finally {
    docker compose exec -T db dropdb -U $DatabaseUser $testDatabase
    if ($LASTEXITCODE -ne 0) { throw "Could not remove temporary database $testDatabase" }
}
