"""Validation of service-specific request form answers.

A service declares the fields it needs through ``Service.form_fields``.
Each entry describes one field::

    {
        "key": "quantity",
        "label": "Quantity",
        "type": "number",
        "required": True,
        "min": 1,
        "max": 20,
    }

``key`` may also be supplied as ``name`` so existing catalogue data keeps
working. A field without a ``required`` flag is treated as required, because
the purpose of the form is to give the service team everything it needs.
"""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation


TEXT_TYPES = {
    "text",
    "string",
    "textarea",
    "email",
    "tel",
    "phone",
    "url",
}

NUMBER_TYPES = {
    "number",
    "integer",
    "decimal",
    "currency",
}

DATE_TYPES = {
    "date",
    "datetime",
    "datetime-local",
}

BOOLEAN_TYPES = {
    "checkbox",
    "boolean",
    "switch",
}

SELECT_TYPES = {
    "select",
    "dropdown",
    "radio",
}

MULTI_SELECT_TYPES = {
    "multiselect",
    "multi-select",
    "checkboxes",
}

# Attachments are uploaded through the separate attachments field.
FILE_TYPES = {
    "file",
    "image",
    "attachment",
}

TRUE_VALUES = {"true", "1", "yes", "on", "checked"}
FALSE_VALUES = {"false", "0", "no", "off", "unchecked"}


def field_key(field):
    """Return the identifier used to match a submitted answer."""
    for candidate in ("key", "name", "id"):
        value = field.get(candidate)

        if isinstance(value, str) and value.strip():
            return value.strip()

    return None


def field_label(field, key):
    label = field.get("label")

    if isinstance(label, str) and label.strip():
        return label.strip()

    return key.replace("_", " ").capitalize()


def option_values(field):
    """Return the allowed values for a select field without labels."""
    values = []

    for option in field.get("options") or []:
        if isinstance(option, dict):
            value = option.get("value", option.get("key"))
        else:
            value = option

        if value is not None:
            values.append(value)

    return values


def is_missing(value):
    if value is None or value is False:
        return True

    if isinstance(value, str) and not value.strip():
        return True

    if isinstance(value, (list, tuple, dict)) and not value:
        return True

    return False


def _as_number(value):
    if isinstance(value, bool):
        raise InvalidOperation

    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))

    if isinstance(value, str):
        return Decimal(value.strip())

    raise InvalidOperation


def _as_date(value):
    if not isinstance(value, str):
        raise ValueError

    text = value.strip()

    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return datetime.combine(date.fromisoformat(text), datetime.min.time())


def _as_boolean(value):
    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        lowered = value.strip().lower()

        if lowered in TRUE_VALUES:
            return True

        if lowered in FALSE_VALUES:
            return False

    raise ValueError


def _validate_text(field, label, value):
    if not isinstance(value, str):
        return [f"{label} must be text."]

    errors = []
    text = value.strip()
    min_length = field.get("min_length", field.get("minLength"))
    max_length = field.get("max_length", field.get("maxLength"))

    if isinstance(min_length, int) and len(text) < min_length:
        errors.append(f"{label} must be at least {min_length} characters.")

    if isinstance(max_length, int) and len(text) > max_length:
        errors.append(f"{label} must be at most {max_length} characters.")

    if field.get("type") == "email" and "@" not in text:
        errors.append(f"Enter a valid email address for {label}.")

    return errors


def _validate_number(field, label, value):
    try:
        number = _as_number(value)
    except (InvalidOperation, ValueError):
        return [f"{label} must be a number."]

    errors = []
    minimum = field.get("min", field.get("minimum"))
    maximum = field.get("max", field.get("maximum"))

    try:
        if minimum is not None and number < _as_number(minimum):
            errors.append(f"{label} must be at least {minimum}.")

        if maximum is not None and number > _as_number(maximum):
            errors.append(f"{label} must be at most {maximum}.")
    except (InvalidOperation, ValueError):
        pass

    if field.get("type") == "integer" and number != number.to_integral_value():
        errors.append(f"{label} must be a whole number.")

    return errors


# Every dropdown and tick-list question also offers "Other", so a person whose
# answer is not listed can type their own. The form sends it as "Other: <text>".
OTHER_PREFIX = "Other: "
OTHER_MAX_LENGTH = 200


def is_other_answer(value):
    """True for a typed "Other: ..." answer with some text after the prefix."""
    return (
        isinstance(value, str)
        and value.startswith(OTHER_PREFIX)
        and 0 < len(value[len(OTHER_PREFIX):].strip()) <= OTHER_MAX_LENGTH
    )


def _validate_select(field, label, value):
    options = option_values(field)

    if is_other_answer(value):
        return []

    if options and value not in options:
        allowed = ", ".join(str(option) for option in options)
        return [f"{label} must be one of: {allowed}."]

    return []


def _validate_multi_select(field, label, value):
    if not isinstance(value, (list, tuple)):
        return [f"{label} must be a list of values."]

    options = option_values(field)
    errors = []

    if options:
        invalid = [
            item
            for item in value
            if item not in options and not is_other_answer(item)
        ]

        if invalid:
            allowed = ", ".join(str(option) for option in options)
            errors.append(f"{label} must only contain: {allowed}.")

    return errors


def _validate_value(field, label, value):
    field_type = (field.get("type") or "text").strip().lower()

    if field_type in SELECT_TYPES:
        return _validate_select(field, label, value)

    if field_type in MULTI_SELECT_TYPES:
        return _validate_multi_select(field, label, value)

    if field_type in BOOLEAN_TYPES:
        try:
            _as_boolean(value)
        except ValueError:
            return [f"{label} must be true or false."]

        return []

    if field_type in NUMBER_TYPES:
        return _validate_number(field, label, value)

    if field_type in DATE_TYPES:
        try:
            _as_date(value)
        except (TypeError, ValueError):
            return [f"{label} must be a valid date (YYYY-MM-DD)."]

        return []

    return _validate_text(field, label, value)


def collect_service_detail_errors(service, service_details):
    """Return ``{field_key: [messages]}`` for the submitted answers.

    Unknown keys are rejected only when the service declares a form, so
    services without a schema keep accepting free-form details.
    """
    if service_details is None:
        service_details = {}

    if not isinstance(service_details, dict):
        return {"detail": ["Send the service details as an object."]}

    declared_fields = [
        field
        for field in (service.form_fields or [])
        if isinstance(field, dict)
    ]

    errors = {}

    def add_error(key, message):
        errors.setdefault(key, []).append(message)

    for field in declared_fields:
        key = field_key(field)

        if key is None:
            continue

        label = field_label(field, key)

        if field.get("required", True) and is_missing(
            service_details.get(key)
        ):
            add_error(key, f"{label} is required.")
            continue

        if key not in service_details:
            continue

        value = service_details.get(key)

        if is_missing(value):
            continue

        for message in _validate_value(field, label, value):
            add_error(key, message)

    if declared_fields:
        declared_keys = {
            field_key(field)
            for field in declared_fields
            if field_key(field) is not None
        }

        for key in service_details:
            if key not in declared_keys:
                add_error(
                    key,
                    "This field is not part of the selected service form.",
                )

    return errors


# ---------------------------------------------------------------------------
# The definition itself: what an administrator may save as a service's form.
# ---------------------------------------------------------------------------

MAX_FORM_FIELDS = 30
MAX_LABEL_LENGTH = 200
MAX_KEY_LENGTH = 80

ALL_FIELD_TYPES = (
    TEXT_TYPES
    | NUMBER_TYPES
    | DATE_TYPES
    | BOOLEAN_TYPES
    | SELECT_TYPES
    | MULTI_SELECT_TYPES
    | FILE_TYPES
)


def _is_valid_key(key):
    return (
        0 < len(key) <= MAX_KEY_LENGTH
        and all(char.isalnum() or char in "_-" for char in key)
    )


def _option_problem(field):
    """Say what is wrong with a choice list, or return None."""
    options = field.get("options")

    if not isinstance(options, list) or not options:
        return "needs at least one choice."

    seen = set()

    for option in options:
        if isinstance(option, dict):
            value = option.get("value", option.get("key"))
        else:
            value = option

        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return "has a choice that is not text or a number."

        if isinstance(value, str) and not value.strip():
            return "has an empty choice."

        if value in seen:
            return f"lists the choice {value!r} twice."

        seen.add(value)

    return None


def collect_form_definition_errors(fields):
    """Return a list of messages for a service form definition.

    An empty list means the definition can be saved: a list of questions, each
    with a unique key, a label, a known type and, for choices, a choice list.
    Extra properties are allowed, so existing catalogue data keeps working.
    """
    if fields is None or fields == []:
        return []

    if not isinstance(fields, list):
        return ["The form must be a list of questions."]

    if len(fields) > MAX_FORM_FIELDS:
        return [f"A form can have at most {MAX_FORM_FIELDS} questions."]

    errors = []
    seen_keys = set()

    for position, field in enumerate(fields, start=1):
        if not isinstance(field, dict):
            errors.append(f"Question {position} must be an object.")
            continue

        key = field_key(field)
        label = field.get("label")
        name = label.strip() if isinstance(label, str) and label.strip() else None
        where = f"Question {position}" + (f" ({name})" if name else "")

        if key is None or not _is_valid_key(key):
            errors.append(
                f"{where} needs a key of letters, numbers, - or _ "
                f"(up to {MAX_KEY_LENGTH} characters)."
            )
        elif key in seen_keys:
            errors.append(f"{where} repeats the key {key!r}.")
        else:
            seen_keys.add(key)

        if name is None:
            errors.append(f"{where} needs a label.")
        elif len(name) > MAX_LABEL_LENGTH:
            errors.append(
                f"{where} has a label over {MAX_LABEL_LENGTH} characters."
            )

        field_type = field.get("type", "text")

        if not isinstance(field_type, str) or (
            field_type.strip().lower() not in ALL_FIELD_TYPES
        ):
            errors.append(f"{where} has an unknown type {field_type!r}.")
            continue

        field_type = field_type.strip().lower()

        if "required" in field and not isinstance(field["required"], bool):
            errors.append(f"{where} needs required to be true or false.")

        placeholder = field.get("placeholder")

        if placeholder is not None and (
            not isinstance(placeholder, str) or len(placeholder) > 200
        ):
            errors.append(f"{where} has a hint that is not text up to 200 characters.")

        if field_type in SELECT_TYPES | MULTI_SELECT_TYPES:
            problem = _option_problem(field)

            if problem:
                errors.append(f"{where} {problem}")

        if field_type in NUMBER_TYPES:
            bounds = []

            for bound in ("min", "max"):
                value = field.get(bound)

                if value is None:
                    continue

                try:
                    bounds.append(_as_number(value))
                except (InvalidOperation, ValueError):
                    errors.append(f"{where} has a {bound} that is not a number.")

            if len(bounds) == 2 and bounds[0] > bounds[1]:
                errors.append(f"{where} has a minimum above its maximum.")

    return errors
