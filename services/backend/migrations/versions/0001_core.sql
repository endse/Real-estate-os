CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE organizations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,60}$'),
    agent_name text NOT NULL DEFAULT 'Nira',
    timezone text NOT NULL DEFAULT 'Asia/Kolkata',
    visit_minutes int NOT NULL DEFAULT 60 CHECK (visit_minutes BETWEEN 15 AND 240),
    price_fresh_days int NOT NULL DEFAULT 14 CHECK (price_fresh_days > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Which organisation owns a dialled number. This, not the caller, decides the tenant.
CREATE TABLE phone_lines (
    e164 text PRIMARY KEY CHECK (e164 ~ '^\+[1-9][0-9]{7,14}$'),
    org_id uuid NOT NULL REFERENCES organizations (id)
);

CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    email text NOT NULL UNIQUE CHECK (email = lower(email)),
    full_name text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin', 'sales')),
    password_hash text NOT NULL,
    takes_visits boolean NOT NULL DEFAULT true,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id)
);

CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY,
    org_id uuid NOT NULL,
    user_id uuid NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, user_id) REFERENCES users (org_id, id)
);

CREATE TABLE customers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    phone_e164 text NOT NULL CHECK (phone_e164 ~ '^\+[1-9][0-9]{7,14}$'),
    name text,
    preferred_language text,
    do_not_contact_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    UNIQUE (org_id, phone_e164)
);

CREATE TABLE leads (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    customer_id uuid NOT NULL,
    assigned_user_id uuid,
    source text NOT NULL CHECK (source IN ('manual', 'import', 'web', 'inbound_call')),
    source_reference text,
    status text NOT NULL DEFAULT 'new' CHECK (status IN
        ('new', 'contacted', 'qualified', 'visit_scheduled', 'nurturing', 'converted', 'lost',
         'do_not_contact')),
    -- What the customer wants. NULL means nobody has said.
    city text,
    locality text,
    property_type text CHECK (property_type IN ('apartment', 'builder_floor', 'villa', 'plot')),
    bhk int CHECK (bhk BETWEEN 1 AND 10),
    budget_min_inr bigint CHECK (budget_min_inr >= 0),
    budget_max_inr bigint CHECK (budget_max_inr > 0),
    purpose text CHECK (purpose IN ('live_in', 'investment')),
    timeline text,
    notes text,
    -- Per field: {"bhk": {"source": "ai_call|user|import", "call_id": ..., "at": ...}}
    field_sources jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    CHECK (budget_min_inr IS NULL OR budget_max_inr IS NULL OR budget_min_inr <= budget_max_inr),
    FOREIGN KEY (org_id, customer_id) REFERENCES customers (org_id, id),
    FOREIGN KEY (org_id, assigned_user_id) REFERENCES users (org_id, id)
);
CREATE INDEX ON leads (org_id, status, created_at DESC);
CREATE INDEX ON leads (org_id, customer_id);

CREATE TABLE properties (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    external_ref text NOT NULL,
    name text NOT NULL,
    city text NOT NULL,
    locality text NOT NULL,
    property_type text NOT NULL
        CHECK (property_type IN ('apartment', 'builder_floor', 'villa', 'plot')),
    bhk int CHECK (bhk BETWEEN 1 AND 10),
    carpet_area_sqft int CHECK (carpet_area_sqft > 0),
    price_inr bigint NOT NULL CHECK (price_inr > 0),
    price_verified_at timestamptz,
    possession text,
    amenities text[] NOT NULL DEFAULT '{}',
    purposes text[] NOT NULL DEFAULT '{live_in,investment}',
    published boolean NOT NULL DEFAULT false,
    available boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    UNIQUE (org_id, external_ref)
);
CREATE INDEX ON properties (org_id, lower(city)) WHERE published AND available;

CREATE TABLE calls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    customer_id uuid,
    lead_id uuid,
    telephony_provider text NOT NULL,
    provider_call_id text NOT NULL,
    direction text NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    voice_provider text NOT NULL,
    voice_model text NOT NULL,
    status text NOT NULL DEFAULT 'in_progress'
        CHECK (status IN ('in_progress', 'completed', 'failed')),
    end_reason text,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    metrics jsonb,
    usage jsonb,
    UNIQUE (org_id, id),
    UNIQUE (telephony_provider, provider_call_id),
    FOREIGN KEY (org_id, customer_id) REFERENCES customers (org_id, id),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id)
);
CREATE INDEX ON calls (org_id, started_at DESC);
CREATE INDEX ON calls (org_id, lead_id);

CREATE TABLE transcript_turns (
    org_id uuid NOT NULL,
    call_id uuid NOT NULL,
    seq int NOT NULL,
    speaker text NOT NULL CHECK (speaker IN ('caller', 'agent')),
    text text NOT NULL,
    start_ms int,
    PRIMARY KEY (call_id, seq),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);

CREATE TABLE tool_invocations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    call_id uuid NOT NULL,
    provider_tool_call_id text NOT NULL,
    name text NOT NULL,
    arguments jsonb NOT NULL,
    result jsonb NOT NULL,
    duration_ms int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (call_id, provider_tool_call_id),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);

-- Opening hours for site visits, in the organisation's timezone. 0 is Monday.
CREATE TABLE visit_hours (
    org_id uuid NOT NULL REFERENCES organizations (id),
    weekday int NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    opens time NOT NULL,
    closes time NOT NULL CHECK (closes > opens),
    PRIMARY KEY (org_id, weekday)
);

CREATE TABLE visits (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    lead_id uuid NOT NULL,
    property_id uuid NOT NULL,
    assigned_user_id uuid NOT NULL,
    call_id uuid,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
    status text NOT NULL DEFAULT 'booked'
        CHECK (status IN ('booked', 'cancelled', 'attended', 'no_show')),
    reference text NOT NULL,
    idempotency_key text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    UNIQUE (org_id, reference),
    UNIQUE (org_id, idempotency_key),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id),
    FOREIGN KEY (org_id, property_id) REFERENCES properties (org_id, id),
    FOREIGN KEY (org_id, assigned_user_id) REFERENCES users (org_id, id),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id),
    -- The database, not the app, makes double-booking a person impossible.
    CONSTRAINT visits_no_overlap EXCLUDE USING gist (
        assigned_user_id WITH =, tstzrange(starts_at, ends_at) WITH &&
    ) WHERE (status = 'booked')
);
CREATE INDEX ON visits (org_id, starts_at);

CREATE TABLE followups (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    lead_id uuid NOT NULL,
    call_id uuid,
    kind text NOT NULL CHECK (kind IN ('human_requested', 'confirm_details', 'callback')),
    reason text NOT NULL,
    due_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'suppressed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id),
    FOREIGN KEY (org_id, call_id) REFERENCES calls (org_id, id)
);
CREATE INDEX ON followups (org_id, status, due_at);

CREATE TABLE activities (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id uuid NOT NULL,
    lead_id uuid NOT NULL,
    actor_type text NOT NULL CHECK (actor_type IN ('user', 'ai', 'system')),
    actor_user_id uuid,
    kind text NOT NULL,
    summary text NOT NULL,
    data jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, lead_id) REFERENCES leads (org_id, id),
    FOREIGN KEY (org_id, actor_user_id) REFERENCES users (org_id, id)
);
CREATE INDEX ON activities (org_id, lead_id, created_at DESC);

CREATE TABLE audit_logs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES organizations (id),
    actor_user_id uuid,
    action text NOT NULL,
    target_type text NOT NULL,
    target_id text,
    data jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON audit_logs (org_id, created_at DESC);

-- Tenant isolation. With no tenant set, current_org() is NULL and every table reads as empty.
CREATE FUNCTION current_org() RETURNS uuid LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.org_id', true), '')::uuid $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['phone_lines', 'users', 'sessions', 'customers', 'leads',
        'properties', 'calls', 'transcript_turns', 'tool_invocations', 'visit_hours', 'visits',
        'followups', 'activities', 'audit_logs']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant ON %I USING (org_id = current_org())
                        WITH CHECK (org_id = current_org())', t);
    END LOOP;
END $$;
ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON organizations USING (id = current_org()) WITH CHECK (id = current_org());

GRANT USAGE ON SCHEMA public TO app_user;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO app_user;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO app_user;
-- History cannot be rewritten by the app, and it cannot create or move tenants.
REVOKE UPDATE ON activities, audit_logs, transcript_turns, tool_invocations FROM app_user;
REVOKE INSERT, UPDATE ON organizations, phone_lines FROM app_user;
GRANT UPDATE (name, agent_name, visit_minutes, price_fresh_days) ON organizations TO app_user;
GRANT DELETE ON visit_hours TO app_user;
REVOKE ALL ON alembic_version FROM app_user;

-- The only lookups allowed before the tenant is known. Each returns the bare minimum.
CREATE FUNCTION auth_user_by_email(p_email text)
    RETURNS TABLE (user_id uuid, org_id uuid, password_hash text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT id, users.org_id, users.password_hash FROM users
          WHERE email = lower(p_email) AND active $$;

CREATE FUNCTION auth_session(p_token_hash bytea)
    RETURNS TABLE (user_id uuid, org_id uuid, role text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT u.id, u.org_id, u.role FROM sessions s JOIN users u ON u.id = s.user_id
          WHERE s.token_hash = p_token_hash AND s.revoked_at IS NULL
            AND s.expires_at > now() AND u.active $$;

CREATE FUNCTION org_for_line(p_e164 text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS $$ SELECT org_id FROM phone_lines WHERE e164 = p_e164 $$;

REVOKE ALL ON FUNCTION auth_user_by_email(text), auth_session(bytea), org_for_line(text)
    FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_user_by_email(text), auth_session(bytea), org_for_line(text)
    TO app_user;
