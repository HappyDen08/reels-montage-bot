CREATE SCHEMA IF NOT EXISTS reels;

CREATE TABLE IF NOT EXISTS reels.jobs (
    id bigserial PRIMARY KEY,
    chat_id bigint NOT NULL,
    template text NOT NULL,
    status text NOT NULL,
    caption text,
    attempts integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS reels.settings (
    key text PRIMARY KEY,
    value text NOT NULL
);
