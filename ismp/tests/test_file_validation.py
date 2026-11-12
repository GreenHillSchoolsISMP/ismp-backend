
from io import BytesIO
from zipfile import ZipFile

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from ismp.filevalidation import (
    ALLOWED_FILE_TYPES,
    MAX_ATTACHMENTS,
    MAX_ATTACHMENT_SIZE,
    MAX_TOTAL_ATTACHMENT_SIZE,
    attachment_rules,
    validate_attachment_count,
    validate_file,
    validate_total_attachment_size,
)


def make_office_file(extension):
    """Create a minimal ZIP-based Office file for validation tests."""
    required_files = {
        ".docx": {
            "[Content_Types].xml": b"<Types></Types>",
            "word/document.xml": b"<document></document>",
        },
        ".xlsx": {
            "[Content_Types].xml": b"<Types></Types>",
            "xl/workbook.xml": b"<workbook></workbook>",
        },
        ".pptx": {
            "[Content_Types].xml": b"<Types></Types>",
            "ppt/presentation.xml": b"<presentation></presentation>",
        },
    }

    buffer = BytesIO()

    with ZipFile(buffer, "w") as archive:
        for filename, content in required_files[extension].items():
            archive.writestr(filename, content)

    return buffer.getvalue()


@pytest.mark.parametrize(
    ("name", "content_type", "content"),
    [
        ("evidence.pdf", "application/pdf", b"%PDF-1.7\n"),
        ("evidence.png", "image/png", b"\x89PNG\r\n\x1a\n"),
        ("evidence.jpg", "image/jpeg", b"\xff\xd8\xff\xe0"),
        ("evidence.jpeg", "image/jpeg", b"\xff\xd8\xff\xe0"),
        (
            "evidence.doc",
            "application/msword",
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 20,
        ),
        (
            "evidence.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            make_office_file(".docx"),
        ),
        (
            "evidence.xls",
            "application/vnd.ms-excel",
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 20,
        ),
        (
            "evidence.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            make_office_file(".xlsx"),
        ),
        (
            "evidence.ppt",
            "application/vnd.ms-powerpoint",
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 20,
        ),
        (
            "evidence.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            make_office_file(".pptx"),
        ),
    ],
)
def test_valid_file_types_are_accepted(name, content_type, content):
    uploaded_file = SimpleUploadedFile(
        name,
        content,
        content_type=content_type,
    )

    assert validate_file(uploaded_file) is True


def test_declared_mime_type_is_not_trusted():
    uploaded_file = SimpleUploadedFile(
        "evidence.png",
        b"\x89PNG\r\n\x1a\n",
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="Invalid file type"):
        validate_file(uploaded_file)


def test_file_signature_must_match_extension_and_mime_type():
    uploaded_file = SimpleUploadedFile(
        "evidence.png",
        b"%PDF-1.7\n",
        content_type="image/png",
    )

    with pytest.raises(ValidationError, match="contents do not match"):
        validate_file(uploaded_file)


@pytest.mark.parametrize(
    ("name", "content_type"),
    [
        (
            "evidence.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            "evidence.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        (
            "evidence.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
    ],
)
def test_office_open_xml_files_require_zip_signature(name, content_type):
    uploaded_file = SimpleUploadedFile(
        name,
        b"This is not a valid Office document",
        content_type=content_type,
    )

    with pytest.raises(ValidationError):
        validate_file(uploaded_file)


def test_unsupported_extension_is_rejected():
    uploaded_file = SimpleUploadedFile(
        "evidence.exe",
        b"%PDF-1.7\n",
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="Invalid file type"):
        validate_file(uploaded_file)


def test_empty_file_is_rejected():
    uploaded_file = SimpleUploadedFile(
        "evidence.pdf",
        b"",
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="Empty files"):
        validate_file(uploaded_file)


def test_file_below_10_mb_is_allowed():
    content = b"%PDF-" + b"x" * (MAX_ATTACHMENT_SIZE - 6)
    uploaded_file = SimpleUploadedFile(
        "below-limit.pdf",
        content,
        content_type="application/pdf",
    )

    assert validate_file(uploaded_file) is True


def test_file_at_10_mb_is_allowed():
    content = b"%PDF-" + b"x" * (MAX_ATTACHMENT_SIZE - 5)
    uploaded_file = SimpleUploadedFile(
        "at-limit.pdf",
        content,
        content_type="application/pdf",
    )

    assert validate_file(uploaded_file) is True


def test_file_above_10_mb_is_rejected():
    content = b"%PDF-" + b"x" * (MAX_ATTACHMENT_SIZE - 4)
    uploaded_file = SimpleUploadedFile(
        "above-limit.pdf",
        content,
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="cannot exceed 10 MB"):
        validate_file(uploaded_file)


def test_maximum_attachment_count_is_allowed():
    files = [object() for _ in range(MAX_ATTACHMENTS)]

    assert validate_attachment_count(files) is True


def test_more_than_maximum_attachment_count_is_rejected():
    files = [object() for _ in range(MAX_ATTACHMENTS + 1)]

    with pytest.raises(ValidationError, match="maximum of 5"):
        validate_attachment_count(files)


def test_combined_attachment_size_cannot_exceed_100_mb():
    files = [
        type("Upload", (), {"size": MAX_TOTAL_ATTACHMENT_SIZE // 5})()
        for _ in range(5)
    ]
    files[-1].size += 1

    with pytest.raises(ValidationError, match="combined size"):
        validate_total_attachment_size(files)


def test_combined_attachment_size_at_100_mb_is_allowed():
    files = [
        type("Upload", (), {"size": MAX_TOTAL_ATTACHMENT_SIZE // 5})()
        for _ in range(5)
    ]

    assert validate_total_attachment_size(files) is True

def test_attachment_rules_match_the_validator():
    rules = attachment_rules()

    assert set(rules["extensions"]) == set(ALLOWED_FILE_TYPES)
    assert ".pdf" in rules["extensions"]
    assert ".exe" not in rules["extensions"]
    assert "application/pdf" in rules["mime_types"]
    assert rules["max_attachments"] == MAX_ATTACHMENTS
    assert rules["max_file_size_bytes"] == MAX_ATTACHMENT_SIZE
    assert rules["max_total_size_bytes"] == MAX_TOTAL_ATTACHMENT_SIZE


def test_attachment_rules_accept_string_lists_every_type():
    accept = attachment_rules()["accept"].split(",")

    for extension in ALLOWED_FILE_TYPES:
        assert extension in accept

def test_invalid_file_type_error_lists_accepted_files():
    uploaded_file = SimpleUploadedFile(
        "evidence.exe",
        b"%PDF-1.7\n",
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError) as error:
        validate_file(uploaded_file)

    message = str(error.value)
    assert "Invalid file type" in message

    for extension in ALLOWED_FILE_TYPES:
        assert extension.lstrip(".").upper() in message


def test_gif_and_webp_photos_are_accepted():
    gif = SimpleUploadedFile("a.gif", b"GIF89a" + b"\x00" * 16, content_type="image/gif")
    webp = SimpleUploadedFile(
        "a.webp", b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 16, content_type="image/webp"
    )

    assert validate_file(gif) is True
    assert validate_file(webp) is True


def test_a_riff_file_that_is_not_webp_is_refused():
    fake = SimpleUploadedFile(
        "a.webp", b"RIFF\x10\x00\x00\x00WAVEfmt " + b"\x00" * 16, content_type="image/webp"
    )

    with pytest.raises(ValidationError):
        validate_file(fake)
