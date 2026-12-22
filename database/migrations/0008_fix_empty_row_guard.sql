CREATE OR REPLACE FUNCTION public.auver_row_matches_columns(value jsonb, columns_value jsonb)
RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
SET search_path = pg_catalog
AS $$
    SELECT CASE WHEN jsonb_typeof(value) <> 'object'
                     OR jsonb_typeof(columns_value) <> 'array' THEN false ELSE
        -- array_agg returns NULL for an empty object, which would bypass IF NOT.
        (
            (SELECT array_agg(key ORDER BY key) FROM jsonb_object_keys(value) AS key)
            = (SELECT array_agg(name ORDER BY name)
               FROM jsonb_array_elements_text(columns_value) AS name)
        ) IS TRUE
    END
$$;
