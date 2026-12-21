CREATE FUNCTION public.auver_valid_columns(value jsonb)
RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog
AS $$
    SELECT CASE WHEN jsonb_typeof(value) <> 'array' THEN false ELSE
        jsonb_array_length(value) > 0
        AND NOT EXISTS (
            SELECT 1 FROM jsonb_array_elements(value) AS item
            WHERE jsonb_typeof(item) <> 'string'
               OR btrim(item #>> '{}', E' \t\r\n') = ''
        )
        AND (SELECT count(*) = count(DISTINCT item)
             FROM jsonb_array_elements(value) AS item)
    END
$$;

CREATE FUNCTION public.auver_row_matches_columns(value jsonb, columns_value jsonb)
RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog
AS $$
    SELECT CASE WHEN jsonb_typeof(value) <> 'object'
                     OR jsonb_typeof(columns_value) <> 'array' THEN false ELSE
        (SELECT array_agg(key ORDER BY key) FROM jsonb_object_keys(value) AS key)
        = (SELECT array_agg(name ORDER BY name)
           FROM jsonb_array_elements_text(columns_value) AS name)
    END
$$;

CREATE TABLE public.datasets (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name varchar(255) NOT NULL CHECK (btrim(name) <> ''),
    description text NOT NULL DEFAULT '',
    columns jsonb NOT NULL CHECK (public.auver_valid_columns(columns)),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT datasets_timestamps_check CHECK (updated_at >= created_at)
);

CREATE TABLE public.dataset_rows (
    dataset_id uuid NOT NULL REFERENCES public.datasets(id) ON DELETE RESTRICT,
    row_id uuid NOT NULL DEFAULT gen_random_uuid(),
    row_position bigint NOT NULL CHECK (row_position >= 0),
    data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (dataset_id, row_id),
    CONSTRAINT dataset_rows_position_unique
        UNIQUE (dataset_id, row_position) DEFERRABLE INITIALLY IMMEDIATE,
    CONSTRAINT dataset_rows_timestamps_check CHECK (updated_at >= created_at)
);

CREATE TABLE public.versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id uuid NOT NULL REFERENCES public.datasets(id) ON DELETE RESTRICT,
    version_number bigint NOT NULL CHECK (version_number > 0),
    parent_version_id uuid,
    message text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    sealed_at timestamptz,
    storage_method text NOT NULL CHECK (storage_method IN ('snapshot', 'delta', 'hybrid')),
    row_count bigint NOT NULL CHECK (row_count >= 0),
    checksum_sha256 text NOT NULL CHECK (checksum_sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT versions_dataset_id_unique UNIQUE (dataset_id, id),
    CONSTRAINT versions_number_unique UNIQUE (dataset_id, version_number),
    CONSTRAINT versions_single_child_unique UNIQUE (parent_version_id),
    CONSTRAINT versions_parent_same_dataset_fk
        FOREIGN KEY (dataset_id, parent_version_id)
        REFERENCES public.versions(dataset_id, id) ON DELETE RESTRICT,
    CONSTRAINT versions_parent_check CHECK (
        (version_number = 1 AND parent_version_id IS NULL)
        OR (version_number > 1 AND parent_version_id IS NOT NULL)
    ),
    CONSTRAINT versions_not_self_parent_check CHECK (parent_version_id <> id),
    CONSTRAINT versions_sealed_time_check CHECK (sealed_at >= created_at)
);

CREATE TABLE public.version_rows (
    dataset_id uuid NOT NULL,
    version_id uuid NOT NULL,
    row_id uuid NOT NULL,
    row_position bigint NOT NULL CHECK (row_position >= 0),
    data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'),
    PRIMARY KEY (version_id, row_id),
    CONSTRAINT version_rows_position_unique UNIQUE (version_id, row_position),
    CONSTRAINT version_rows_same_dataset_fk
        FOREIGN KEY (dataset_id, version_id)
        REFERENCES public.versions(dataset_id, id) ON DELETE RESTRICT
);

CREATE TABLE public.audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES public.datasets(id) ON DELETE RESTRICT,
    version_id uuid,
    action text NOT NULL CHECK (action IN (
        'dataset_created', 'dataset_updated', 'row_inserted', 'row_updated',
        'row_deleted', 'version_created', 'version_restored'
    )),
    details jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(details) = 'object'),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT audit_log_version_same_dataset_fk
        FOREIGN KEY (dataset_id, version_id)
        REFERENCES public.versions(dataset_id, id) ON DELETE RESTRICT
);

CREATE INDEX datasets_updated_idx ON public.datasets (updated_at DESC, id);
CREATE INDEX audit_log_dataset_time_idx
    ON public.audit_log (dataset_id, occurred_at DESC, id DESC);
CREATE INDEX audit_log_version_idx
    ON public.audit_log (dataset_id, version_id) WHERE version_id IS NOT NULL;

CREATE FUNCTION public.auver_guard_dataset()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF (NEW.id, NEW.columns, NEW.created_at)
       IS DISTINCT FROM (OLD.id, OLD.columns, OLD.created_at) THEN
        RAISE EXCEPTION 'Dataset identity, columns and creation time are immutable'
            USING ERRCODE = '55000';
    END IF;
    NEW.updated_at := greatest(clock_timestamp(), OLD.updated_at);
    RETURN NEW;
END
$$;

CREATE TRIGGER datasets_guard_update
BEFORE UPDATE ON public.datasets FOR EACH ROW
EXECUTE FUNCTION public.auver_guard_dataset();

CREATE FUNCTION public.auver_guard_working_row()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    expected_columns jsonb;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.dataset_id, NEW.row_id, NEW.created_at)
           IS DISTINCT FROM (OLD.dataset_id, OLD.row_id, OLD.created_at) THEN
            RAISE EXCEPTION 'Working row identity and creation time are immutable'
                USING ERRCODE = '55000';
        END IF;
        NEW.updated_at := greatest(clock_timestamp(), OLD.updated_at);
    END IF;
    IF NEW.dataset_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT columns INTO expected_columns FROM public.datasets
    WHERE id = NEW.dataset_id FOR KEY SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Working row dataset does not exist' USING ERRCODE = '23503';
    END IF;
    IF NOT public.auver_row_matches_columns(NEW.data, expected_columns) THEN
        RAISE EXCEPTION 'Row keys must match the immutable dataset columns'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER dataset_rows_guard_write
BEFORE INSERT OR UPDATE ON public.dataset_rows FOR EACH ROW
EXECUTE FUNCTION public.auver_guard_working_row();

CREATE FUNCTION public.auver_touch_dataset()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    UPDATE public.datasets SET updated_at = clock_timestamp()
    WHERE id = CASE WHEN TG_OP = 'DELETE' THEN OLD.dataset_id ELSE NEW.dataset_id END;
    RETURN NULL;
END
$$;

CREATE TRIGGER dataset_rows_touch_dataset
AFTER INSERT OR UPDATE OR DELETE ON public.dataset_rows FOR EACH ROW
EXECUTE FUNCTION public.auver_touch_dataset();

CREATE FUNCTION public.auver_guard_version()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    parent_number bigint;
    parent_sealed timestamptz;
    actual_rows bigint;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.sealed_at IS NOT NULL THEN
            RAISE EXCEPTION 'Insert an unsealed version, then seal it in the same transaction'
                USING ERRCODE = '23514';
        END IF;
        IF NEW.parent_version_id IS NOT NULL THEN
            SELECT version_number, sealed_at INTO parent_number, parent_sealed
            FROM public.versions
            WHERE dataset_id = NEW.dataset_id AND id = NEW.parent_version_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Parent version must belong to the same dataset'
                    USING ERRCODE = '23503';
            END IF;
            IF parent_sealed IS NULL OR NEW.version_number <> parent_number + 1 THEN
                RAISE EXCEPTION 'Version must follow its sealed parent consecutively'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.sealed_at IS NOT NULL OR NEW.sealed_at IS NULL THEN
        RAISE EXCEPTION 'Saved versions are immutable' USING ERRCODE = '55000';
    END IF;
    IF (NEW.id, NEW.dataset_id, NEW.version_number, NEW.parent_version_id, NEW.message,
        NEW.created_at, NEW.storage_method, NEW.row_count, NEW.checksum_sha256)
       IS DISTINCT FROM
       (OLD.id, OLD.dataset_id, OLD.version_number, OLD.parent_version_id, OLD.message,
        OLD.created_at, OLD.storage_method, OLD.row_count, OLD.checksum_sha256) THEN
        RAISE EXCEPTION 'Only the initial sealing transition is allowed'
            USING ERRCODE = '55000';
    END IF;
    IF NEW.storage_method = 'snapshot' THEN
        SELECT count(*) INTO actual_rows FROM public.version_rows
        WHERE version_id = NEW.id;
        IF actual_rows <> NEW.row_count THEN
            RAISE EXCEPTION 'Snapshot row count does not match version metadata'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER versions_guard_write
BEFORE INSERT OR UPDATE ON public.versions FOR EACH ROW
EXECUTE FUNCTION public.auver_guard_version();

CREATE FUNCTION public.auver_require_sealed_version()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.versions WHERE id = NEW.id AND sealed_at IS NULL) THEN
        RAISE EXCEPTION 'An unfinished version cannot be committed'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END
$$;

CREATE CONSTRAINT TRIGGER versions_require_sealed
AFTER INSERT ON public.versions
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
EXECUTE FUNCTION public.auver_require_sealed_version();

CREATE FUNCTION public.auver_guard_snapshot_row()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    version_sealed timestamptz;
    method text;
    expected_columns jsonb;
BEGIN
    IF NEW.dataset_id IS NULL OR NEW.version_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT v.sealed_at, v.storage_method, d.columns
    INTO version_sealed, method, expected_columns
    FROM public.versions v JOIN public.datasets d ON d.id = v.dataset_id
    WHERE v.id = NEW.version_id AND v.dataset_id = NEW.dataset_id
    FOR UPDATE OF v;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Snapshot row version must belong to the same dataset'
            USING ERRCODE = '23503';
    END IF;
    IF version_sealed IS NOT NULL THEN
        RAISE EXCEPTION 'Cannot append rows to a saved version' USING ERRCODE = '55000';
    END IF;
    IF method <> 'snapshot' THEN
        RAISE EXCEPTION 'version_rows currently stores Snapshot rows only'
            USING ERRCODE = '23514';
    END IF;
    IF NOT public.auver_row_matches_columns(NEW.data, expected_columns) THEN
        RAISE EXCEPTION 'Snapshot keys must match the dataset columns'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER version_rows_guard_insert
BEFORE INSERT ON public.version_rows FOR EACH ROW
EXECUTE FUNCTION public.auver_guard_snapshot_row();

CREATE FUNCTION public.auver_reject_mutation()
RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION '% is forbidden on %', TG_OP, TG_TABLE_NAME USING ERRCODE = '55000';
END
$$;

CREATE TRIGGER versions_no_delete_or_truncate
BEFORE DELETE OR TRUNCATE ON public.versions FOR EACH STATEMENT
EXECUTE FUNCTION public.auver_reject_mutation();

CREATE TRIGGER version_rows_no_mutation
BEFORE UPDATE OR DELETE OR TRUNCATE ON public.version_rows FOR EACH STATEMENT
EXECUTE FUNCTION public.auver_reject_mutation();

CREATE TRIGGER audit_log_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON public.audit_log FOR EACH STATEMENT
EXECUTE FUNCTION public.auver_reject_mutation();

CREATE TRIGGER datasets_no_truncate
BEFORE TRUNCATE ON public.datasets FOR EACH STATEMENT
EXECUTE FUNCTION public.auver_reject_mutation();

CREATE TRIGGER dataset_rows_no_truncate
BEFORE TRUNCATE ON public.dataset_rows FOR EACH STATEMENT
EXECUTE FUNCTION public.auver_reject_mutation();
