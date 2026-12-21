ALTER TABLE public.versions ADD CONSTRAINT versions_first_snapshot
    CHECK (version_number > 1 OR storage_method = 'snapshot');

CREATE TABLE public.version_deltas (
    dataset_id uuid NOT NULL,
    version_id uuid NOT NULL,
    row_id uuid NOT NULL,
    operation text NOT NULL,
    row_position bigint CHECK (row_position >= 0),
    data jsonb CHECK (jsonb_typeof(data) = 'object'),
    PRIMARY KEY (version_id, row_id),
    UNIQUE (version_id, row_position),
    CONSTRAINT version_deltas_same_dataset_fk FOREIGN KEY (dataset_id, version_id)
        REFERENCES public.versions(dataset_id, id) ON DELETE RESTRICT,
    CONSTRAINT version_deltas_payload CHECK (
        (operation = 'insert' AND data IS NOT NULL AND row_position IS NOT NULL)
        OR (operation = 'delete' AND data IS NULL AND row_position IS NULL)
        OR (operation = 'update' AND data IS NOT NULL)
        OR (operation = 'move' AND data IS NULL AND row_position IS NOT NULL)
    )
);

CREATE FUNCTION public.auver_guard_delta()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    saved public.versions;
BEGIN
    SELECT * INTO saved FROM public.versions
    WHERE id = NEW.version_id AND dataset_id = NEW.dataset_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Invalid dataset or version' USING ERRCODE = '23503';
    END IF;
    IF saved.sealed_at IS NOT NULL THEN
        RAISE EXCEPTION 'Saved changes are immutable' USING ERRCODE = '55000';
    END IF;
    IF saved.storage_method <> 'delta' OR (NEW.data IS NOT NULL AND NOT
        public.auver_row_matches_columns(NEW.data,
            (SELECT columns FROM public.datasets WHERE id = NEW.dataset_id))) THEN
        RAISE EXCEPTION 'Invalid Delta version or row keys' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER version_deltas_guard_insert BEFORE INSERT ON public.version_deltas
FOR EACH ROW EXECUTE FUNCTION public.auver_guard_delta();

CREATE TRIGGER version_deltas_no_mutation BEFORE UPDATE OR DELETE OR TRUNCATE ON public.version_deltas
FOR EACH STATEMENT EXECUTE FUNCTION public.auver_reject_mutation();

CREATE FUNCTION public.auver_version_rows(p_dataset uuid, p_version uuid)
RETURNS TABLE(row_id uuid, row_position bigint, data jsonb)
LANGUAGE plpgsql STABLE STRICT SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    chain uuid[];
    base_method text;
    item record;
    last_position bigint;
BEGIN
    -- Every parent step strictly decreases the number. Stop at the nearest full copy.
    WITH RECURSIVE path AS (
        SELECT v.id, v.parent_version_id, v.version_number, v.storage_method
        FROM public.versions v WHERE v.dataset_id = p_dataset AND v.id = p_version
        UNION ALL
        SELECT v.id, v.parent_version_id, v.version_number, v.storage_method
        FROM path c JOIN public.versions v ON v.id = c.parent_version_id
        WHERE c.storage_method = 'delta' AND v.dataset_id = p_dataset
          AND v.version_number = c.version_number - 1 AND v.sealed_at IS NOT NULL
    )
    SELECT array_agg(id ORDER BY version_number),
           (array_agg(storage_method ORDER BY version_number))[1]
    INTO chain, base_method FROM path;
    IF base_method IS DISTINCT FROM 'snapshot' THEN
        RAISE EXCEPTION 'Invalid version chain or missing Snapshot' USING ERRCODE = '23514';
    END IF;
    IF cardinality(chain) = 1 THEN
        RETURN QUERY SELECT r.row_id, r.row_position, r.data FROM public.version_rows r
        WHERE r.dataset_id = p_dataset AND r.version_id = p_version ORDER BY r.row_position;
        RETURN;
    END IF;

    -- Fold the event stream per UUID. Moves inherit data and edits may inherit position.
    FOR item IN
        WITH events AS (
            SELECT r.row_id AS rid, r.row_position AS pos, r.data AS payload, 'insert' AS op, 1::bigint AS step
            FROM public.version_rows r WHERE r.dataset_id = p_dataset AND r.version_id = chain[1]
            UNION ALL
            SELECT d.row_id, d.row_position, d.data, d.operation, v.step
            FROM unnest(chain) WITH ORDINALITY AS v(id, step)
            JOIN public.version_deltas d ON d.version_id = v.id AND d.dataset_id = p_dataset
            WHERE v.step > 1
        ), checked AS (
            SELECT *, lag(op, 1, 'delete') OVER (PARTITION BY rid ORDER BY step) AS prev
            FROM events
        ), tips AS (
            SELECT DISTINCT ON (rid) rid, op,
                   bool_and((op = 'insert') = (prev = 'delete')) OVER (PARTITION BY rid) AS valid
            FROM checked ORDER BY rid, step DESC
        ), positions AS (
            SELECT DISTINCT ON (rid) rid, pos FROM events WHERE pos IS NOT NULL ORDER BY rid, step DESC
        ), contents AS (
            SELECT DISTINCT ON (rid) rid, payload FROM events WHERE payload IS NOT NULL ORDER BY rid, step DESC
        )
        SELECT rid, valid, op, pos, payload FROM tips
        LEFT JOIN positions USING (rid) LEFT JOIN contents USING (rid)
        WHERE NOT valid OR op <> 'delete' ORDER BY pos
    LOOP
        IF NOT item.valid OR item.pos IS NULL OR item.payload IS NULL OR item.pos = last_position THEN
            RAISE EXCEPTION 'Invalid change sequence or duplicate position' USING ERRCODE = '23514';
        END IF;
        last_position := item.pos;
        row_id := item.rid;
        row_position := item.pos;
        data := item.payload;
        RETURN NEXT;
    END LOOP;
END
$$;

CREATE FUNCTION public.auver_delta_stats(p_version uuid)
RETURNS jsonb LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, pg_temp
AS $$
    SELECT jsonb_build_object(
        'records', count(*),
        'added', count(*) FILTER (WHERE operation = 'insert'),
        'deleted', count(*) FILTER (WHERE operation = 'delete'),
        'updated', count(*) FILTER (WHERE operation = 'update'),
        'moved', count(*) FILTER (WHERE operation IN ('move','update') AND row_position IS NOT NULL))
    FROM public.version_deltas WHERE version_id = p_version
$$;

CREATE OR REPLACE FUNCTION public.auver_snapshot_digest(p_dataset uuid, p_version uuid DEFAULT NULL)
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
            SELECT row_position, data FROM public.auver_version_rows(p_dataset, p_version)
        ) r
    ) a
    WHERE d.id = p_dataset AND (p_version IS NULL OR EXISTS (
        SELECT FROM public.versions WHERE id = p_version AND dataset_id = p_dataset
        AND storage_method IN ('snapshot','delta')
    ))
$$;

CREATE OR REPLACE FUNCTION public.auver_verify_snapshot(p_dataset uuid, p_version uuid)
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
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RETURN QUERY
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
        ON v.storage_method IN ('snapshot','delta')
    WHERE v.dataset_id = p_dataset AND v.id = p_version AND v.sealed_at IS NOT NULL;
EXCEPTION WHEN check_violation THEN
    RETURN QUERY
    SELECT v.id, v.version_number, v.storage_method, v.checksum_sha256, NULL::text,
           v.row_count, NULL::bigint, NULL::boolean, NULL::boolean, 'unavailable'::text,
           statement_timestamp()
    FROM public.versions v
    WHERE v.dataset_id = p_dataset AND v.id = p_version AND v.sealed_at IS NOT NULL;
END
$$;

CREATE FUNCTION public.auver_changes(p_dataset uuid, p_parent uuid)
RETURNS TABLE(row_id uuid, operation text, row_position bigint, data jsonb)
LANGUAGE sql STABLE STRICT SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(w.row_id, h.row_id),
           CASE WHEN h.row_id IS NULL THEN 'insert'
                WHEN w.row_id IS NULL THEN 'delete'
                WHEN w.data <> h.data THEN 'update'
                ELSE 'move' END,
           CASE WHEN h.row_position IS DISTINCT FROM w.row_position THEN w.row_position END,
           CASE WHEN h.data IS DISTINCT FROM w.data THEN w.data END
    FROM public.auver_version_rows(p_dataset, p_parent) h
    FULL JOIN (SELECT * FROM public.dataset_rows WHERE dataset_id = p_dataset) w USING (row_id)
    WHERE (w.row_position, w.data) IS DISTINCT FROM (h.row_position, h.data)
$$;

CREATE FUNCTION public.auver_seal_delta()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    replayed record;
BEGIN
    SELECT * INTO STRICT replayed FROM public.auver_snapshot_digest(NEW.dataset_id, NEW.id);
    IF (replayed.row_count, replayed.checksum_sha256)
          IS DISTINCT FROM (NEW.row_count, NEW.checksum_sha256)
       OR NOT EXISTS (SELECT FROM public.version_deltas WHERE version_id = NEW.id) THEN
        RAISE EXCEPTION 'Empty Delta or content mismatch' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER versions_seal_delta BEFORE UPDATE ON public.versions
FOR EACH ROW WHEN (OLD.sealed_at IS NULL AND NEW.storage_method = 'delta')
EXECUTE FUNCTION public.auver_seal_delta();

CREATE FUNCTION public.auver_create_version(p_dataset uuid, p_message text, p_method text)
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
                                storage_method, row_count, checksum_sha256)
    VALUES (p_dataset, coalesce(previous.version_number, 0) + 1, previous.id, note,
            p_method, working.row_count, working.checksum_sha256)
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
        'message', saved.message));
    RETURN saved.id;
END
$$;

CREATE OR REPLACE FUNCTION public.auver_create_snapshot(p_dataset uuid, p_message text)
RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT public.auver_create_version(p_dataset, p_message, 'snapshot')
$$;

CREATE OR REPLACE FUNCTION public.auver_restore_snapshot(p_dataset uuid, p_version uuid, p_revision text DEFAULT NULL)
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
      AND sealed_at IS NOT NULL AND storage_method IN ('snapshot','delta');

    IF p_revision IS NOT NULL AND p_revision <> revision THEN
        RAISE EXCEPTION 'Working table changed' USING ERRCODE = '40001';
    END IF;

    WITH changes AS (
        MERGE INTO public.dataset_rows w
        USING public.auver_version_rows(p_dataset, p_version) h
        ON w.dataset_id = p_dataset AND w.row_id = h.row_id
        WHEN MATCHED AND (w.row_position, w.data) IS DISTINCT FROM (h.row_position, h.data)
            THEN UPDATE SET row_position = h.row_position, data = h.data
        WHEN NOT MATCHED BY TARGET THEN INSERT (dataset_id, row_id, row_position, data)
            VALUES (p_dataset, h.row_id, h.row_position, h.data)
        WHEN NOT MATCHED BY SOURCE AND w.dataset_id = p_dataset THEN DELETE
        RETURNING merge_action() AS action
    )
    SELECT count(*) FILTER (WHERE action = 'DELETE'), count(*) FILTER (WHERE action = 'UPDATE'),
           count(*) FILTER (WHERE action = 'INSERT')
    INTO removed, edited, inserted FROM changes;

    SELECT * INTO STRICT restored FROM public.auver_snapshot_digest(p_dataset);
    IF (restored.row_count, restored.checksum_sha256)
       IS DISTINCT FROM (saved.row_count, saved.checksum_sha256) THEN
        RAISE EXCEPTION 'Restored content mismatch' USING ERRCODE = '23514';
    END IF;

    IF removed + edited + inserted = 0 THEN
        RETURN false;
    END IF;

    INSERT INTO public.audit_log(dataset_id, version_id, action, details)
    VALUES (p_dataset, p_version, 'version_restored', jsonb_build_object(
        'version_number', saved.version_number, 'row_count', saved.row_count,
        'checksum_sha256', saved.checksum_sha256, 'inserted', inserted,
        'updated', edited, 'deleted', removed));
    RETURN true;
END
$$;

REVOKE ALL ON FUNCTION public.auver_guard_delta(), public.auver_seal_delta(),
    public.auver_changes(uuid,uuid), public.auver_delta_stats(uuid),
    public.auver_create_version(uuid,text,text), public.auver_version_rows(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_create_version(uuid,text,text),
    public.auver_version_rows(uuid,uuid), public.auver_delta_stats(uuid) TO auver_app;
GRANT SELECT ON public.version_deltas TO auver_app;
