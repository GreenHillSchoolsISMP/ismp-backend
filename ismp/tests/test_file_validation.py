import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from ismp.filevalidation import (
    MAX_ATTACHMENTS,
    MAX_FILE_SIZE,
    MAX_TOTAL_ATTACHMENT_SIZE,
    validate_attachment_count,
    validate_file,
    validate_total_attachment_size,
)


@pytest.mark.parametrize(
    ("name", "content_type", "content"),
    [
        ("evidence.pdf", "application/pdf", b"%PDF-1.7\n"),
        ("evidence.png", "image/png", b"\x89PNG\r\n\x1a\n"),
        ("evidence.jpg", "image/jpeg", b"\xff\xd8\xff\xe0"),
        ("evidence.jpeg", "image/jpeg", b"\xff\xd8\xff\xe0"),
    ],
)
def test_valid_file_types_are_accepted(name, content_type, content):
    uploaded_file = SimpleUploadedFile(name, content, content_type=content_type)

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


def test_file_at_maximum_size_is_allowed():
    content = b"%PDF-" + b"x" * (MAX_FILE_SIZE - len(b"%PDF-"))
    uploaded_file = SimpleUploadedFile(
        "evidence.pdf",
        content,
        content_type="application/pdf",
    )

    assert validate_file(uploaded_file) is True


def test_file_over_maximum_size_is_rejected():
    content = b"%PDF-" + b"x" * (MAX_FILE_SIZE + 1 - len(b"%PDF-"))
    uploaded_file = SimpleUploadedFile(
        "large.pdf",
        content,
        content_type="application/pdf",
    )

    with pytest.raises(ValidationError, match="too large"):
        validate_file(uploaded_file)


def test_maximum_attachment_count_is_allowed():
    files = [object() for _ in range(MAX_ATTACHMENTS)]

    assert validate_attachment_count(files) is True


def test_more_than_maximum_attachment_count_is_rejected():
    files = [object() for _ in range(MAX_ATTACHMENTS + 1)]

    with pytest.raises(ValidationError, match="maximum of 5"):
        validate_attachment_count(files)


def test_combined_attachment_size_cannot_exceed_limit():
    files = [
        type("Upload", (), {"size": MAX_TOTAL_ATTACHMENT_SIZE // 5})()
        for _ in range(5)
    ]
    files[-1].size += 1

    with pytest.raises(ValidationError, match="combined size"):
        validate_total_attachment_size(files)
