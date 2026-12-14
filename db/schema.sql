-- Production schema (Supabase / PostgreSQL). Same rules as app/db.py.

CREATE TABLE listings (
    id         bigint PRIMARY KEY,
    title      text    NOT NULL,
    city       text    NOT NULL,
    price_eur  integer NOT NULL CHECK (price_eur > 0)
);

CREATE TABLE leads (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone       text NOT NULL UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Webhook retries from Meta cannot create duplicates.
CREATE TABLE messages (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id   text   NOT NULL UNIQUE,
    lead_id      bigint NOT NULL REFERENCES leads(id) ON DELETE RESTRICT,
    body         text   NOT NULL,
    received_at  timestamptz NOT NULL DEFAULT now()
);

-- One booking per listing and slot: the database, not the code, prevents double booking.
CREATE TABLE viewings (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    listing_id  bigint NOT NULL REFERENCES listings(id) ON DELETE RESTRICT,
    lead_id     bigint NOT NULL REFERENCES leads(id)    ON DELETE RESTRICT,
    slot        timestamptz NOT NULL,
    UNIQUE (listing_id, slot)
);

-- "Show me all viewings of this lead" without scanning the whole table.
CREATE INDEX idx_viewings_lead ON viewings (lead_id);
