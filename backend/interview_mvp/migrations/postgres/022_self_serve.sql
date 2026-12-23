-- Free trials started on the website, and upgrades that hiring teams ask for.
-- The email domain a company signed up with. Unique, so a company gets one trial even if two people confirm at once.
ALTER TABLE customers ADD COLUMN signup_domain TEXT;
CREATE UNIQUE INDEX customers_signup_domain ON customers(signup_domain);

-- One row per trial request, removed after a day. The company and account are created only once the emailed link is used.
CREATE TABLE trial_requests (
    id TEXT PRIMARY KEY,
    token_digest TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    company TEXT NOT NULL,
    email TEXT NOT NULL,
    totp_secret TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    used_at DOUBLE PRECISION
);
CREATE INDEX trial_requests_email ON trial_requests(email);

-- What a hiring team asked for, at the list price they were shown. The owner's change of offer answers it.
CREATE TABLE offer_requests (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id) DEFERRABLE INITIALLY IMMEDIATE,
    staff_id TEXT NOT NULL REFERENCES staff(id) DEFERRABLE INITIALLY IMMEDIATE,
    offer TEXT NOT NULL,
    base_cents INTEGER NOT NULL CHECK (base_cents >= 0),
    extra_cents INTEGER NOT NULL CHECK (extra_cents >= 0),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'approved', 'changed', 'declined', 'cancelled')),
    answer TEXT,
    closed_at TEXT
);
CREATE INDEX offer_requests_opening ON offer_requests(opening_id, created_at);
CREATE UNIQUE INDEX offer_requests_open ON offer_requests(opening_id) WHERE status = 'open';
