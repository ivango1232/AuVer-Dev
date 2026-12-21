WITH pair AS (
    SELECT d.id, d.name, d.columns, src AS source_version, dst AS target_version
    FROM public.datasets d
    JOIN public.auver_version_metadata src ON src.dataset_id = d.id AND src.id = %(from_version_id)s
    JOIN public.auver_version_metadata dst ON dst.dataset_id = d.id AND dst.id = %(to_version_id)s
    WHERE d.id = %(dataset_id)s AND src.sealed_at IS NOT NULL AND dst.sealed_at IS NOT NULL
),
source_rows AS (
    SELECT r.row_id, r.row_position, r.data
    FROM pair p CROSS JOIN LATERAL public.auver_version_rows(p.id, (p.source_version).id) r
),
target_rows AS (
    SELECT r.row_id, r.row_position, r.data
    FROM pair p CROSS JOIN LATERAL public.auver_version_rows(p.id, (p.target_version).id) r
),
aligned AS (
    SELECT row_id, a.row_position AS old_position, b.row_position AS new_position,
           a.data AS old_data, b.data AS new_data,
           CASE WHEN a.row_id IS NULL THEN 'added'
                WHEN b.row_id IS NULL THEN 'deleted'
                WHEN a.data IS DISTINCT FROM b.data OR a.row_position <> b.row_position THEN 'modified'
                ELSE 'unchanged' END AS status,
           coalesce(a.row_position <> b.row_position, false) AS moved
    FROM source_rows a FULL OUTER JOIN target_rows b USING (row_id)
),
diff AS (
    SELECT aligned.*,
           CASE WHEN status = 'modified' AND old_data <> new_data THEN ARRAY(
               SELECT col FROM jsonb_array_elements_text(p.columns) WITH ORDINALITY AS c(col, ord)
               WHERE old_data -> col IS DISTINCT FROM new_data -> col ORDER BY ord
           ) ELSE ARRAY[]::text[] END AS changed_columns
    FROM aligned CROSS JOIN pair p
),
stats AS (
    SELECT count(old_position) AS source_rows, count(new_position) AS target_rows,
           count(*) FILTER (WHERE status = 'added') AS added,
           count(*) FILTER (WHERE status = 'deleted') AS deleted,
           count(*) FILTER (WHERE status = 'modified') AS modified,
           count(*) FILTER (WHERE status = 'unchanged') AS unchanged,
           coalesce(sum(cardinality(changed_columns)), 0) AS changed_cells
    FROM diff
),
filtered AS (
    SELECT * FROM diff
    WHERE %(status)s::text = 'all' OR status = %(status)s
       OR (%(status)s = 'changes' AND status <> 'unchanged')
),
page_rows AS (
    SELECT * FROM filtered
    ORDER BY coalesce(new_position, old_position), row_id
    LIMIT %(page_size)s OFFSET %(offset)s
),
items AS (
    SELECT row_id, status, old_position, new_position, moved,
           coalesce(new_data, old_data) AS data,
           (SELECT jsonb_object_agg(key, value::text)
            FROM jsonb_each(coalesce(new_data, old_data))) AS json_values,
           ARRAY(
               SELECT json_build_object('column', col,
                                        'old_value', old_data -> col, 'new_value', new_data -> col,
                                        'old_json', (old_data -> col)::text, 'new_json', (new_data -> col)::text)
               FROM unnest(changed_columns) WITH ORDINALITY AS c(col, ord) ORDER BY ord
           ) AS changes
    FROM page_rows
)
SELECT json_build_object(
    'dataset', json_build_object('id', p.id, 'name', p.name), 'columns', p.columns,
    'from_version', p.source_version, 'to_version', p.target_version, 'stats', stats,
    'status', %(status)s::text, 'page', %(page)s::int, 'page_size', %(page_size)s::int,
    'total', (SELECT count(*) FROM filtered),
    'items', coalesce((SELECT json_agg(i ORDER BY coalesce(i.new_position, i.old_position), i.row_id)
                       FROM items i), '[]'::json)
)::text AS body
FROM pair p CROSS JOIN stats
