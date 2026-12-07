from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from sqlite3 import Connection

from src.core.contracts import RuleResult
from src.core.database import get_db_connection
from src.core.time_slots import Interval


TELESCOPE_TYPES = ("optical", "reflector", "refractor", "radio", "solar", "infrared")


@dataclass(frozen=True)
class EquipmentRequirements:
    equipment: tuple[str, ...] = ()
    target_category: str | None = None


def telescope_data(row):
    telescope = dict(row)
    for field in ("supported_equipment", "supported_targets"):
        telescope[field] = [item.strip() for item in telescope[field].split(",") if item.strip()]
    telescope["code"] = f"T{telescope['id']:02d}"
    return telescope


def catalog(connection):
    rows = connection.execute("SELECT * FROM telescopes ORDER BY id")
    return [telescope_data(row) for row in rows]


def is_operational(telescope):
    return (
        telescope["operational_status"] == "operational"
        and telescope["availability_status"] == "available"
    )


def is_compatible(telescope, requirements):
    equipment = {item.casefold() for item in telescope["supported_equipment"]}
    categories = {item.casefold() for item in telescope["supported_targets"]}
    return (
        all(item.strip().casefold() in equipment for item in requirements.equipment)
        and (
            requirements.target_category is None
            or requirements.target_category.strip().casefold() in categories
        )
    )


def search_telescopes(telescopes, requirements, *, types=(), aperture=None, operational_only=False):
    types = set(types)
    if "optical" in types:
        types.update(("reflector", "refractor"))
    return [
        item for item in telescopes
        if (not types or item["telescope_type"] in types)
        and (aperture is None or aperture[0](item["aperture_mm"], aperture[1]))
        and (not operational_only or is_operational(item))
        and is_compatible(item, requirements)
    ]


def check_equipment(
    telescope_id: int,
    requirements: EquipmentRequirements,
    start_utc: datetime | None = None,
    end_utc: datetime | None = None,
    *,
    connection: Connection | None = None,
) -> RuleResult:
    interval = None
    if start_utc is not None or end_utc is not None:
        if start_utc is None or end_utc is None:
            return RuleResult(False, "INVALID_SLOT")
        try:
            interval = Interval(start_utc, end_utc)
        except ValueError:
            return RuleResult(False, "INVALID_SLOT")

    with (get_db_connection() if connection is None else nullcontext(connection)) as db:
        row = db.execute("SELECT * FROM telescopes WHERE id = ?", (telescope_id,)).fetchone()
        if row is None:
            return RuleResult(False, "TELESCOPE_NOT_FOUND")
        telescope = telescope_data(row)
        if not is_operational(telescope):
            return RuleResult(False, "EQUIPMENT_UNAVAILABLE")
        if not is_compatible(telescope, requirements):
            return RuleResult(False, "INCOMPATIBLE_EQUIPMENT")
        if interval:
            start, end = interval.sql_bounds()
            maintenance = db.execute(
                """
                SELECT 1 FROM maintenance_windows
                WHERE telescope_id = ? AND start_utc < ? AND end_utc > ?
                LIMIT 1
                """,
                (telescope_id, end, start),
            ).fetchone()
            if maintenance:
                return RuleResult(False, "EQUIPMENT_UNAVAILABLE")
        return RuleResult(True)
