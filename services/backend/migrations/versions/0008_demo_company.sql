-- Marks a company made for a reviewer: docs/demo-pack.md.
-- The app's role already reads the whole table, and may update only the columns named in 0001, so
-- it cannot set this.
ALTER TABLE organizations ADD COLUMN is_demo boolean NOT NULL DEFAULT false;
