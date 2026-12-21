DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'auver_app') THEN
        CREATE ROLE auver_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'auver_app' AND
               (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR NOT rolcanlogin))
       OR EXISTS (SELECT FROM pg_auth_members WHERE member = 'auver_app'::regrole)
       OR current_user = 'auver_app' THEN
        RAISE EXCEPTION 'Unsafe auver_app role';
    END IF;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO auver_app;
GRANT SELECT ON public.datasets, public.dataset_rows TO auver_app;
GRANT INSERT (dataset_id, row_position, data), UPDATE (data), DELETE
    ON public.dataset_rows TO auver_app;

CREATE FUNCTION public.auver_server_time()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF TG_TABLE_NAME = 'audit_log' THEN
        NEW.occurred_at := clock_timestamp();
    ELSIF TG_TABLE_NAME = 'versions' THEN
        IF TG_OP = 'INSERT' THEN
            NEW.created_at := clock_timestamp();
        ELSIF OLD.sealed_at IS NULL AND NEW.sealed_at IS NOT NULL THEN
            NEW.sealed_at := greatest(clock_timestamp(), OLD.created_at);
        END IF;
    ELSIF TG_OP = 'INSERT' THEN
        NEW.created_at := clock_timestamp();
        NEW.updated_at := NEW.created_at;
    ELSE
        IF TG_TABLE_NAME = 'dataset_rows' THEN
            IF NEW.data IS NOT DISTINCT FROM OLD.data AND NEW.row_position = OLD.row_position THEN
                RETURN NULL;
            END IF;
        END IF;
        NEW.updated_at := greatest(clock_timestamp(), OLD.updated_at + interval '1 microsecond');
    END IF;
    RETURN NEW;
END
$$;

-- Alphabetical order places these after the existing identity and shape guards.
CREATE TRIGGER server_time_working BEFORE INSERT OR UPDATE ON public.dataset_rows
FOR EACH ROW EXECUTE FUNCTION public.auver_server_time();
CREATE TRIGGER server_time_dataset BEFORE INSERT OR UPDATE ON public.datasets
FOR EACH ROW EXECUTE FUNCTION public.auver_server_time();
CREATE TRIGGER server_time_audit BEFORE INSERT ON public.audit_log
FOR EACH ROW EXECUTE FUNCTION public.auver_server_time();
CREATE TRIGGER z_server_time_version BEFORE INSERT OR UPDATE ON public.versions
FOR EACH ROW EXECUTE FUNCTION public.auver_server_time();

ALTER FUNCTION public.auver_guard_working_row() SECURITY DEFINER;
ALTER FUNCTION public.auver_guard_working_row() SET search_path = pg_catalog, pg_temp;
ALTER FUNCTION public.auver_touch_dataset() SECURITY DEFINER;
ALTER FUNCTION public.auver_touch_dataset() SET search_path = pg_catalog, pg_temp;

CREATE FUNCTION public.auver_audit_row()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    r public.dataset_rows;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        INSERT INTO public.audit_log(dataset_id, action, details)
        SELECT NEW.dataset_id, 'row_updated',
               jsonb_build_object('row_id', NEW.row_id, 'column', k,
                                  'old_value', OLD.data -> k, 'new_value', NEW.data -> k)
        FROM jsonb_object_keys(NEW.data) AS keys(k)
        WHERE NEW.data -> k IS DISTINCT FROM OLD.data -> k;
    ELSE
        IF TG_OP = 'DELETE' THEN r := OLD; ELSE r := NEW; END IF;
        INSERT INTO public.audit_log(dataset_id, action, details)
        VALUES (r.dataset_id, CASE WHEN TG_OP = 'DELETE' THEN 'row_deleted' ELSE 'row_inserted' END,
                jsonb_build_object('row_id', r.row_id, 'row_position', r.row_position, 'data', r.data));
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER audit_working_changes AFTER UPDATE OR DELETE ON public.dataset_rows
FOR EACH ROW EXECUTE FUNCTION public.auver_audit_row();

-- Only the privileged import function can suppress per-row inserts for the API.
CREATE TRIGGER audit_working_insert AFTER INSERT ON public.dataset_rows
FOR EACH ROW WHEN (current_user = 'auver_app' OR
                   current_setting('auver.importing', true) IS DISTINCT FROM 'on')
EXECUTE FUNCTION public.auver_audit_row();

CREATE FUNCTION public.auver_import(title text, note text, cols jsonb, records jsonb,
                                   filename text, kind text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
SET auver.importing = 'on'
AS $$
DECLARE
    key uuid;
BEGIN
    IF jsonb_typeof(records) IS DISTINCT FROM 'array' OR jsonb_array_length(records) = 0
       OR kind IS NULL OR kind NOT IN ('csv','json') THEN
        RAISE EXCEPTION 'Invalid import' USING ERRCODE = '23514';
    END IF;
    INSERT INTO public.datasets(name,description,columns) VALUES (title,note,cols) RETURNING id INTO key;
    INSERT INTO public.dataset_rows(dataset_id,row_position,data)
        SELECT key, ord - 1, item FROM jsonb_array_elements(records) WITH ORDINALITY AS t(item,ord);
    INSERT INTO public.audit_log(dataset_id,action,details)
        VALUES (key,'dataset_created',jsonb_build_object('operation','import','filename',filename,
                'format',kind,'rows',jsonb_array_length(records),'columns',jsonb_array_length(cols)));
    RETURN key;
END
$$;
REVOKE ALL ON FUNCTION public.auver_import(text,text,jsonb,jsonb,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.auver_import(text,text,jsonb,jsonb,text,text) TO auver_app;
REVOKE EXECUTE ON FUNCTION public.auver_audit_row(), public.auver_guard_working_row(),
    public.auver_touch_dataset() FROM PUBLIC;
