CREATE FUNCTION public.auver_verify_snapshot(p_dataset uuid, p_version uuid)
RETURNS TABLE (
    version_id uuid,
    version_number bigint,
    storage_method text,
    stored_checksum_sha256 text,
    computed_checksum_sha256 text,
    expected_row_count bigint,
    actual_row_count bigint,
    checksum_matches boolean,
    row_count_matches boolean,
    status text,
    checked_at timestamptz
)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT v.id, v.version_number, v.storage_method,
           v.checksum_sha256, digest.checksum_sha256,
           v.row_count, digest.row_count,
           v.checksum_sha256 = digest.checksum_sha256,
           v.row_count = digest.row_count,
           CASE
               WHEN digest.checksum_sha256 IS NULL OR digest.row_count IS NULL THEN 'unavailable'
               WHEN v.checksum_sha256 = digest.checksum_sha256 AND v.row_count = digest.row_count
                   THEN 'verified'
               ELSE 'mismatch'
           END,
           statement_timestamp()
    FROM public.versions v
    LEFT JOIN LATERAL public.auver_snapshot_digest(v.dataset_id, v.id) digest
        ON v.storage_method = 'snapshot'
    WHERE v.dataset_id = p_dataset AND v.id = p_version AND v.sealed_at IS NOT NULL
$$;

REVOKE ALL ON FUNCTION public.auver_verify_snapshot(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_verify_snapshot(uuid, uuid) TO auver_app;
