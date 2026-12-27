-- One row per call. A pending row is a job for the summary worker.
CREATE TABLE call_summaries (
    call_id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'done', 'failed', 'skipped')),
    -- Also tells one claim from the next: only the latest claim may save.
    attempts int NOT NULL DEFAULT 0,
    run_after timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    summary text,
    interest text NOT NULL DEFAULT 'unknown'
        CHECK (interest IN ('hot', 'warm', 'cold', 'unknown')),
    requirements jsonb NOT NULL DEFAULT '[]',
    objections jsonb NOT NULL DEFAULT '[]',
    next_step text,
    model text,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);
CREATE INDEX ON call_summaries (run_after) WHERE status = 'pending';

ALTER TABLE call_summaries ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON call_summaries USING (org_id = current_org())
    WITH CHECK (org_id = current_org());
GRANT SELECT, INSERT, UPDATE ON call_summaries TO app_user;

-- The worker's lookup across organisations. It returns only which job to do.
CREATE FUNCTION claim_summary_job(p_lease_seconds int, p_max_attempts int)
    RETURNS TABLE (org_id uuid, call_id uuid, attempts int)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
    AS $$
BEGIN
    -- A worker that died during the last attempt must not leave the job pending for ever.
    UPDATE call_summaries s
    SET status = 'failed', error_code = COALESCE(s.error_code, 'attempts_exhausted'),
        lease_until = NULL, updated_at = now()
    WHERE s.call_id IN (
        SELECT x.call_id FROM call_summaries x
        WHERE x.status = 'pending' AND x.attempts >= p_max_attempts
          AND (x.lease_until IS NULL OR x.lease_until <= now())
        FOR UPDATE SKIP LOCKED);

    RETURN QUERY
    UPDATE call_summaries s
    SET lease_until = now() + make_interval(secs => p_lease_seconds),
        attempts = s.attempts + 1, updated_at = now()
    WHERE s.call_id = (
        SELECT x.call_id FROM call_summaries x
        WHERE x.status = 'pending' AND x.attempts < p_max_attempts AND x.run_after <= now()
          AND (x.lease_until IS NULL OR x.lease_until <= now())
        ORDER BY x.run_after, x.call_id
        FOR UPDATE SKIP LOCKED
        LIMIT 1)
    RETURNING s.org_id, s.call_id, s.attempts;
END $$;

REVOKE ALL ON FUNCTION claim_summary_job(int, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION claim_summary_job(int, int) TO app_user;

-- Calls that ended before summaries existed.
INSERT INTO call_summaries (call_id, org_id)
SELECT c.id, c.org_id FROM calls c
WHERE c.status = 'completed' AND EXISTS (
    SELECT 1 FROM transcript_turns t
    WHERE t.call_id = c.id AND t.speaker = 'caller' AND t.text ~ '\S');
