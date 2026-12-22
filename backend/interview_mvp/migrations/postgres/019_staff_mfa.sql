-- PostgreSQL translation of SQLite migration 019 (staff MFA and account disabling). Same columns, same order.
ALTER TABLE staff ADD COLUMN totp_secret TEXT;
ALTER TABLE staff ADD COLUMN totp_last_step BIGINT;
ALTER TABLE staff ADD COLUMN disabled_at TEXT;
