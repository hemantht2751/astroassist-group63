import re
from datetime import date, time, timedelta
from decimal import Decimal


MONTHS = {
    name: number
    for number, name in enumerate(
        ("january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"),
        1,
    )
}
MONTHS.update({name[:3]: number for name, number in MONTHS.items()})
MONTH_PATTERN = "|".join(MONTHS)
DATE_PATTERN = re.compile(
    rf"\b(?:today|tonight|tomorrow|\d{{4}}-\d{{1,2}}-\d{{1,2}}|"
    rf"\d{{1,4}}/\d{{1,2}}(?:/\d{{2,4}})?|"
    rf"(?:{MONTH_PATTERN})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}}\b)?|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{MONTH_PATTERN})(?:,?\s+\d{{4}}\b)?)\b"
)
TIME_PATTERN = re.compile(r"\b(?:noon|midnight|\d{1,2}:\d{1,2}(?:\s*[ap]\.?m\.?)?|\d{1,2}\s*[ap]\.?m\.?)\b")
TIME_RANGE_PATTERN = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:to|-|–|—|until|till)\s*"
    r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b"
)
NON_LOCAL_TIMEZONE = re.compile(r"\b(?:utc|gmt|[epcm][ds]t|cet|cest)\b|[+-]\d{2}:\d{2}\b")
NUMBER_WORDS = dict(zip(
    ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
     "nine", "ten", "eleven", "twelve"),
    range(13),
))
DURATION_PATTERN = re.compile(
    rf"(?<![\w\d.])(-?\d+(?:\.\d+)?|(?:{'|'.join(NUMBER_WORDS)}|an?)\b)\s*"
    r"(hours?|hrs?|h|minutes?|mins?|m)\b"
)


def normalize_text(text):
    return " ".join(text.casefold().split()) if isinstance(text, str) else ""


def extract_entities(user_message, known_entities):
    text = normalize_text(user_message)
    extracted = {}
    for category, values in known_entities.items():
        matches = []
        for value in values:
            phrase = normalize_text(value)
            if phrase and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
                matches.append(value)
        if matches:
            extracted[category] = matches
    return extracted


def parse_date(text, today):
    matches = set(DATE_PATTERN.findall(text))
    if not matches:
        return None
    if len(matches) == 1:
        value = matches.pop()
        if value in {"today", "tonight", "tomorrow"}:
            return today + timedelta(days=int(value == "tomorrow"))
        try:
            if value[0:4].isdigit() and "-" in value:
                return date.fromisoformat(value)
            parts = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", value).replace(",", "").split()
            if len(parts) in {2, 3}:
                first, second, *year = parts
                month, day = (first, second) if first in MONTHS else (second, first)
                result = date(int(year[0]) if year else today.year, MONTHS[month], int(day))
                return result
        except (ValueError, KeyError):
            pass
    raise ValueError("Please give one valid date, such as tonight or YYYY-MM-DD.")


def parse_time(text):
    matches = set(TIME_PATTERN.findall(text))
    if not matches:
        if re.search(r"\bat\s+\d{1,2}\b(?![-:\d])", text):
            raise ValueError("Please give a time with AM or PM, or use HH:MM.")
        return None
    if len(matches) == 1:
        if NON_LOCAL_TIMEZONE.search(text):
            raise ValueError("Please give the time in the observatory’s local timezone.")
        value = matches.pop().replace(".", "").replace(" ", "")
        if value in {"noon", "midnight"}:
            return time(12 if value == "noon" else 0)
        meridiem = value[-2:] if value.endswith(("am", "pm")) else ""
        digits = value[:-2] if meridiem else value
        hour, _, minute = digits.partition(":")
        try:
            hour = int(hour)
            if meridiem:
                if not 1 <= hour <= 12:
                    raise ValueError
                hour = hour % 12 + (12 if meridiem == "pm" else 0)
            if minute and len(minute) != 2:
                raise ValueError
            return time(hour, int(minute or 0))
        except ValueError:
            pass
    raise ValueError("Please give one valid time, such as 9 PM or 21:00.")


def find_time_range(text):
    # Date components such as 12-05 must never be parsed as a time range.
    without_dates = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    ranges = list(TIME_RANGE_PATTERN.finditer(without_dates))
    if len(ranges) == 1 and len(TIME_PATTERN.findall(without_dates)) <= 2:
        return ranges[0]
    return None


def _range_clock(hour, minute, meridiem):
    hour = int(hour)
    if meridiem:
        if not 1 <= hour <= 12:
            raise ValueError("Use a valid AM or PM time.")
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    return time(hour, int(minute or 0))


def time_range_clocks(match):
    first, first_minute, first_meridiem, last, last_minute, last_meridiem = match.groups()
    if not (first_meridiem or last_meridiem or (first_minute and last_minute)):
        raise ValueError("Give the time range with AM or PM, or use HH:MM.")
    outside_range = match.string[:match.start()] + " " + match.string[match.end():]
    if NON_LOCAL_TIMEZONE.search(outside_range):
        raise ValueError("Please give the time in the observatory’s local timezone.")
    return (
        _range_clock(first, first_minute, first_meridiem or last_meridiem),
        _range_clock(last, last_minute, last_meridiem or first_meridiem),
    )


def parse_duration(text):
    matches = list(DURATION_PATTERN.finditer(text))
    if not matches:
        if re.search(r"\bfor\s+[^?!.]{1,40}\b(?:hours?|minutes?)\b", text):
            raise ValueError("Please give a duration in minutes or hours, such as 30 minutes.")
        return None
    if len(matches) > 2:
        raise ValueError("Please give one duration, such as 90 minutes.")
    if len(matches) == 2 and text[matches[0].end():matches[1].start()].strip() not in {"", "and"}:
        raise ValueError("Please give one duration, such as 90 minutes.")
    total = Decimal(0)
    units = set()
    for match in matches:
        quantity, unit = match.groups()
        unit = unit[0]
        if unit in units or len(quantity) > 9:
            raise ValueError("Please give one duration, such as 90 minutes.")
        units.add(unit)
        number = NUMBER_WORDS.get(quantity, 1) if quantity.isalpha() else Decimal(quantity)
        if number <= 0:
            raise ValueError("The duration must be a positive number of minutes.")
        total += number * (60 if unit == "h" else 1)
    if total != total.to_integral_value():
        raise ValueError("Please use a duration in whole minutes.")
    return int(total)


def parse_slot(text, today):
    entities, issues = {}, {}
    for field, parser in (
        ("date", lambda: parse_date(text, today)),
        ("time", lambda: parse_time(text)),
        ("duration_minutes", lambda: parse_duration(text)),
    ):
        try:
            value = parser()
            if value is not None:
                entities[field] = value
        except ValueError as error:
            issues[field] = str(error)
    if entities.get("time") == time.min and re.search(r"\btonight\b", text) and "date" in entities:
        entities["date"] += timedelta(days=1)
    return entities, issues


def update_slot(draft, request):
    for field in ("date", "time", "duration_minutes"):
        if field in request.issues:
            draft.pop(field, None)
        elif field in request.entities:
            draft[field] = request.entities[field]
