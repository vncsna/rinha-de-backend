CREATE EXTENSION IF NOT EXISTS pg_trgm;
-- This function only joins text values, making the expression stable for indexing.
CREATE OR REPLACE FUNCTION rinha_search(values_array text[])
RETURNS text LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT array_to_string(values_array, E'\n') $$;
CREATE INDEX IF NOT EXISTS pessoas_busca_trgm
ON pessoas USING gin (rinha_search(busca) gin_trgm_ops);
