CREATE TABLE payments (
  correlation_id uuid PRIMARY KEY,
  amount numeric(18,2) NOT NULL,
  requested_at timestamptz NOT NULL DEFAULT now(),
  processor text,
  pending_processor text,
  next_attempt timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON payments (next_attempt) WHERE processor IS NULL;
CREATE INDEX ON payments (requested_at) WHERE processor IS NOT NULL;
