from datetime import date, time

from src.core.database import get_db_connection
from src.core.time_slots import DEMO_DATE, Interval, local_datetime

def seed_telescopes():
    """
    Insert sample telescope records into the database.

    INSERT OR IGNORE prevents duplicate records when
    the application is restarted.
    """

    telescopes = [
        (
            "Hubble Sample Telescope",
            "reflector",
            "Low Earth Orbit",
            2400,
            "CCD Camera,Spectrometer",
            "Planets,Nebulae,Galaxies",
            "operational",
            "available"
        ),
        (
            "Radio Telescope Alpha",
            "radio",
            "Pune",
            25000,
            "Radio Receiver,Spectrometer",
            "Pulsars,Galaxies,Radio Sources",
            "operational",
            "available"
        ),
        (
            "Newtonian Reflector",
            "reflector",
            "Bengaluru",
            200,
            "CCD Camera,Barlow Lens",
            "Moon,Planets,Nebulae",
            "operational",
            "available"
        ),
        (
            "Solar Observation Telescope",
            "solar",
            "Jaipur",
            150,
            "Solar Filter,H-alpha Filter",
            "Sun",
            "operational",
            "available"
        ),
        (
            "Deep Sky Telescope",
            "reflector",
            "Ladakh",
            400,
            "CCD Camera,Autoguider",
            "Nebulae,Galaxies,Star Clusters",
            "operational",
            "available"
        ),
        (
            "Infrared Telescope",
            "infrared",
            "Ladakh",
            800,
            "Infrared Camera,Cryogenic Detector",
            "Nebulae,Galaxies,Star Forming Regions",
            "maintenance",
            "unavailable"
        ),
        (
            "Refractor Telescope",
            "refractor",
            "Chennai",
            100,
            "CCD Camera,Barlow Lens",
            "Moon,Planets,Double Stars",
            "operational",
            "available"
        ),
        (
            "Large Radio Array",
            "radio",
            "Pune",
            45000,
            "Radio Receiver,Interferometer",
            "Pulsars,Radio Galaxies,Radio Sources",
            "operational",
            "available"
        ),
        (
            "Portable Telescope",
            "refractor",
            "Hyderabad",
            80,
            "Eyepiece,Barlow Lens",
            "Moon,Planets",
            "inactive",
            "unavailable"
        ),
        (
            "Research Telescope X",
            "reflector",
            "Ladakh",
            600,
            "CCD Camera,Spectrometer,Autoguider",
            "Planets,Nebulae,Galaxies,Star Clusters",
            "operational",
            "available"
        )
    ]

    with get_db_connection() as connection:
        connection.executemany(
            """
            INSERT OR IGNORE INTO telescopes (
                name,
                telescope_type,
                location,
                aperture_mm,
                supported_equipment,
                supported_targets,
                operational_status,
                availability_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            telescopes
        )


def seed_maintenance():
    legacy_interval = Interval(
        local_datetime(date(2026, 12, 5), time(20, 30)),
        local_datetime(date(2026, 12, 5), time(21, 30)),
    )
    interval = Interval(
        local_datetime(DEMO_DATE, time(20, 30)),
        local_datetime(DEMO_DATE, time(21, 30)),
    )
    with get_db_connection() as connection:
        connection.execute(
            """
            DELETE FROM maintenance_windows
            WHERE telescope_id = (SELECT id FROM telescopes WHERE name = ?)
              AND start_utc = ? AND end_utc = ?
            """,
            ("Research Telescope X", *legacy_interval.sql_bounds()),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO maintenance_windows (telescope_id, start_utc, end_utc)
            SELECT id, ?, ? FROM telescopes WHERE name = ?
            """,
            (*interval.sql_bounds(), "Research Telescope X"),
        )
