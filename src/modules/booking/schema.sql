CREATE TABLE IF NOT EXISTS reservations (
    booking_id      TEXT PRIMARY KEY,
    telescope_id    TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    observer_name   TEXT NOT NULL,
    start_time      TEXT NOT NULL,
    end_time        TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'CONFIRMED'
                    CHECK (status IN ('CONFIRMED', 'CANCELLED', 'RESCHEDULED')),
    notes           TEXT DEFAULT '',
    created_at      TEXT NOT NULL,
    owner_id        TEXT,
    equipment       TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS idx_reservations_slot
ON reservations (telescope_id, status, start_time, end_time);
