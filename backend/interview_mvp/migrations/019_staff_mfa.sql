-- Staff sign-in hardening for hosted use: an authenticator (TOTP) secret, the last accepted time step (so a code
-- cannot be replayed), and a disabled marker so an account can be switched off at once without deleting its history.
ALTER TABLE staff ADD COLUMN totp_secret TEXT;
ALTER TABLE staff ADD COLUMN totp_last_step INTEGER;
ALTER TABLE staff ADD COLUMN disabled_at TEXT;
