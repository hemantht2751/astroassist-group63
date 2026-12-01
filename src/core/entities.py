def normalize_text(text):
    """
    Normalize text for consistent entity matching.
    """

    if not isinstance(text, str):
        return ""

    return " ".join(text.lower().strip().split())


def extract_entities(user_message, known_entities):
    """
    Extract known entities mentioned in a user message.

    Args:
        user_message: Text provided by the user.
        known_entities: Dictionary containing entity categories
                        and their known values.

    Returns:
        Dictionary containing matched entities.
    """

    normalized_message = normalize_text(user_message)

    extracted = {}

    for category, values in known_entities.items():

        matches = []

        for value in values:

            normalized_value = normalize_text(value)

            if normalized_value and normalized_value in normalized_message:
                matches.append(value)

        if matches:
            extracted[category] = matches

    return extracted
