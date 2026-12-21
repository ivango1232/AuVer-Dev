ALTER TABLE public.versions
    ADD COLUMN is_hybrid boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT versions_physical_storage CHECK (storage_method IN ('snapshot','delta'));

CREATE TRIGGER versions_immutable_method BEFORE UPDATE ON public.versions
FOR EACH ROW WHEN (OLD.is_hybrid IS DISTINCT FROM NEW.is_hybrid)
EXECUTE FUNCTION public.auver_reject_mutation();

CREATE INDEX versions_snapshot_base_idx ON public.versions(dataset_id, version_number DESC)
WHERE sealed_at IS NOT NULL AND storage_method = 'snapshot';

-- Version numbers are consecutive and the first version is always a physical Snapshot.
CREATE VIEW public.auver_version_metadata WITH (security_invoker = true) AS
SELECT v.id, v.dataset_id, v.version_number, v.parent_version_id, v.message, v.created_at,
       v.sealed_at, v.storage_method, v.row_count, v.checksum_sha256,
       CASE WHEN v.is_hybrid THEN 'hybrid' ELSE v.storage_method END AS versioning_method,
       v.version_number - (
           SELECT b.version_number FROM public.versions b
           WHERE b.dataset_id = v.dataset_id AND b.version_number <= v.version_number
             AND b.sealed_at IS NOT NULL AND b.storage_method = 'snapshot'
           ORDER BY b.version_number DESC LIMIT 1
       ) AS chain_length,
       CASE WHEN v.storage_method = 'snapshot' THEN v.row_count
            ELSE (stats.delta_stats->>'records')::bigint END AS stored_records,
       stats.delta_stats
FROM public.versions v
LEFT JOIN LATERAL (
    SELECT public.auver_delta_stats(v.id) AS delta_stats
    WHERE v.storage_method = 'delta' OFFSET 0
) stats ON true
WHERE v.sealed_at IS NOT NULL;

GRANT SELECT ON public.auver_version_metadata TO auver_app;

CREATE FUNCTION public.auver_create_version(p_dataset uuid, p_message text, p_method text, p_hybrid boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    previous public.versions;
    saved public.versions;
    working record;
    copied record;
    note text := btrim(p_message, E' \t\r\n');
BEGIN
    IF note IS NULL OR char_length(note) NOT BETWEEN 1 AND 500 OR note !~ '[^[:space:]]' THEN
        RAISE EXCEPTION 'Invalid version message' USING ERRCODE = '22023';
    END IF;
    IF p_method IS NULL OR p_method NOT IN ('snapshot','delta') THEN
        RAISE EXCEPTION 'Unsupported storage method' USING ERRCODE = '22023';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p_dataset::text, 0));
    PERFORM 1 FROM public.datasets WHERE id = p_dataset FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown dataset' USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO previous FROM public.versions
    WHERE dataset_id = p_dataset AND sealed_at IS NOT NULL
    ORDER BY version_number DESC LIMIT 1;

    IF p_method = 'delta' AND previous.id IS NULL THEN
        RAISE EXCEPTION 'First version must be Snapshot' USING ERRCODE = '55000';
    END IF;
    IF p_method = 'delta' AND NOT EXISTS (
        SELECT FROM public.auver_verify_snapshot(p_dataset, previous.id) WHERE status = 'verified'
    ) THEN
        RAISE EXCEPTION 'Invalid base version' USING ERRCODE = '23514';
    END IF;
    SELECT * INTO STRICT working FROM public.auver_snapshot_digest(p_dataset);
    IF previous.checksum_sha256 = working.checksum_sha256 AND NOT EXISTS (
        SELECT FROM public.auver_changes(p_dataset, previous.id)
    ) THEN
        RETURN NULL;
    END IF;

    INSERT INTO public.versions(dataset_id, version_number, parent_version_id, message,
                                storage_method, row_count, checksum_sha256, is_hybrid)
    VALUES (p_dataset, coalesce(previous.version_number, 0) + 1, previous.id, note,
            p_method, working.row_count, working.checksum_sha256, p_hybrid)
    RETURNING * INTO saved;

    IF p_method = 'snapshot' THEN
        INSERT INTO public.version_rows(dataset_id, version_id, row_id, row_position, data)
        SELECT dataset_id, saved.id, row_id, row_position, data
        FROM public.dataset_rows WHERE dataset_id = p_dataset ORDER BY row_position;

        SELECT * INTO STRICT copied FROM public.auver_snapshot_digest(p_dataset, saved.id);
        IF (copied.row_count, copied.checksum_sha256)
            IS DISTINCT FROM (saved.row_count, saved.checksum_sha256) THEN
            RAISE EXCEPTION 'Snapshot content mismatch' USING ERRCODE = '23514';
        END IF;
    ELSE
        INSERT INTO public.version_deltas(dataset_id, version_id, row_id, operation, row_position, data)
        SELECT p_dataset, saved.id, c.* FROM public.auver_changes(p_dataset, previous.id) c;
    END IF;

    UPDATE public.versions SET sealed_at = clock_timestamp() WHERE id = saved.id;
    INSERT INTO public.audit_log(dataset_id, version_id, action, details)
    VALUES (p_dataset, saved.id, 'version_created', jsonb_build_object(
        'version_number', saved.version_number, 'storage_method', saved.storage_method,
        'row_count', saved.row_count, 'checksum_sha256', saved.checksum_sha256,
        'message', saved.message) || CASE WHEN saved.is_hybrid
            THEN jsonb_build_object('versioning_method', 'hybrid') ELSE '{}'::jsonb END);
    RETURN saved.id;
END
$$;

REVOKE ALL ON FUNCTION public.auver_create_version(uuid,text,text,boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_create_version(uuid,text,text,boolean) TO auver_app;

-- Keep the existing SQL API, including calls from auver_create_snapshot.
CREATE OR REPLACE FUNCTION public.auver_create_version(p_dataset uuid, p_message text, p_method text)
RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT public.auver_create_version(p_dataset, p_message, p_method, false)
$$;
