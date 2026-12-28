-- Property images and demo listings: docs/crm-completion.md, sections 1 to 3.

ALTER TABLE properties ADD COLUMN is_demo boolean NOT NULL DEFAULT false;

-- The pictures themselves are files under DATA_DIR, named from these ids.
CREATE TABLE property_images (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations (id),
    property_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('photo', 'floor_plan')),
    caption text CHECK (char_length(caption) <= 120),
    is_drawing boolean NOT NULL DEFAULT false,
    width int NOT NULL CHECK (width > 0),
    height int NOT NULL CHECK (height > 0),
    position int NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    FOREIGN KEY (org_id, property_id) REFERENCES properties (org_id, id)
);
CREATE INDEX ON property_images (org_id, property_id, position);

ALTER TABLE property_images ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON property_images USING (org_id = current_org())
    WITH CHECK (org_id = current_org());

GRANT SELECT, INSERT, DELETE ON property_images TO app_user;
GRANT UPDATE (position) ON property_images TO app_user;
