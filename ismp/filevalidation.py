from django.core.exceptions import ValidationError
from pathlib import PurePosixPath


ALLOWED_FILE_TYPES = {
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".pdf": ("application/pdf", b"%PDF-"),
}

MAX_FILE_SIZE = 10 * 1024 * 1024

MAX_ATTACHMENTS = 5
MAX_TOTAL_ATTACHMENT_SIZE = MAX_ATTACHMENTS * MAX_FILE_SIZE


def validate_file(file):
    """
    Validate the uploaded file's size, extension, declared MIME type and signature.
    """
    if file.size <= 0:
        raise ValidationError("Empty files are not allowed.")

    if file.size > MAX_FILE_SIZE:
        raise ValidationError(
            "File is too large. The maximum allowed size is 10 MB."
        )

    filename = (file.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = PurePosixPath(filename).suffix.lower()
    expected_type = ALLOWED_FILE_TYPES.get(extension)

    if expected_type is None or file.content_type != expected_type[0]:
        raise ValidationError(
            "Invalid file type. Only PDF, JPG, JPEG and PNG files are allowed."
        )

    position = file.tell()
    signature = file.read(len(expected_type[1]))
    file.seek(position)

    if not signature.startswith(expected_type[1]):
        raise ValidationError(
            "The file contents do not match the declared file type."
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


def validate_total_attachment_size(files):
    if sum(file.size for file in files) > MAX_TOTAL_ATTACHMENT_SIZE:
        raise ValidationError(
            "The combined size of all attachments cannot exceed 50 MB."
        )

    return True