CREATE FUNCTION public.auver_restore_snapshot(p_dataset uuid, p_version uuid, p_revision text DEFAULT NULL)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    saved public.versions;
    revision text;
    removed bigint;
    edited bigint;
    inserted bigint;
    restored record;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(p_dataset::text, 0));
    SELECT encode(sha256(uuid_send(id) || timestamptz_send(updated_at)), 'hex')
    INTO revision FROM public.datasets WHERE id = p_dataset FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown dataset' USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO STRICT saved FROM public.versions
    WHERE dataset_id = p_dataset AND id = p_version
      AND sealed_at IS NOT NULL AND storage_method = 'snapshot';

    IF p_revision IS NOT NULL AND p_revision <> revision THEN
        RAISE EXCEPTION 'Working table changed' USING ERRCODE = '40001';
    END IF;

    DELETE FROM public.dataset_rows w
    WHERE w.dataset_id = p_dataset AND NOT EXISTS (
        SELECT FROM public.version_rows h
        WHERE h.dataset_id = p_dataset AND h.version_id = p_version AND h.row_id = w.row_id
    );
    GET DIAGNOSTICS removed = ROW_COUNT;

    UPDATE public.dataset_rows w SET row_position = h.row_position, data = h.data
    FROM public.version_rows h
    WHERE h.version_id = p_version AND h.dataset_id = p_dataset
      AND w.dataset_id = p_dataset AND w.row_id = h.row_id
      AND (w.row_position, w.data) IS DISTINCT FROM (h.row_position, h.data);
    GET DIAGNOSTICS edited = ROW_COUNT;

    INSERT INTO public.dataset_rows(dataset_id, row_id, row_position, data)
    SELECT h.dataset_id, h.row_id, h.row_position, h.data
    FROM public.version_rows h
    WHERE h.dataset_id = p_dataset AND h.version_id = p_version AND NOT EXISTS (
        SELECT FROM public.dataset_rows w WHERE w.dataset_id = p_dataset AND w.row_id = h.row_id
    );
    GET DIAGNOSTICS inserted = ROW_COUNT;

    IF removed + edited + inserted = 0 THEN
        RETURN false;
    END IF;

    SELECT * INTO STRICT restored FROM public.auver_snapshot_digest(p_dataset);
    IF (restored.row_count, restored.checksum_sha256)
       IS DISTINCT FROM (saved.row_count, saved.checksum_sha256) THEN
        RAISE EXCEPTION 'Restored content mismatch' USING ERRCODE = '23514';
    END IF;

    INSERT INTO public.audit_log(dataset_id, version_id, action, details)
    VALUES (p_dataset, p_version, 'version_restored', jsonb_build_object(
        'version_number', saved.version_number, 'row_count', saved.row_count,
        'checksum_sha256', saved.checksum_sha256, 'inserted', inserted,
        'updated', edited, 'deleted', removed));
    RETURN true;
END
$$;

REVOKE ALL ON FUNCTION public.auver_restore_snapshot(uuid, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_restore_snapshot(uuid, uuid, text) TO auver_app;
