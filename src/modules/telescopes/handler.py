import operator
import re

from src.core.contracts import ChatResult
from src.core.entities import extract_entities, update_slot
from src.core.time_slots import requested_interval, window_data
from src.modules.astronomy.service import get_target
from src.modules.telescopes.service import (
    TELESCOPE_TYPES,
    EquipmentRequirements,
    check_equipment,
    search_telescopes,
)

APERTURE_COMPARISONS = {
    "at least": operator.ge,
    "at most": operator.le,
    "under": operator.lt,
    "over": operator.gt,
}
EQUIPMENT_PROMPT = "Which equipment do you need? Try CCD Camera, Spectrometer, or Radio Receiver."


def match_telescopes(message, telescopes):
    names = {item["name"]: item["id"] for item in telescopes}
    matches = extract_entities(message, {"name": names}).get("name", ())
    numbers = re.findall(r"\b(?:telescope\s+|t\s*|select\s+)(\d{1,10})\b", message)
    return sorted({names[name] for name in matches} | {int(number) for number in numbers})


def reply(status, message, data=None, error_code=None):
    return ChatResult("telescopes", status, message, {"simulated": True, **(data or {})}, error_code)


def describe(telescope):
    equipment = ", ".join(telescope["supported_equipment"])
    return (
        f"{telescope['code']} {telescope['name']} is a {telescope['aperture_mm']:g} mm "
        f"{telescope['telescope_type']}. Equipment: {equipment}. "
        f"Catalog status: {telescope['operational_status']}, {telescope['availability_status']}."
    )


def equipment_names(telescopes):
    return sorted({value for telescope in telescopes for value in telescope["supported_equipment"]})


def criteria(message, telescopes, target):
    known_equipment = equipment_names(telescopes)
    categories = sorted({value for telescope in telescopes for value in telescope["supported_targets"]})
    found = extract_entities(message, {
        "equipment": known_equipment, "category": categories, "type": TELESCOPE_TYPES,
    })
    measurement = re.search(
        r"\b(?:(at least|at most|under|over)\s+)?(\d{1,6}(?:\.\d+)?)\s*mm\b",
        message,
    )
    equipment = tuple(found.get("equipment", ()))
    category = target["category"] if target else next(iter(found.get("category", ())), None)
    clause = re.search(r"\b(?:with|using|use|supports?)\s+(.+?)(?=\s+(?:at|for|on|today|tonight|tomorrow)\b|$)", message)
    if clause and not measurement:
        supported = {"equipment": (*known_equipment, *categories)}
        segments = re.split(r"\s+and\s+|,\s*", clause.group(1))
        if any(not extract_entities(segment, supported) for segment in segments):
            raise ValueError(EQUIPMENT_PROMPT)
    aperture = None
    if measurement:
        comparison, size = measurement.groups()
        aperture = APERTURE_COMPARISONS.get(comparison, operator.eq), float(size)
    return (
        EquipmentRequirements(equipment, category),
        found.get("type", ()),
        aperture,
        bool(re.search(r"\b(?:available|operational)\b", message)),
    )


def structured_criteria(filters, telescopes, target):
    equipment = tuple(filters.get("equipment", ()))
    known_equipment = {name.casefold() for name in equipment_names(telescopes)}
    if any(item.strip().casefold() not in known_equipment for item in equipment):
        raise ValueError(EQUIPMENT_PROMPT)
    category = target["category"] if target else filters.get("target_category")
    types = (filters["telescope_type"],) if "telescope_type" in filters else ()
    aperture = None
    if "aperture_mm" in filters:
        aperture = APERTURE_COMPARISONS.get(filters.get("aperture_comparison"), operator.eq), filters["aperture_mm"]
    return EquipmentRequirements(equipment, category), types, aperture, filters.get("operational_only", False)


def handle(request, context, connection, now, telescopes):
    intent = request.intent
    if "telescope_id" in request.issues:
        context.pop("telescope_id", None)
        return reply("NEEDS_INPUT", request.issues["telescope_id"])
    if "telescope_id" in request.entities:
        if context.get("telescope_id") not in {None, request.entities["telescope_id"]}:
            context["slot"].clear()
        context["telescope_id"] = request.entities["telescope_id"]
    if "target" in request.issues:
        return reply("NEEDS_INPUT", request.issues["target"])
    target = get_target(connection, request.entities.get("target"))
    filters = request.entities.get("filters")
    try:
        if filters is None:
            requirements, types, aperture, operational_only = criteria(request.message, telescopes, target)
        else:
            requirements, types, aperture, operational_only = structured_criteria(filters, telescopes, target)
    except ValueError as error:
        return reply("NEEDS_INPUT", str(error))

    fields = context["slot"]
    if intent == "LIST_TELESCOPES":
        update_slot(fields, request)
        if any((requirements.equipment, requirements.target_category, types, aperture, operational_only)):
            fields["filters"] = requirements, types, aperture, operational_only
        requirements, types, aperture, operational_only = fields.get(
            "filters", (requirements, types, aperture, operational_only),
        )
        results = search_telescopes(
            telescopes, requirements, types=types, aperture=aperture, operational_only=operational_only,
        )
        if request.issues:
            return reply("NEEDS_INPUT", next(iter(request.issues.values())))
        if any(field in fields for field in ("date", "time", "duration_minutes")):
            try:
                interval = requested_interval(fields, now)
            except ValueError as error:
                return reply("NEEDS_INPUT", str(error))
            results = [
                item for item in results
                if check_equipment(item["id"], requirements, interval.start, interval.end, connection=connection).ok
            ]
        if len(results) == 1:
            context["telescope_id"] = results[0]["id"]
        else:
            context.pop("telescope_id", None)
        if not results:
            return reply("COMPLETED", "No telescope in the demo catalog matches those filters.", {"telescopes": []})
        names = ", ".join(f"{item['code']} {item['name']}" for item in results)
        message = f"Demo catalog matches: {names}. Ask for a telescope's specifications by code or name."
        return reply("COMPLETED", message, {"telescopes": results})

    if intent == "CHECK_EQUIPMENT":
        update_slot(fields, request)
        if (filters or {}).get("operational_only") or re.search(r"\bavailable\b", request.message):
            fields.pop("requirements", None)
        if requirements.equipment or requirements.target_category:
            fields["requirements"] = requirements
    telescope = next((item for item in telescopes if item["id"] == context.get("telescope_id")), None)
    if telescope is None:
        if "telescope_id" in request.entities:
            context.pop("telescope_id", None)
            return reply("REJECTED", "That telescope code isn’t in the demo catalog.", error_code="TELESCOPE_NOT_FOUND")
        return reply("NEEDS_INPUT", "Which telescope? Give its code or name, such as T03.")
    if intent == "GET_TELESCOPE":
        return reply("COMPLETED", describe(telescope), {"telescope": telescope})

    requirements = fields.get("requirements", requirements)
    for field in ("date", "time", "duration_minutes"):
        if field in request.issues:
            return reply("NEEDS_INPUT", request.issues[field])
    interval = None
    if any(field in fields for field in ("date", "time", "duration_minutes")):
        try:
            interval = requested_interval(fields, now)
        except ValueError as error:
            return reply("NEEDS_INPUT", str(error))

    if interval:
        result = check_equipment(telescope["id"], requirements, interval.start, interval.end, connection=connection)
    else:
        result = check_equipment(telescope["id"], requirements, connection=connection)
    data = {"telescope": telescope, "eligible": result.ok}
    if interval:
        data["observation"] = window_data(interval)
    if result.ok:
        period = " for those times" if interval else " for a catalog check"
        return reply("COMPLETED", f"{telescope['name']} passes the demo equipment check{period}.", data)
    messages = {
        "EQUIPMENT_UNAVAILABLE": f"{telescope['name']} is unavailable due to its catalog status or maintenance.",
        "INCOMPATIBLE_EQUIPMENT": f"{telescope['name']} doesn't support the requested equipment or target category.",
    }
    return reply("REJECTED", messages[result.error_code], data, result.error_code)
