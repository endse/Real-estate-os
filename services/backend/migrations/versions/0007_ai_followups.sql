-- Follow-ups the AI agent handles by ringing the customer: docs/ai-followups.md.

ALTER TABLE followups
    ADD COLUMN handler text NOT NULL DEFAULT 'person' CHECK (handler IN ('person', 'ai')),
    ADD COLUMN consent_basis text
        CHECK (consent_basis IN ('caller_request', 'staff_confirmed')),
    ADD COLUMN consent_at timestamptz,
    ADD COLUMN consent_by uuid,
    ADD COLUMN ai_claimed_until timestamptz,
    ADD FOREIGN KEY (org_id, consent_by) REFERENCES users (org_id, id),
    ADD UNIQUE (org_id, id),
    -- The AI rings only for a callback the customer is recorded as having agreed to.
    ADD CONSTRAINT followups_ai_needs_consent CHECK (handler <> 'ai' OR (
        kind = 'callback' AND consent_basis IS NOT NULL AND consent_at IS NOT NULL
        AND (consent_basis <> 'staff_confirmed' OR consent_by IS NOT NULL)));
CREATE INDEX followups_ai_due ON followups (due_at) WHERE status = 'open' AND handler = 'ai';

ALTER TABLE callbacks
    ALTER COLUMN enquiry_id DROP NOT NULL,
    ADD COLUMN followup_id uuid,
    ADD FOREIGN KEY (org_id, followup_id) REFERENCES followups (org_id, id),
    ADD CONSTRAINT callbacks_one_source CHECK (num_nonnulls(enquiry_id, followup_id) = 1);
CREATE INDEX ON callbacks (org_id, followup_id) WHERE followup_id IS NOT NULL;

-- What a follow-up is about and for whom is fixed once it is made.
REVOKE UPDATE ON followups FROM app_user;
GRANT UPDATE (reason, due_at, status, handler, consent_basis, consent_at, consent_by,
    ai_claimed_until) ON followups TO app_user;
GRANT UPDATE (followup_id) ON callbacks TO app_user;

-- With calls off (p_calls_off), one whose callback is only queued is taken too: it will never be
-- dialled, so it goes back to a person.
CREATE FUNCTION claim_ai_followup(p_now timestamptz, p_lease_seconds int, p_calls_off boolean)
    RETURNS TABLE (org_id uuid, followup_id uuid)
    LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
    UPDATE followups f SET ai_claimed_until = p_now + make_interval(secs => p_lease_seconds)
    WHERE f.id = (
        SELECT x.id FROM followups x
        WHERE x.status = 'open' AND x.handler = 'ai' AND x.due_at <= p_now
          AND (x.ai_claimed_until IS NULL OR x.ai_claimed_until <= p_now)
          AND NOT EXISTS (SELECT 1 FROM callbacks c
              WHERE c.org_id = x.org_id AND c.followup_id = x.id
                AND (c.status IN ('dialing', 'in_call')
                    OR (c.status = 'queued' AND NOT p_calls_off)))
        ORDER BY x.due_at, x.id
        FOR UPDATE SKIP LOCKED
        LIMIT 1)
    RETURNING f.org_id, f.id
$$;

REVOKE ALL ON FUNCTION claim_ai_followup(timestamptz, int, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_ai_followup(timestamptz, int, boolean) TO app_user;
