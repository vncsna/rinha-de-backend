-- Policy store: PostgreSQL is the system of record.
-- Apply with: psql "$DATABASE_URL" -f migrations/001_rate_limit_policies.sql

CREATE TABLE IF NOT EXISTS rate_limit_policies (
    id          text PRIMARY KEY,
    revision    integer NOT NULL DEFAULT 1,
    spec        jsonb   NOT NULL,
    enabled     boolean NOT NULL DEFAULT true,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS policy_audit (
    audit_id    bigserial PRIMARY KEY,
    policy_id   text NOT NULL,
    revision    integer NOT NULL,
    spec        jsonb NOT NULL,
    enabled     boolean NOT NULL,
    changed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION rate_limit_policy_notify() RETURNS trigger AS $$
BEGIN
    IF (TG_OP = 'DELETE') THEN
        PERFORM pg_notify('policies_changed', OLD.id);
        RETURN OLD;
    ELSE
        PERFORM pg_notify('policies_changed', NEW.id);
        RETURN NEW;
    END IF;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS rate_limit_policies_notify ON rate_limit_policies;
CREATE TRIGGER rate_limit_policies_notify
    AFTER INSERT OR UPDATE OR DELETE ON rate_limit_policies
    FOR EACH ROW EXECUTE FUNCTION rate_limit_policy_notify();

CREATE OR REPLACE FUNCTION rate_limit_policy_audit() RETURNS trigger AS $$
BEGIN
    IF (TG_OP = 'DELETE') THEN
        INSERT INTO policy_audit (policy_id, revision, spec, enabled)
        VALUES (OLD.id, OLD.revision, OLD.spec, OLD.enabled);
        RETURN OLD;
    ELSE
        INSERT INTO policy_audit (policy_id, revision, spec, enabled)
        VALUES (NEW.id, NEW.revision, NEW.spec, NEW.enabled);
        RETURN NEW;
    END IF;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS rate_limit_policies_audit ON rate_limit_policies;
CREATE TRIGGER rate_limit_policies_audit
    AFTER INSERT OR UPDATE OR DELETE ON rate_limit_policies
    FOR EACH ROW EXECUTE FUNCTION rate_limit_policy_audit();
