"""A completion certificate as a PDF, built without any extra package.

The document is short and plain: what was done, where, and who signed it. Only
the two standard Helvetica fonts are used, so the file stays small and opens in
any browser or phone PDF viewer.
"""

from django.utils import timezone

PAGE_WIDTH = 595
PAGE_HEIGHT = 842
MARGIN = 56
LINE_HEIGHT = 15
TEXT_WIDTH = PAGE_WIDTH - 2 * MARGIN

SIGNATURE_STEPS = (
    ("officer", "Action Officer"),
    ("supervisor", "Department Supervisor"),
    ("head", "Head of Department"),
)


def _escape(value):
    return (
        str(value or "")
        .replace("\\", r"\\")
        .replace("(", r"\(")
        .replace(")", r"\)")
    )


def _wrap(value, size=11):
    """Split a line to fit the page. Helvetica averages half its size per glyph."""

    per_line = max(12, int(TEXT_WIDTH / (size * 0.5)))
    lines, current = [], ""
    for word in str(value or "").split():
        candidate = f"{current} {word}".strip()
        if len(candidate) <= per_line:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


class _Page:
    """One page's drawing commands, filled line by line from the top."""

    def __init__(self):
        self.operations = []
        self.cursor = PAGE_HEIGHT - MARGIN

    def line(self, value, size=11, bold=False, indent=0, gap=0):
        font = b"F2" if bold else b"F1"
        for text in _wrap(value, size):
            self.operations.append(
                b"BT /%s %d Tf 1 0 0 1 %d %.2f Tm (%s) Tj ET"
                % (
                    font,
                    size,
                    MARGIN + indent,
                    self.cursor,
                    _escape(text).encode("latin-1", "replace"),
                )
            )
            self.cursor -= LINE_HEIGHT
        self.cursor -= gap

    def rule(self, gap=LINE_HEIGHT):
        self.operations.append(
            b"0.6 w 0.6 G %d %.2f m %d %.2f l S"
            % (MARGIN, self.cursor + 4, PAGE_WIDTH - MARGIN, self.cursor + 4)
        )
        self.cursor -= gap


class _Document:
    def __init__(self):
        self.pages = [_Page()]

    @property
    def page(self):
        return self.pages[-1]

    def room(self, lines=1):
        """Start a new page if these lines would run off the bottom."""

        if self.page.cursor - lines * LINE_HEIGHT < MARGIN:
            self.pages.append(_Page())

    def line(self, value, size=11, bold=False, indent=0, gap=0):
        self.room(len(_wrap(value, size)) + 1)
        self.page.line(value, size=size, bold=bold, indent=indent, gap=gap)

    def rule(self):
        self.room()
        self.page.rule()

    def serialise(self):
        page_ids = [5 + index * 2 for index in range(len(self.pages))]
        content_ids = [5 + index * 2 + 1 for index in range(len(self.pages))]
        kids = " ".join(f"{number} 0 R" for number in page_ids)

        objects = {
            1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: f"<< /Type /Pages /Count {len(self.pages)} /Kids [{kids}] >>".encode(),
            3: (
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                b"/Encoding /WinAnsiEncoding >>"
            ),
            4: (
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
                b"/Encoding /WinAnsiEncoding >>"
            ),
        }

        for index, page in enumerate(self.pages):
            stream = b"\n".join(page.operations)
            objects[content_ids[index]] = (
                b"<< /Length %d >>\nstream\n" % len(stream)
                + stream
                + b"\nendstream"
            )
            objects[page_ids[index]] = (
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] "
                b"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                b"/Contents %d 0 R >>"
            ) % (PAGE_WIDTH, PAGE_HEIGHT, content_ids[index])

        total = max(objects)
        out = bytearray(b"%PDF-1.4\n")
        offsets = {}
        for number in range(1, total + 1):
            offsets[number] = len(out)
            out += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"

        xref_at = len(out)
        out += b"xref\n0 %d\n" % (total + 1)
        out += b"0000000000 65535 f \n"
        for number in range(1, total + 1):
            out += b"%010d 00000 n \n" % offsets[number]
        out += (
            b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (total + 1, xref_at)
        )
        return bytes(out)


def _stamp(value):
    if value is None:
        return "-"
    return timezone.localtime(value).strftime("%d %b %Y, %H:%M")


def build_certificate_pdf(certificate):
    """The certificate as PDF bytes, ready to download or print."""

    from ismp.certificates import person_name, public_link

    document = _Document()
    document.line("GreenHill International School", size=11, bold=True, gap=2)
    document.line("COMPLETION CERTIFICATE", size=18, bold=True, gap=6)
    document.rule()
    document.line(f"Certificate number: {certificate.certificate_no}", size=11)
    document.line(f"Request number: {certificate.request_number or '-'}", size=11)
    document.line(f"Status: {certificate.get_status_display()}", size=11)
    document.line(f"Issued on: {_stamp(certificate.approved_at)}", size=11, gap=6)

    document.line("Service details", size=13, bold=True, gap=2)
    for label, value in (
        ("Department", certificate.department_name),
        ("Campus", certificate.campus_name),
        ("Location", certificate.location),
        ("Nature of work", certificate.nature_of_work),
        ("Requested by", certificate.requested_by),
        ("Requested on", _stamp(certificate.requested_on)),
        ("Work started", _stamp(certificate.work_started_at)),
        ("Work completed", _stamp(certificate.work_completed_at)),
    ):
        document.line(f"{label}: {value or '-'}", size=11)
    document.rule()

    document.line("Work done", size=13, bold=True, gap=2)
    rows = [row for row in (certificate.work_done or []) if isinstance(row, dict)]
    if rows:
        for index, row in enumerate(rows, start=1):
            description = str(row.get("description", "")).strip()
            quantity = str(row.get("quantity", "")).strip()
            text = f"{index}. {description}"
            if quantity:
                text = f"{text} ({quantity})"
            document.line(text, size=11, indent=8)
    else:
        document.line("See the ticket for the work recorded.", size=11)
    document.rule()

    document.line("Signatures", size=13, bold=True, gap=2)
    signatures = {item.role: item for item in certificate.signatures.all()}
    for role, label in SIGNATURE_STEPS:
        signature = signatures.get(role)
        document.line(label, size=12, bold=True, gap=0)
        if signature is None:
            document.line("Not signed yet.", size=11, indent=8, gap=4)
            continue
        who = signature.signed_name or person_name(signature.user)
        document.line(
            f"{who} ({signature.signer_role or label}) on "
            f"{_stamp(signature.signed_at)}",
            size=11,
            indent=8,
        )
        if signature.on_behalf_of:
            document.line(
                f"On behalf of the {signature.on_behalf_of}.",
                size=11,
                indent=8,
            )
        if signature.comment:
            document.line(f"Comment: {signature.comment}", size=11, indent=8)
        document.line("", size=11, gap=2)

    document.rule()
    document.line(
        f"Generated {_stamp(timezone.now())} from GreenHill ISMP.",
        size=9,
    )
    if certificate.public_enabled:
        document.line(f"Verify this certificate: {public_link(certificate)}", size=9)
    return document.serialise()
