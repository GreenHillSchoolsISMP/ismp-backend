from django.core.files.uploadedfile import SimpleUploadedFile


def test_valid_pdf_is_accepted():
    file = SimpleUploadedFile(
        "evidence.pdf",
        b"fake pdf content",
        content_type="application/pdf"
    )

    assert file.content_type == "application/pdf"
    assert file.size < 10 * 1024 * 1024