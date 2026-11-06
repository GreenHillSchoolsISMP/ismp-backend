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

# File answers are uploaded through `field_attachments[<field_key>]`.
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


def file_field_keys(service):
    """Return declared form keys whose answers are uploaded files."""
    return {
        key
        for field in (service.form_fields or [])
        if isinstance(field, dict)
        and isinstance(field.get("type"), str)
        and field["type"].strip().lower() in FILE_TYPES
        and (key := field_key(field)) is not None
    }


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


def _validate_select(field, label, value):
    options = option_values(field)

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
            item for item in value if item not in options
        ]

        if invalid:
            allowed = ", ".join(str(option) for option in options)
            errors.append(f"{label} must only contain: {allowed}.")

    return errors


def _validate_value(field, label, value):
    raw_type = field.get("type")
    field_type = (
        raw_type.strip().lower()
        if isinstance(raw_type, str)
        else "text"
    )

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


def collect_service_detail_errors(
    service,
    service_details,
    uploaded_file_keys=None,
):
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
    uploaded_file_keys = set(uploaded_file_keys or ())

    def add_error(key, message):
        errors.setdefault(key, []).append(message)

    for field in declared_fields:
        key = field_key(field)

        if key is None:
            continue

        label = field_label(field, key)
        field_type = (field.get("type") or "text").strip().lower()
        is_file_field = field_type in FILE_TYPES

        has_uploaded_file = key in uploaded_file_keys
        answer = service_details.get(key)
        if is_file_field and not has_uploaded_file and not is_missing(answer):
            add_error(key, f"Upload a file for {label}.")
            continue

        if (
            field.get("required", True)
            and not has_uploaded_file
            and is_missing(answer)
        ):
            add_error(key, f"{label} is required.")
            continue

        if is_file_field:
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
