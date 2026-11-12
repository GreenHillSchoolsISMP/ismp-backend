
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError


OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_SIGNATURE = b"PK\x03\x04"

ALLOWED_FILE_TYPES = {
    ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    ".gif": ("image/gif", b"GIF8"),
    ".webp": ("image/webp", b"RIFF"),
    ".pdf": ("application/pdf", b"%PDF-"),
    ".doc": ("application/msword", OLE_SIGNATURE),
    ".xls": ("application/vnd.ms-excel", OLE_SIGNATURE),
    ".ppt": ("application/vnd.ms-powerpoint", OLE_SIGNATURE),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ZIP_SIGNATURE,
    ),
    ".xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ZIP_SIGNATURE,
    ),
    ".pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ZIP_SIGNATURE,
    ),
}

# The picture formats a photo can come in. The public report takes only these.
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

OFFICE_REQUIRED_MEMBERS = {
    ".docx": {"[Content_Types].xml", "word/document.xml"},
    ".xlsx": {"[Content_Types].xml", "xl/workbook.xml"},
    ".pptx": {"[Content_Types].xml", "ppt/presentation.xml"},
}

MAX_ATTACHMENTS = 5
MAX_ATTACHMENT_SIZE = 10 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_SIZE = 100 * 1024 * 1024

def accepted_extensions_label():
    """Human-readable list of accepted extensions, e.g. "JPG, PNG, PDF"."""
    return ", ".join(ext.lstrip(".").upper() for ext in ALLOWED_FILE_TYPES)


def validate_file(file):
    """Validate upload size, extension, MIME type and file contents."""
    if file.size <= 0:
        raise ValidationError("Empty files are not allowed.")
    if file.size > MAX_ATTACHMENT_SIZE:
        raise ValidationError("A file cannot exceed 10 MB.")

    filename = (file.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = PurePosixPath(filename).suffix.lower()
    expected_type = ALLOWED_FILE_TYPES.get(extension)

    if expected_type is None or file.content_type != expected_type[0]:
        raise ValidationError(
            "Invalid file type. Accepted files: "
            f"{accepted_extensions_label()}."
        )

    signature = expected_type[1]
    position = file.tell()

    try:
        file.seek(0)
        actual_signature = file.read(len(signature))

        if not actual_signature.startswith(signature):
            raise ValidationError(
                "The file contents do not match the declared file type."
            )

        if extension == ".webp":
            # A WebP file is RIFF-wrapped: "RIFF", a length, then "WEBP".
            file.seek(8)
            if file.read(4) != b"WEBP":
                raise ValidationError(
                    "The file contents do not match the declared file type."
                )

        if extension in OFFICE_REQUIRED_MEMBERS:
            file.seek(0)

            try:
                with ZipFile(file) as archive:
                    members = set(archive.namelist())
                    required = OFFICE_REQUIRED_MEMBERS[extension]

                    if not required.issubset(members):
                        raise ValidationError(
                            "The Office document structure is invalid."
                        )

                    # Check that required XML parts can be read.
                    for member in required:
                        archive.read(member)

            except (BadZipFile, OSError, RuntimeError, KeyError):
                raise ValidationError(
                    "The Office document structure is invalid."
                ) from None

    finally:
        file.seek(position)

    return True


def validate_photo(file):
    """Accept only a photo: a picture file in one of the photo formats."""
    filename = (file.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = PurePosixPath(filename).suffix.lower()
    if extension not in PHOTO_EXTENSIONS:
        labels = ", ".join(ext.lstrip(".").upper() for ext in sorted(PHOTO_EXTENSIONS))
        raise ValidationError(
            f"Only photos can be attached. Accepted photos: {labels}."
        )
    return True


def validate_attachment_count(files, existing_count=0):
    """Validate the total number of attachments on a ticket."""
    if existing_count + len(files) > MAX_ATTACHMENTS:
        raise ValidationError("You can attach a maximum of 5 files.")

    return True


def validate_total_attachment_size(files):
    """Validate the combined size of all attachments."""
    if sum(file.size for file in files) > MAX_TOTAL_ATTACHMENT_SIZE:
        raise ValidationError(
            "The combined size of all attachments cannot exceed 100 MB."
        )

    return True

def attachment_rules():
    """Describe the attachments the system accepts, for clients to display.

    Built from ALLOWED_FILE_TYPES so the published rules can never drift
    from what validate_file actually enforces.
    """
    extensions = list(ALLOWED_FILE_TYPES)
    mime_types = sorted({mime for mime, _signature in ALLOWED_FILE_TYPES.values()})

    return {
        "extensions": extensions,
        "mime_types": mime_types,
        # Ready to use as <input type="file" accept="...">
        "accept": ",".join(extensions + mime_types),
        "max_attachments": MAX_ATTACHMENTS,
        "max_file_size_bytes": MAX_ATTACHMENT_SIZE,
        "max_total_size_bytes": MAX_TOTAL_ATTACHMENT_SIZE,
    }
