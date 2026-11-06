from importlib import import_module
from types import SimpleNamespace

import pytest
from django.db import connection
from django.db.migrations.loader import MigrationLoader

from ismp.models import Department


@pytest.mark.django_db
def test_anonymous_department_data_migration_is_case_insensitive_and_reversible():
    department_names = [
        "security",
        "BOARDING & PASTORAL",
        "Pastoral",
        "Student Affairs",
        "hr",
        "Human Resources",
        "HR / Human Resources",
    ]
    departments = [
        Department.objects.create(name=name) for name in department_names
    ]
    unrelated = Department.objects.create(name="ICT")

    migration_module = import_module(
        "ismp.migrations.0060_department_allow_anonymous"
    )
    historical_apps = MigrationLoader(connection).project_state(
        [("ismp", "0060_department_allow_anonymous")]
    ).apps
    schema_editor = SimpleNamespace(connection=connection)

    migration_module.enable_anonymous_reports(
        historical_apps,
        schema_editor,
    )

    for department in departments:
        department.refresh_from_db()
        assert department.allow_anonymous is True
    unrelated.refresh_from_db()
    assert unrelated.allow_anonymous is False

    migration_module.disable_anonymous_reports(
        historical_apps,
        schema_editor,
    )

    for department in departments:
        department.refresh_from_db()
        assert department.allow_anonymous is False
