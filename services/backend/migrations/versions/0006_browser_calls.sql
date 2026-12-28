-- Calls from the CRM and recovery of lost calls: docs/crm-completion.md, sections 6 and 7.

-- One row per token an admin asked for. They also count towards the daily limit.
CREATE TABLE browser_call_tokens (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    user_id uuid NOT NULL,
    phone_e164 text CHECK (phone_e164 ~ '^\+[1-9][0-9]{7,14}$'),
    token_hash bytea NOT NULL UNIQUE,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    call_id uuid,
    FOREIGN KEY (org_id, user_id) REFERENCES users (org_id, id),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);
CREATE INDEX ON browser_call_tokens (org_id, created_at);

ALTER TABLE browser_call_tokens ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON browser_call_tokens USING (org_id = current_org())
    WITH CHECK (org_id = current_org());

GRANT SELECT, INSERT ON browser_call_tokens TO app_user;
GRANT UPDATE (used_at, call_id) ON browser_call_tokens TO app_user;

CREATE INDEX calls_in_progress ON calls (started_at) WHERE status = 'in_progress';

-- Lookups made before the organisation is known. Each returns only which row to open.
CREATE FUNCTION find_browser_call_token(p_token_hash bytea)
    RETURNS TABLE (org_id uuid, token_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT t.org_id, t.id FROM browser_call_tokens t WHERE t.token_hash = p_token_hash $$;

CREATE FUNCTION find_lost_calls(p_before timestamptz) RETURNS TABLE (org_id uuid, call_id uuid)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT c.org_id, c.id FROM calls c
          WHERE c.status = 'in_progress' AND c.started_at < p_before
          ORDER BY c.started_at, c.id $$;

REVOKE ALL ON FUNCTION find_browser_call_token(bytea), find_lost_calls(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION find_browser_call_token(bytea), find_lost_calls(timestamptz)
    TO app_user;
