"""Full-text search indexes for ticket search (Sprint 4).

PostgreSQL only: on any other database (SQLite in development) this
migration does nothing, because ticket search falls back to a plain LIKE
match there.

The indexes are built from the same Django expressions that
ismp.ticket_search uses at query time (SearchVector over the same fields,
in the same order, with the same config). PostgreSQL only uses an
expression index when the query expression is identical, so if
INCIDENT_SEARCH_FIELDS, SERVICE_SEARCH_FIELDS or SEARCH_CONFIG change in
ismp/ticket_search.py, add a new migration that replaces these indexes.

The indexes are not declared in the models' Meta.indexes on purpose: that
would try to build them on SQLite too.
"""

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import migrations

SEARCH_CONFIG = "english"

INDEXES = (
    ("Incident", "inc_search_gin_idx", ("title", "description", "location")),
    (
        "ServiceRequest",
        "req_search_gin_idx",
        ("title", "description", "category", "service_location"),
    ),
)


def _index(name, fields):
    return GinIndex(SearchVector(*fields, config=SEARCH_CONFIG), name=name)


def create_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for model_name, name, fields in INDEXES:
        model = apps.get_model("ismp", model_name)
        schema_editor.add_index(model, _index(name, fields))


def drop_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for model_name, name, fields in INDEXES:
        model = apps.get_model("ismp", model_name)
        schema_editor.remove_index(model, _index(name, fields))


class Migration(migrations.Migration):

    dependencies = [
        ("ismp", "0048_incident_inc_scope_status_idx_and_more"),
    ]

    operations = [
        migrations.RunPython(create_indexes, drop_indexes),
    ]