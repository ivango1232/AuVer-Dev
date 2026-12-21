CREATE FUNCTION public.auver_canonical_json(val jsonb)
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    CASE jsonb_typeof(val)
        WHEN 'number' THEN
            RETURN trim_scale((val #>> '{}')::numeric)::text;
        WHEN 'array' THEN
            RETURN (SELECT '[' || coalesce(string_agg(public.auver_canonical_json(item),
                       ',' ORDER BY ord), '') || ']'
                    FROM jsonb_array_elements(val) WITH ORDINALITY AS a(item, ord));
        WHEN 'object' THEN
            RETURN (SELECT '{' || coalesce(string_agg(to_jsonb(k)::text || ':' ||
                       public.auver_canonical_json(v), ',' ORDER BY k COLLATE "C"), '') || '}'
                    FROM jsonb_each(val) AS o(k,v));
        ELSE
            RETURN val::text;
    END CASE;
END
$$;

CREATE FUNCTION public.auver_snapshot_digest(p_dataset uuid, p_version uuid DEFAULT NULL)
RETURNS TABLE (row_count bigint, checksum_sha256 text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp
AS $$
    SELECT a.n, encode(sha256(convert_to(
        '[' || public.auver_canonical_json(d.columns) || ',[' || coalesce(a.items, '') || ']]',
        'UTF8')), 'hex')
    FROM public.datasets d
    CROSS JOIN (
        SELECT count(*) AS n,
               string_agg(public.auver_canonical_json(r.data), ',' ORDER BY r.row_position) AS items
        FROM (
            SELECT row_position, data FROM public.dataset_rows
            WHERE p_version IS NULL AND dataset_id = p_dataset
            UNION ALL
            SELECT row_position, data FROM public.version_rows
            WHERE version_id = p_version AND dataset_id = p_dataset
        ) r
    ) a
    WHERE d.id = p_dataset AND (p_version IS NULL OR EXISTS (
        SELECT FROM public.versions WHERE id = p_version AND dataset_id = p_dataset
        AND storage_method = 'snapshot'
    ))
$$;

CREATE FUNCTION public.auver_create_snapshot(p_dataset uuid, p_message text)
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
        RAISE EXCEPTION 'Invalid snapshot message' USING ERRCODE = '22023';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p_dataset::text, 0));
    PERFORM 1 FROM public.datasets WHERE id = p_dataset FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown dataset' USING ERRCODE = 'P0002';
    END IF;

    SELECT * INTO previous FROM public.versions
    WHERE dataset_id = p_dataset AND sealed_at IS NOT NULL
    ORDER BY version_number DESC LIMIT 1;

    SELECT * INTO STRICT working FROM public.auver_snapshot_digest(p_dataset);
    IF previous.checksum_sha256 = working.checksum_sha256 THEN
        RETURN NULL;
    END IF;

    INSERT INTO public.versions(dataset_id, version_number, parent_version_id, message,
                                storage_method, row_count, checksum_sha256)
    VALUES (p_dataset, coalesce(previous.version_number, 0) + 1, previous.id, note,
            'snapshot', working.row_count, working.checksum_sha256)
    RETURNING * INTO saved;

    INSERT INTO public.version_rows(dataset_id, version_id, row_id, row_position, data)
    SELECT dataset_id, saved.id, row_id, row_position, data
    FROM public.dataset_rows WHERE dataset_id = p_dataset ORDER BY row_position;

    SELECT * INTO STRICT copied FROM public.auver_snapshot_digest(p_dataset, saved.id);
    IF (copied.row_count, copied.checksum_sha256)
        IS DISTINCT FROM (saved.row_count, saved.checksum_sha256) THEN
        RAISE EXCEPTION 'Snapshot content mismatch' USING ERRCODE = '23514';
    END IF;

    UPDATE public.versions SET sealed_at = clock_timestamp() WHERE id = saved.id;
    INSERT INTO public.audit_log(dataset_id, version_id, action, details)
    VALUES (p_dataset, saved.id, 'version_created', jsonb_build_object(
        'version_number', saved.version_number, 'storage_method', saved.storage_method,
        'row_count', saved.row_count, 'checksum_sha256', saved.checksum_sha256,
        'message', saved.message));
    RETURN saved.id;
END
$$;

REVOKE ALL ON FUNCTION public.auver_canonical_json(jsonb),
    public.auver_snapshot_digest(uuid, uuid), public.auver_create_snapshot(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_create_snapshot(uuid, text) TO auver_app;
GRANT SELECT ON public.versions, public.version_rows TO auver_app;
