from django.core.exceptions import ValidationError


ALLOWED_FILE_TYPES = {
    "image/jpeg",
    "image/png",
    "application/pdf",
}

MAX_FILE_SIZE = 10 * 1024 * 1024

MAX_ATTACHMENTS = 5


def validate_file(file):
    """
    Validate one uploaded file.
    """
    # Check if file is within allowed type and size.
    if file.content_type not in ALLOWED_FILE_TYPES:
        raise ValidationError(
            "Invalid file type. Only PDF, JPG, JPEG and PNG files are allowed."
        )

    if file.size > MAX_FILE_SIZE:
        raise ValidationError(
            "File is too large. The maximum allowed size is 10 MB."
        )

    return True


def validate_attachment_count(files):
    """
    Validate the number of files attached to an incident.
    """

    if len(files) > MAX_ATTACHMENTS:
        raise ValidationError(
            "You can attach a maximum of 5 files."
        )

    return True