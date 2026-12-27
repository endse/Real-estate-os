-- Enquiry callbacks: docs/callbacks.md.

CREATE TABLE enquiry_forms (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    key text NOT NULL UNIQUE,
    name text NOT NULL,
    consent_text text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id)
);

-- The proof that someone asked to be called. Never changed.
CREATE TABLE enquiries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    form_id uuid NOT NULL,
    lead_id uuid NOT NULL,
    consent_text text NOT NULL,
    page_url text,
    message text,
    submitted_at timestamptz NOT NULL,
    UNIQUE (org_id, id),
    FOREIGN KEY (org_id, form_id) REFERENCES enquiry_forms (org_id, id),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id)
);

CREATE TABLE callback_settings (
    org_id uuid PRIMARY KEY REFERENCES organizations (id),
    enabled boolean NOT NULL DEFAULT false,
    caller_id text,
    opens time NOT NULL DEFAULT '10:00',
    closes time NOT NULL DEFAULT '19:00',
    weekdays int[] NOT NULL DEFAULT '{0,1,2,3,4,5}'
        CHECK (weekdays <@ ARRAY[0, 1, 2, 3, 4, 5, 6]),
    consent_days int NOT NULL DEFAULT 7 CHECK (consent_days BETWEEN 1 AND 7),
    max_attempts int NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 3),
    max_concurrent int NOT NULL DEFAULT 2 CHECK (max_concurrent BETWEEN 1 AND 10),
    CHECK (opens >= '09:00' AND closes <= '21:00' AND opens < closes)
);

CREATE TABLE callback_approvals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    caller_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('operator', 'dev')),
    reference text NOT NULL,
    approved_by text NOT NULL,
    valid_from timestamptz NOT NULL DEFAULT now(),
    valid_until timestamptz NOT NULL,
    revoked_at timestamptz,
    CHECK (valid_until > valid_from),
    UNIQUE (org_id, id)
);

-- A revocation is final.
CREATE FUNCTION keep_revocation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN
        RAISE EXCEPTION 'a revoked approval stays revoked';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER keep_revocation BEFORE UPDATE ON callback_approvals
    FOR EACH ROW EXECUTE FUNCTION keep_revocation();

CREATE TABLE callbacks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    lead_id uuid NOT NULL,
    customer_id uuid NOT NULL,
    enquiry_id uuid NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN
        ('queued', 'dialing', 'in_call', 'done', 'blocked', 'cancelled', 'unreached')),
    reason text,
    next_attempt_at timestamptz,
    claimed_until timestamptz,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    UNIQUE (org_id, id),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id),
    FOREIGN KEY (org_id, customer_id) REFERENCES customers (org_id, id),
    FOREIGN KEY (org_id, enquiry_id) REFERENCES enquiries (org_id, id)
);
CREATE UNIQUE INDEX callbacks_one_active ON callbacks (org_id, customer_id)
    WHERE status IN ('queued', 'dialing', 'in_call');
CREATE INDEX ON callbacks (next_attempt_at) WHERE status = 'queued';
CREATE INDEX ON callbacks (org_id, lead_id);

CREATE TABLE callback_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    callback_id uuid NOT NULL,
    approval_id uuid NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    token_expires_at timestamptz NOT NULL,
    token_used_at timestamptz,
    status text NOT NULL DEFAULT 'dialing' CHECK (status IN
        ('dialing', 'answered', 'completed', 'busy', 'no_answer', 'failed', 'unknown')),
    provider_call_id text,
    call_id uuid,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    next_check_at timestamptz NOT NULL,
    FOREIGN KEY (org_id, callback_id) REFERENCES callbacks (org_id, id),
    FOREIGN KEY (org_id, approval_id) REFERENCES callback_approvals (org_id, id),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);
CREATE UNIQUE INDEX callback_attempts_one_open ON callback_attempts (callback_id)
    WHERE status IN ('dialing', 'answered');
CREATE INDEX ON callback_attempts (next_check_at) WHERE status IN ('dialing', 'answered');
CREATE INDEX ON callback_attempts (org_id, callback_id);
CREATE INDEX ON callback_attempts (org_id, call_id);
CREATE INDEX ON callback_attempts (org_id, provider_call_id);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['enquiry_forms', 'enquiries', 'callback_settings',
        'callback_approvals', 'callbacks', 'callback_attempts']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant ON %I USING (org_id = current_org())
                        WITH CHECK (org_id = current_org())', t);
    END LOOP;
END $$;

GRANT SELECT, INSERT ON enquiry_forms, enquiries TO app_user;
GRANT UPDATE (active) ON enquiry_forms TO app_user;
-- The caller ID and approvals are set from the command line only.
GRANT SELECT ON callback_settings, callback_approvals TO app_user;
GRANT INSERT (org_id) ON callback_settings TO app_user;
GRANT UPDATE (enabled, opens, closes, weekdays, consent_days, max_attempts, max_concurrent)
    ON callback_settings TO app_user;
GRANT UPDATE (revoked_at) ON callback_approvals TO app_user;
GRANT SELECT, INSERT ON callbacks, callback_attempts TO app_user;
GRANT UPDATE (lead_id, enquiry_id, status, reason, next_attempt_at, claimed_until, updated_at)
    ON callbacks TO app_user;
GRANT UPDATE (status, token_used_at, provider_call_id, call_id, ended_at, next_check_at)
    ON callback_attempts TO app_user;

-- Lookups made before the organisation is known. Each returns only which row to open.
CREATE FUNCTION find_enquiry_form(p_key text) RETURNS TABLE (org_id uuid, form_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT f.org_id, f.id FROM enquiry_forms f WHERE f.key = p_key AND f.active $$;

CREATE FUNCTION find_callback_token(p_token_hash bytea)
    RETURNS TABLE (org_id uuid, attempt_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT a.org_id, a.id FROM callback_attempts a WHERE a.token_hash = p_token_hash $$;

CREATE FUNCTION claim_callback(p_now timestamptz, p_lease_seconds int)
    RETURNS TABLE (org_id uuid, callback_id uuid)
    LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
    UPDATE callbacks c SET claimed_until = p_now + make_interval(secs => p_lease_seconds)
    WHERE c.id = (
        SELECT x.id FROM callbacks x
        WHERE x.status = 'queued' AND x.next_attempt_at <= p_now
          AND (x.claimed_until IS NULL OR x.claimed_until <= p_now)
        ORDER BY x.next_attempt_at, x.id
        FOR UPDATE SKIP LOCKED
        LIMIT 1)
    RETURNING c.org_id, c.id
$$;

CREATE FUNCTION claim_callback_attempt(p_now timestamptz, p_interval_seconds int)
    RETURNS TABLE (org_id uuid, attempt_id uuid)
    LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
    UPDATE callback_attempts a
    SET next_check_at = p_now + make_interval(secs => p_interval_seconds)
    WHERE a.id = (
        SELECT x.id FROM callback_attempts x
        WHERE x.status IN ('dialing', 'answered') AND x.next_check_at <= p_now
        ORDER BY x.next_check_at, x.id
        FOR UPDATE SKIP LOCKED
        LIMIT 1)
    RETURNING a.org_id, a.id
$$;

REVOKE ALL ON FUNCTION find_enquiry_form(text), find_callback_token(bytea),
    claim_callback(timestamptz, int), claim_callback_attempt(timestamptz, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION find_enquiry_form(text), find_callback_token(bytea),
    claim_callback(timestamptz, int), claim_callback_attempt(timestamptz, int) TO app_user;
