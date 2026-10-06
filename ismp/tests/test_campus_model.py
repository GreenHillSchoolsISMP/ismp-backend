import pytest

from ismp.models import Campus


@pytest.mark.django_db
def test_campus_can_be_created():
    campus = Campus.objects.create(
        name="Kibuli Campus",
        location="Kampala"
    )

    assert campus.name == "Kibuli Campus"
    assert campus.location == "Kampala"