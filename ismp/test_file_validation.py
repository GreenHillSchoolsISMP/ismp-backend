import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError

from .filevalidation import validate_file, validate_attachment_count, MAX_ATTACHMENTS, MAX_FILE_SIZE, ALLOWED_FILE_TYPES

# def test_valid_pdf_is_accepted():
#     file = SimpleUploadedFile(
#         "evidence.pdf",
#         b"fake pdf content",
#         content_type="application/pdf"
#     )

#     assert file.content_type == "application/pdf"
#     assert file.size < 10 * 1024 * 1024

def test_valid_pdf_is_accepted():
    file = SimpleUploadedFile(
        "evidence.pdf",
        b"fake pdf content",
        content_type="application/pdf"
    )

    assert validate_file(file) is True


def test_valid_png_is_accepted():
    file = SimpleUploadedFile(
        "evidence.png",
        b"fake png content",
        content_type="image/png"
    )

    assert validate_file(file) is True


def test_valid_jpeg_is_accepted():
    file = SimpleUploadedFile(
        "evidence.jpg",
        b"fake jpeg content",
        content_type="image/jpeg"
    )

    assert validate_file(file) is True


def test_invalid_file_type_is_rejected():
    file = SimpleUploadedFile(
        "evidence.exe",
        b"fake executable content",
        content_type="application/x-msdownload"
    )

    with pytest.raises(ValidationError):
        validate_file(file)


def test_file_over_10mb_is_rejected():
    file = SimpleUploadedFile(
        "large.pdf",
        b"x" * (10 * 1024 * 1024 + 1),
        content_type="application/pdf"
    )

    with pytest.raises(ValidationError):
        validate_file(file)

def test_maximum_of_5_files_is_allowed():
    files = [
        SimpleUploadedFile(
            f"evidence{i}.pdf",
            b"fake pdf content",
            content_type="application/pdf"
        )
        for i in range(5)
    ]

    assert validate_attachment_count(files) is True


def test_more_than_5_files_is_rejected():
    files = [
        SimpleUploadedFile(
            f"evidence{i}.pdf",
            b"fake pdf content",
            content_type="application/pdf"
        )
        for i in range(6)
    ]

    with pytest.raises(ValidationError):
        validate_attachment_count(files)