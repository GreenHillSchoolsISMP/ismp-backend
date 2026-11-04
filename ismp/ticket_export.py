"""CSV and Excel export of ticket lists (Sprint 4).

GET /technician/tickets/export/ downloads exactly what the search screen
shows for the same query string. It calls the search module's own
``parse_search_params``, ``build_querysets`` and ``fetch_rows``, so the
queue scope is applied first and a filter can only narrow it: nobody can
export a ticket they could not already see. ``page`` and ``page_size`` are
ignored; the whole filtered list is exported, up to MAX_EXPORT_ROWS.

Extra parameter:

* ``export_format``   csv (default) or xlsx

(The name is not ``format`` because Django REST framework reserves that
parameter for its own renderer selection and answers 404 to unknown values.)
"""

import csv
import io
from datetime import date, datetime

from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from ismp.campus_queue import CanViewCampusQueue, get_queue_scope
from ismp.oidc_auth import ISMPBearerRequired
from ismp.ticket_search import (
    SEARCH_PARAMETERS,
    build_querysets,
    fetch_rows,
    parse_search_params,
)

EXPORT_FORMAT_PARAM = "export_format"
EXPORT_FORMATS = {"csv", "xlsx"}
MAX_EXPORT_ROWS = 5000

# (column header, candidate row keys). The first key present in a search row
# wins, so the export follows the same row dictionaries the screen uses.
# If a column comes out empty, compare it with one JSON row from the search
# endpoint and fix the key here; tests/test_ticket_export.py checks this.
COLUMNS = [
    ("Ticket number", ("ticket_number",)),
    ("Type", ("kind", "ticket_type", "type")),
    ("Title", ("title",)),
    ("Status", ("status",)),
    ("State", ("state_label", "state")),
    ("Priority", ("priority",)),
    ("Campus", ("campus", "campus_name")),
    ("Department", ("department", "department_name")),
    ("Assigned to", ("assigned_to_name",)),
    ("Created", ("created_at", "createdAt")),
    ("Required by", ("required_by",)),
    ("SLA due", ("sla_due_at",)),
    ("SLA target (min)", ("sla_target_minutes",)),
    ("SLA remaining (min)", ("sla_remaining_minutes",)),
    ("SLA % elapsed", ("sla_percent_elapsed",)),
    ("SLA clock", ("sla_clock",)),
    ("SLA state", ("sla_state",)),
    ("Escalation tier", ("escalation_tier",)),
]

_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _is_number(text):
    return text.replace(".", "", 1).lstrip("-").isdigit()
    


def _safe_text(text):
    """Stop spreadsheet programs from running a cell as a formula.

    Titles and descriptions come from requesters, so a title such as
    ``=HYPERLINK(...)`` must be exported as text. A plain number, such as
    -60 minutes remaining, is not a formula and is left alone.
    """

    if text.startswith(_FORMULA_STARTS) and not _is_number(text):
        return "'" + text
    return text


def _plain(value):
    if value is None:
        return ""
    if isinstance(value, str):
        parsed = parse_datetime(value) if len(value) >= 16 and "T" in value else None
        if parsed is not None:
            value = parsed
        else:
            return value
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        for key in ("name", "full_name", "username", "label", "id"):
            if value.get(key) not in (None, ""):
                return _plain(value[key])
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(part for part in (_plain(v) for v in value) if part)
    return str(value)


def _cell(row, keys):
    for key in keys:
        if key in row:
            return _safe_text(_plain(row[key]))
    return ""


def export_table(rows):
    """Header row plus one list of text cells per ticket."""

    header = [title for title, _ in COLUMNS]
    body = [[_cell(row, keys) for _, keys in COLUMNS] for row in rows]
    return header, body


def _filename(extension):
    return f"tickets-{timezone.localdate().isoformat()}.{extension}"


def _csv_response(header, body):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(body)
    # The byte order mark makes Excel read the file as UTF-8.
    response = HttpResponse(
        "\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8"
    )
    response["Content-Disposition"] = f'attachment; filename="{_filename("csv")}"'
    return response


def _xlsx_response(header, body):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Tickets"
    sheet.append(header)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for line in body:
        sheet.append(line)
    sheet.freeze_panes = "A2"
    for index, title in enumerate(header, start=1):
        longest = max([len(title)] + [len(line[index - 1]) for line in body[:200]])
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = min(
            longest + 2, 60
        )

    output = io.BytesIO()
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
    response["Content-Disposition"] = f'attachment; filename="{_filename("xlsx")}"'
    return response


def _parse_export_format(query_params):
    raw = (query_params.get(EXPORT_FORMAT_PARAM) or "csv").strip().lower()
    if raw not in EXPORT_FORMATS:
        raise ValidationError(
            {EXPORT_FORMAT_PARAM: [f"Unsupported value '{raw}'. Allowed: csv, xlsx."]}
        )
    return raw


class TicketExportView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewCampusQueue]

    @extend_schema(
        tags=["Tickets"],
        summary="Export the tickets in your queue scope as CSV or Excel",
        description=(
            "Takes the same filters as the ticket search and exports every "
            f"matching ticket (at most {MAX_EXPORT_ROWS}), inside the "
            "signed-in user's role, campus and department scope. page and "
            "page_size are ignored."
        ),
        parameters=[
            OpenApiParameter(
                EXPORT_FORMAT_PARAM, OpenApiTypes.STR, description="csv (default) or xlsx."
            ),
            *[p for p in SEARCH_PARAMETERS if p.name not in {"page", "page_size"}],
        ],
        responses={200: OpenApiTypes.BINARY, 400: OpenApiTypes.OBJECT, 403: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        file_format = _parse_export_format(request.query_params)
        _profile, scope = get_queue_scope(request.user)
        params = parse_search_params(request.query_params, request.user)
        now = timezone.now()

        incidents, services = build_querysets(scope, params, now)
        count = incidents.count() + services.count()
        if count > MAX_EXPORT_ROWS:
            raise ValidationError(
                {
                    "detail": [(
                        f"{count} tickets match; an export holds at most "
                        f"{MAX_EXPORT_ROWS}. Narrow the filters and try again."
            )
                    ]
                }
            )

        rows = fetch_rows(
            incidents,
            services,
            params["ordering"],
            now,
            viewer_id=request.user.pk,
        )
        header, body = export_table(rows)
        if file_format == "xlsx":
            return _xlsx_response(header, body)
        return _csv_response(header, body)