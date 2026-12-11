
CREATE TABLE IF NOT EXISTS telescopes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    name TEXT NOT NULL UNIQUE,

    telescope_type TEXT NOT NULL,

    location TEXT NOT NULL,

    aperture_mm REAL NOT NULL CHECK (aperture_mm > 0),

    supported_equipment TEXT NOT NULL,

    supported_targets TEXT NOT NULL,

    operational_status TEXT NOT NULL
        CHECK (
            operational_status IN (
                'operational',
                'maintenance',
                'inactive'
            )
        ),

    availability_status TEXT NOT NULL
        CHECK (
            availability_status IN (
                'available',
                'unavailable'
            )
        ),

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);


-- Indexes improve telescope search performance.

CREATE INDEX IF NOT EXISTS idx_telescope_name
ON telescopes(name);

CREATE INDEX IF NOT EXISTS idx_telescope_type
ON telescopes(telescope_type);

CREATE INDEX IF NOT EXISTS idx_telescope_location
ON telescopes(location);

CREATE INDEX IF NOT EXISTS idx_telescope_availability
ON telescopes(availability_status);

CREATE TABLE IF NOT EXISTS maintenance_windows (
    telescope_id INTEGER NOT NULL REFERENCES telescopes(id),
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL CHECK (start_utc < end_utc),
    PRIMARY KEY (telescope_id, start_utc, end_utc)
);
