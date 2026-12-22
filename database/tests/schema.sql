BEGIN;

CREATE FUNCTION pg_temp.assert_true(label text, condition boolean)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF condition IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'FAIL: %', label;
    END IF;
    RAISE NOTICE 'PASS: %', label;
END
$$;

CREATE FUNCTION pg_temp.expect_error(label text, command text, expected_state text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE actual_state text;
BEGIN
    BEGIN
        EXECUTE command;
    EXCEPTION WHEN OTHERS THEN
        GET STACKED DIAGNOSTICS actual_state = RETURNED_SQLSTATE;
        IF actual_state <> expected_state THEN
            RAISE EXCEPTION 'FAIL: %, expected %, got %: %',
                label, expected_state, actual_state, SQLERRM;
        END IF;
        RAISE NOTICE 'PASS: % [SQLSTATE %]', label, actual_state;
        RETURN;
    END;
    RAISE EXCEPTION 'FAIL: %, expected SQLSTATE %', label, expected_state;
END
$$;

SELECT pg_temp.assert_true('all six business tables exist', (
    SELECT count(*) = 6 FROM information_schema.tables
    WHERE table_schema = 'public' AND table_name IN
        ('datasets', 'dataset_rows', 'versions', 'version_rows', 'version_deltas', 'audit_log')
));
SELECT pg_temp.assert_true('five JSONB fields exist', (
    SELECT count(*) = 5 FROM information_schema.columns
    WHERE table_schema = 'public' AND data_type = 'jsonb' AND table_name <> 'auver_version_metadata'
));
SELECT pg_temp.assert_true('all eight timestamp fields use TIMESTAMPTZ', (
    SELECT count(*) = 8 AND bool_and(data_type = 'timestamp with time zone')
    FROM information_schema.columns WHERE table_schema = 'public' AND table_name <> 'auver_version_metadata'
    AND column_name IN ('created_at', 'updated_at', 'sealed_at', 'occurred_at', 'applied_at')
));
SELECT pg_temp.assert_true('seven business foreign keys exist', (
    SELECT count(*) = 7 FROM pg_constraint
    WHERE contype = 'f' AND connamespace = 'public'::regnamespace
));
SELECT pg_temp.assert_true('compound dataset/version foreign keys exist', (
    SELECT count(*) = 4 FROM pg_constraint WHERE conname IN
        ('versions_parent_same_dataset_fk', 'version_rows_same_dataset_fk',
         'version_deltas_same_dataset_fk', 'audit_log_version_same_dataset_fk') AND array_length(conkey, 1) = 2
));

INSERT INTO public.datasets (id, name, columns) VALUES
('10000000-0000-0000-0000-000000000001', 'SQL test A', '["value","name"]'),
('10000000-0000-0000-0000-000000000002', 'SQL test B', '["value","name"]'),
('10000000-0000-0000-0000-000000000003', 'SQL test C', '["value","name"]');

INSERT INTO public.dataset_rows (dataset_id, row_id, row_position, data) VALUES
('10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000001', 0,
 '{"name":"Москва","value":{"n":12.5,"ok":true,"empty":null,"items":[1,2]}}'),
('10000000-0000-0000-0000-000000000001', '20000000-0000-0000-0000-000000000003', 5,
 '{"name":"Вторая строка","value":null}'),
('10000000-0000-0000-0000-000000000002', '20000000-0000-0000-0000-000000000002', 0,
 '{"name":"Другой набор","value":false}');

INSERT INTO public.versions
    (id, dataset_id, version_number, storage_method, row_count, checksum_sha256)
VALUES
('30000000-0000-0000-0000-000000000001', '10000000-0000-0000-0000-000000000001',
 1, 'snapshot', 2, encode(sha256(convert_to('SQL fixture A1', 'UTF8')), 'hex')),
('30000000-0000-0000-0000-000000000002', '10000000-0000-0000-0000-000000000002',
 1, 'snapshot', 1, encode(sha256(convert_to('SQL fixture B1', 'UTF8')), 'hex'));

INSERT INTO public.version_rows (dataset_id, version_id, row_id, row_position, data)
SELECT r.dataset_id, v.id, r.row_id, r.row_position, r.data
FROM public.dataset_rows r JOIN public.versions v ON v.dataset_id = r.dataset_id
WHERE v.id IN ('30000000-0000-0000-0000-000000000001', '30000000-0000-0000-0000-000000000002');

UPDATE public.versions SET sealed_at = clock_timestamp()
WHERE id IN ('30000000-0000-0000-0000-000000000001', '30000000-0000-0000-0000-000000000002');

UPDATE public.dataset_rows SET data = jsonb_set(data, '{value,n}', '99')
WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
  AND row_id = '20000000-0000-0000-0000-000000000001';

INSERT INTO public.versions
    (id, dataset_id, version_number, parent_version_id, storage_method, row_count, checksum_sha256)
VALUES ('30000000-0000-0000-0000-000000000003', '10000000-0000-0000-0000-000000000001',
 2, '30000000-0000-0000-0000-000000000001', 'snapshot', 2,
 encode(sha256(convert_to('SQL fixture A2', 'UTF8')), 'hex'));

INSERT INTO public.version_rows (dataset_id, version_id, row_id, row_position, data)
SELECT dataset_id, '30000000-0000-0000-0000-000000000003', row_id, row_position, data
FROM public.dataset_rows WHERE dataset_id = '10000000-0000-0000-0000-000000000001';
UPDATE public.versions SET sealed_at = clock_timestamp()
WHERE id = '30000000-0000-0000-0000-000000000003';

INSERT INTO public.audit_log (id, dataset_id, version_id, action, details)
OVERRIDING SYSTEM VALUE VALUES
(-1001, '10000000-0000-0000-0000-000000000001',
 '30000000-0000-0000-0000-000000000003', 'version_created', '{"test":true}');

SET CONSTRAINTS versions_require_sealed IMMEDIATE;
SET CONSTRAINTS versions_require_sealed DEFERRED;

SELECT pg_temp.assert_true('JSONB preserves Unicode, number, boolean, null and array', (
    SELECT data ->> 'name' = 'Москва' AND data #> '{value,n}' = '12.5'::jsonb
        AND data #> '{value,ok}' = 'true'::jsonb
        AND data #> '{value,empty}' = 'null'::jsonb
        AND data #> '{value,items}' = '[1,2]'::jsonb
    FROM public.version_rows
    WHERE version_id = '30000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));
SELECT pg_temp.assert_true('stable row identity survives across two versions', (
    SELECT count(*) = 2 FROM public.version_rows
    WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));
SELECT pg_temp.assert_true('editing the working row does not modify a saved snapshot', (
    SELECT data #> '{value,n}' = '12.5'::jsonb FROM public.version_rows
    WHERE version_id = '30000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));
SELECT pg_temp.assert_true('row positions preserve deterministic order including gaps', (
    SELECT array_agg(row_position ORDER BY row_position) = ARRAY[0,5]::bigint[]
    FROM public.version_rows WHERE version_id = '30000000-0000-0000-0000-000000000001'
));
SELECT pg_temp.assert_true('column order is independent of JSONB object key order', (
    SELECT columns = '["value","name"]'::jsonb FROM public.datasets
    WHERE id = '10000000-0000-0000-0000-000000000001'
));
SELECT pg_temp.assert_true('working edits update dataset and row timestamps', (
    SELECT d.updated_at > d.created_at AND r.updated_at > r.created_at
    FROM public.datasets d JOIN public.dataset_rows r ON r.dataset_id = d.id
    WHERE d.id = '10000000-0000-0000-0000-000000000001'
      AND r.row_id = '20000000-0000-0000-0000-000000000001'
));

SELECT pg_temp.expect_error('dataset name NOT NULL',
    $q$INSERT INTO datasets (name, columns) VALUES (NULL, '["x"]')$q$, '23502');
SELECT pg_temp.expect_error('dataset name cannot be blank',
    $q$INSERT INTO datasets (name, columns) VALUES ('  ', '["x"]')$q$, '23514');
SELECT pg_temp.expect_error('columns cannot be empty',
    $q$INSERT INTO datasets (name, columns) VALUES ('bad', '[]')$q$, '23514');
SELECT pg_temp.expect_error('column names are unique',
    $q$INSERT INTO datasets (name, columns) VALUES ('bad', '["x","x"]')$q$, '23514');
SELECT pg_temp.expect_error('column names cannot be blank',
    $q$INSERT INTO datasets (name, columns) VALUES ('bad', '[" "]')$q$, '23514');
SELECT pg_temp.expect_error('columns must be strings',
    $q$INSERT INTO datasets (name, columns) VALUES ('bad', '[1]')$q$, '23514');
SELECT pg_temp.expect_error('columns must be an array',
    $q$INSERT INTO datasets (name, columns) VALUES ('bad', '{}')$q$, '23514');
SELECT pg_temp.expect_error('dataset columns are immutable',
    $q$UPDATE datasets SET columns = '["other"]'
       WHERE id = '10000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('dataset identity is immutable',
    $q$UPDATE datasets SET id = gen_random_uuid()
       WHERE id = '10000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('working row requires an existing dataset',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('ffffffff-ffff-ffff-ffff-ffffffffffff',0,'{"name":"x","value":1}')$q$, '23503');
SELECT pg_temp.expect_error('working JSONB must be an object',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',8,'[]')$q$, '23514');
SELECT pg_temp.expect_error('working JSONB cannot be an empty object',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',8,'{}')$q$, '23514');
SELECT pg_temp.expect_error('working JSONB cannot omit a column',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',8,'{"name":"x"}')$q$, '23514');
SELECT pg_temp.expect_error('working JSONB cannot add a column',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',8,'{"name":"x","value":1,"extra":2}')$q$, '23514');
SELECT pg_temp.expect_error('working JSONB NOT NULL',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',8,NULL)$q$, '23502');
SELECT pg_temp.expect_error('working row position cannot be negative',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',-1,'{"name":"x","value":1}')$q$, '23514');
SELECT pg_temp.expect_error('working row positions are unique within a dataset',
    $q$INSERT INTO dataset_rows (dataset_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',0,'{"name":"x","value":1}')$q$, '23505');
SELECT pg_temp.expect_error('working row identities are unique within a dataset',
    $q$INSERT INTO dataset_rows (dataset_id,row_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',
       '20000000-0000-0000-0000-000000000001',8,'{"name":"x","value":1}')$q$, '23505');
SELECT pg_temp.expect_error('a working row cannot move to another dataset',
    $q$UPDATE dataset_rows SET dataset_id = '10000000-0000-0000-0000-000000000002'
       WHERE dataset_id = '10000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('stable row UUID cannot change',
    $q$UPDATE dataset_rows SET row_id = gen_random_uuid()
       WHERE dataset_id = '10000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('dataset deletion cannot cascade into history',
    $q$DELETE FROM datasets WHERE id = '10000000-0000-0000-0000-000000000001'$q$, '23001');

SELECT pg_temp.expect_error('version parent cannot belong to another dataset',
    $q$INSERT INTO versions (dataset_id,version_number,parent_version_id,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000002',2,
       '30000000-0000-0000-0000-000000000001','snapshot',0,repeat('a',64))$q$, '23503');
SELECT pg_temp.expect_error('version numbers must be consecutive',
    $q$INSERT INTO versions (dataset_id,version_number,parent_version_id,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000001',4,
       '30000000-0000-0000-0000-000000000003','snapshot',0,repeat('a',64))$q$, '23514');
SELECT pg_temp.expect_error('a parent cannot acquire a second child',
    $q$INSERT INTO versions (dataset_id,version_number,parent_version_id,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000001',2,
       '30000000-0000-0000-0000-000000000001','snapshot',0,repeat('a',64))$q$, '23505');
SELECT pg_temp.expect_error('version numbers are unique within a dataset',
    $q$INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000001',1,'snapshot',0,repeat('a',64))$q$, '23505');
SELECT pg_temp.expect_error('storage method is restricted',
    $q$INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000003',1,'unknown',0,repeat('a',64))$q$, '23514');
SELECT pg_temp.expect_error('SHA-256 must have 64 lowercase hex characters',
    $q$INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',0,'bad')$q$, '23514');
SELECT pg_temp.expect_error('version row count is nonnegative',
    $q$INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',-1,repeat('a',64))$q$, '23514');
SELECT pg_temp.expect_error('saved version metadata cannot change',
    $q$UPDATE versions SET message = 'changed'
       WHERE id = '30000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('a saved version cannot be reopened',
    $q$UPDATE versions SET sealed_at = NULL
       WHERE id = '30000000-0000-0000-0000-000000000001'$q$, '55000');
SELECT pg_temp.expect_error('saved versions cannot be deleted', $q$DELETE FROM versions$q$, '55000');
SELECT pg_temp.expect_error('saved versions cannot be truncated',
    $q$TRUNCATE versions CASCADE$q$, '55000');
SELECT pg_temp.expect_error('snapshot rows cannot refer to a foreign dataset version',
    $q$INSERT INTO version_rows (dataset_id,version_id,row_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000002',
       '30000000-0000-0000-0000-000000000001',gen_random_uuid(),8,'{"name":"x","value":1}')$q$, '23503');
SELECT pg_temp.expect_error('cannot append to a sealed snapshot',
    $q$INSERT INTO version_rows (dataset_id,version_id,row_id,row_position,data)
       VALUES ('10000000-0000-0000-0000-000000000001',
       '30000000-0000-0000-0000-000000000001',gen_random_uuid(),8,'{"name":"x","value":1}')$q$, '55000');
SELECT pg_temp.expect_error('snapshot rows cannot be updated',
    $q$UPDATE version_rows SET data = data$q$, '55000');
SELECT pg_temp.expect_error('snapshot rows cannot be deleted', $q$DELETE FROM version_rows$q$, '55000');
SELECT pg_temp.expect_error('snapshot rows cannot be truncated', $q$TRUNCATE version_rows$q$, '55000');

SELECT pg_temp.expect_error('an unfinished version fails deferred constraints', $q$
    DO $test$ BEGIN
        INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
        VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',0,repeat('a',64));
        SET CONSTRAINTS versions_require_sealed IMMEDIATE;
    END $test$
$q$, '23514');
SELECT pg_temp.expect_error('snapshot row count is verified before sealing', $q$
    DO $test$ DECLARE v uuid; BEGIN
        INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
        VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',1,repeat('a',64))
        RETURNING id INTO v;
        UPDATE versions SET sealed_at = clock_timestamp() WHERE id = v;
    END $test$
$q$, '23514');
SELECT pg_temp.expect_error('a draft snapshot also validates row keys', $q$
    DO $test$ DECLARE v uuid; BEGIN
        INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
        VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',1,repeat('a',64))
        RETURNING id INTO v;
        INSERT INTO version_rows (dataset_id,version_id,row_id,row_position,data)
        VALUES ('10000000-0000-0000-0000-000000000003',v,gen_random_uuid(),0,'{"name":"x"}');
    END $test$
$q$, '23514');
SELECT pg_temp.expect_error('snapshot row positions are unique', $q$
    DO $test$ DECLARE v uuid; BEGIN
        INSERT INTO versions (dataset_id,version_number,storage_method,row_count,checksum_sha256)
        VALUES ('10000000-0000-0000-0000-000000000003',1,'snapshot',2,repeat('a',64))
        RETURNING id INTO v;
        INSERT INTO version_rows (dataset_id,version_id,row_id,row_position,data) VALUES
        ('10000000-0000-0000-0000-000000000003',v,gen_random_uuid(),0,'{"name":"x","value":1}'),
        ('10000000-0000-0000-0000-000000000003',v,gen_random_uuid(),0,'{"name":"y","value":2}');
    END $test$
$q$, '23505');

SELECT pg_temp.expect_error('audit version must belong to its dataset',
    $q$INSERT INTO audit_log (id,dataset_id,version_id,action) OVERRIDING SYSTEM VALUE
       VALUES (-1002,'10000000-0000-0000-0000-000000000002',
       '30000000-0000-0000-0000-000000000001','version_created')$q$, '23503');
SELECT pg_temp.expect_error('audit dataset foreign key is enforced',
    $q$INSERT INTO audit_log (id,dataset_id,action) OVERRIDING SYSTEM VALUE
       VALUES (-1003,'ffffffff-ffff-ffff-ffff-ffffffffffff','dataset_created')$q$, '23503');
SELECT pg_temp.expect_error('audit action is restricted',
    $q$INSERT INTO audit_log (id,dataset_id,action) OVERRIDING SYSTEM VALUE
       VALUES (-1004,'10000000-0000-0000-0000-000000000001','unknown')$q$, '23514');
SELECT pg_temp.expect_error('audit details must be a JSONB object',
    $q$INSERT INTO audit_log (id,dataset_id,action,details) OVERRIDING SYSTEM VALUE
       VALUES (-1005,'10000000-0000-0000-0000-000000000001','dataset_updated','[]')$q$, '23514');
SELECT pg_temp.expect_error('audit records cannot be updated',
    $q$UPDATE audit_log SET details = '{}'$q$, '55000');
SELECT pg_temp.expect_error('audit records cannot be deleted', $q$DELETE FROM audit_log$q$, '55000');
SELECT pg_temp.expect_error('audit records cannot be truncated', $q$TRUNCATE audit_log$q$, '55000');
SELECT pg_temp.expect_error('working rows cannot bypass triggers through TRUNCATE',
    $q$TRUNCATE dataset_rows$q$, '55000');

SAVEPOINT working_delete;
DELETE FROM public.dataset_rows
WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
  AND row_id = '20000000-0000-0000-0000-000000000001';
SELECT pg_temp.assert_true('deleting a working row preserves both historical copies', (
    SELECT count(*) = 2 FROM public.version_rows
    WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));
ROLLBACK TO SAVEPOINT working_delete;

SAVEPOINT working_edit;
UPDATE public.dataset_rows SET data = jsonb_set(data, '{value,n}', '42')
WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
  AND row_id = '20000000-0000-0000-0000-000000000001';
SELECT pg_temp.assert_true('changes are visible within a transaction', (
    SELECT data #> '{value,n}' = '42'::jsonb FROM public.dataset_rows
    WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));
ROLLBACK TO SAVEPOINT working_edit;
SELECT pg_temp.assert_true('ROLLBACK TO restores the previous JSONB value', (
    SELECT data #> '{value,n}' = '99'::jsonb FROM public.dataset_rows
    WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));

SET CONSTRAINTS dataset_rows_position_unique DEFERRED;
UPDATE public.dataset_rows SET row_position = CASE row_position WHEN 0 THEN 5 ELSE 0 END
WHERE dataset_id = '10000000-0000-0000-0000-000000000001';
SET CONSTRAINTS dataset_rows_position_unique IMMEDIATE;
SELECT pg_temp.assert_true('deferred uniqueness allows an atomic row order swap', (
    SELECT row_position = 5 FROM public.dataset_rows
    WHERE dataset_id = '10000000-0000-0000-0000-000000000001'
      AND row_id = '20000000-0000-0000-0000-000000000001'
));

INSERT INTO public.versions
    (id,dataset_id,version_number,storage_method,row_count,checksum_sha256)
VALUES ('30000000-0000-0000-0000-000000000004', '10000000-0000-0000-0000-000000000003',
        1,'snapshot',0,repeat('a',64));
UPDATE public.versions SET sealed_at = clock_timestamp()
WHERE id = '30000000-0000-0000-0000-000000000004';
SELECT pg_temp.expect_error('Hybrid is a policy, not a physical storage method',
    $q$INSERT INTO versions(dataset_id,version_number,parent_version_id,storage_method,row_count,checksum_sha256)
       VALUES ('10000000-0000-0000-0000-000000000003',2,'30000000-0000-0000-0000-000000000004',
               'hybrid',0,repeat('b',64))$q$, '23514');
SET CONSTRAINTS ALL IMMEDIATE;
SELECT pg_temp.assert_true('all version drafts are sealed before transaction completion', (
    SELECT count(*) = 0 FROM public.versions WHERE sealed_at IS NULL
));

ROLLBACK;
