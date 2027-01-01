-- Synthetic, deterministic ASCII data for local experiments.
INSERT INTO pessoas (id, apelido, nome, nascimento, stack, busca)
SELECT md5('seed' || n)::uuid, 'seed' || n, 'Person ' || n,
       DATE '1990-01-01', ARRAY['Python', 'Postgres'],
       ARRAY['seed' || n, 'person ' || n, 'python', 'postgres']
FROM generate_series(1, 20000) AS n
ON CONFLICT (apelido) DO NOTHING;
