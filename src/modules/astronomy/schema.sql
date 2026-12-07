CREATE TABLE IF NOT EXISTS astronomical_objects (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    category TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS target_aliases (
    alias TEXT PRIMARY KEY NOT NULL COLLATE NOCASE,
    target_id TEXT NOT NULL REFERENCES astronomical_objects(id)
);

CREATE TABLE IF NOT EXISTS visibility_windows (
    target_id TEXT NOT NULL REFERENCES astronomical_objects(id),
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL CHECK (start_utc < end_utc),
    PRIMARY KEY (target_id, start_utc, end_utc)
);
