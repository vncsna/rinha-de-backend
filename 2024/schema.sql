CREATE TABLE clientes (id integer PRIMARY KEY, limite bigint NOT NULL, saldo bigint NOT NULL DEFAULT 0);
INSERT INTO clientes (id, limite) VALUES (1,100000),(2,80000),(3,1000000),(4,10000000),(5,500000);
CREATE TABLE transacoes (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  cliente_id integer NOT NULL REFERENCES clientes(id),
  valor bigint NOT NULL, tipo char(1) NOT NULL, descricao varchar(10) NOT NULL,
  realizada_em timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX ON transacoes (cliente_id, id DESC);
