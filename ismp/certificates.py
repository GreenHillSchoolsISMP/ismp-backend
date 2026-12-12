"""Service Completion Certificates: creation, signing, locking and reading.

A certificate is made by the system the moment an officer says the work on a
service request is done. It is signed by that officer, then by the
department's Supervisor/Head, and from then on it is locked: the content hash
stored when it was approved is recomputed every time it is read, so an
altered certificate is never presented as genuine.

This module holds the rules. ismp/certificate_api.py holds the endpoints.
"""

import hashlib
import json
import logging
import re
import secrets
from io import BytesIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.utils import timezone

from ismp import access
from ismp.audit import record_audit
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import (
    CertificateSignature,
    Notification,
    ServiceCertificate,
    ServiceRequestAttachment,
    TicketAuditEntry,
    UserProfile,
)

logger = logging.getLogger(__name__)

KIND_SERVICE = "service"

AWAITING_OFFICER = ServiceCertificate.STATUS_AWAITING_OFFICER
AWAITING_SUPERVISOR = ServiceCertificate.STATUS_AWAITING_SUPERVISOR
AWAITING_HEAD = ServiceCertificate.STATUS_AWAITING_HEAD
RETURNED_FOR_CHANGES = ServiceCertificate.STATUS_RETURNED_FOR_CHANGES
APPROVED = ServiceCertificate.STATUS_APPROVED

# The exact ticket statuses / steps that mean the work is done. ``RESOLVED``
# is the status the officer sets; "Delivered" is the delivery step, which is
# recorded as ``provided_at`` and leaves the ticket at ``RESOLVED`` as well.
RESOLVED_STATUS = "RESOLVED"

# The allow-list of moments that create a certificate. A ticket's status alone
# is not enough: forwarding to Procurement also resolves it, and a request can
# be rejected, cancelled, closed as a duplicate, by the system or by the
# requester. Only these two explicit triggers count as ISMP doing the work.
TRIGGER_RESOLVED = "resolved"  # the officer used the normal Resolve action
TRIGGER_PROVIDED = "provided"  # the officer recorded the item as provided
CERTIFICATE_TRIGGERS = frozenset({TRIGGER_RESOLVED, TRIGGER_PROVIDED})

# Evidence photos: the ticket attachments that are pictures.
EVIDENCE_CONTENT_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")

NUMBER_PREFIX = "CC"
NUMBER_PATTERN = re.compile(r"^CC-(\d{4})-(\d{4,})$")
NUMBER_ATTEMPTS = 5
TOKEN_BYTES = 32


MAX_SIGNATURE_BYTES = 1024 * 1024
MAX_SIGNATURE_PIXELS = 1200
SIGNATURE_FORMATS = {"PNG": "png", "JPEG": "jpg"}
EDITABLE_WORK_DONE_STATUSES = {AWAITING_OFFICER, RETURNED_FOR_CHANGES}


class CertificateRefused(Exception):
    """The certificate cannot move the way this caller asked."""

    def __init__(self, message, status_code=409):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Who the certificate is about
# ---------------------------------------------------------------------------


def is_service_request(ticket):
    return getattr(ticket, "ticket_type", "") == "SERVICE"


def certificate_applies_to(ticket, trigger):
    """True only for an explicit completion step on a service request.

    ``trigger`` is the action the officer actually took: ``resolved`` (the
    normal Resolve action) or ``provided`` (the item was handed over). Every
    other way a request can end -- forwarded to Procurement, rejected,
    cancelled, closed as a duplicate, by the system or by the requester --
    passes no trigger, so it never gets a certificate.
    """

    if trigger not in CERTIFICATE_TRIGGERS:
        return False
    if ticket is None or not is_service_request(ticket):
        return False
    if trigger == TRIGGER_PROVIDED:
        return ticket.provided_at is not None
    return ticket.status == RESOLVED_STATUS


def certificate_for_ticket(ticket):
    """The ticket's certificate, if it has one. Never raises."""

    if ticket is None or getattr(ticket, "pk", None) is None:
        return None
    try:
        return ticket.certificate
    except ObjectDoesNotExist:
        return None


def certificate_by_number(certificate_no):
    return ServiceCertificate.objects.filter(
        certificate_no=certificate_no,
    ).select_related(
        "service_request",
        "service_request__department",
        "service_request__campus",
        "officer",
    ).first()


def certificate_by_token(token):
    return ServiceCertificate.objects.filter(public_token=token).first()


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def next_certificate_number(year=None):
    """The next free ``CC-<year>-<0000>`` number, counting upwards."""

    year = timezone.localdate().year if year is None else year
    prefix = f"{NUMBER_PREFIX}-{year}-"
    highest = 0
    for number in ServiceCertificate.objects.filter(
        certificate_no__startswith=prefix,
    ).values_list("certificate_no", flat=True):
        match = NUMBER_PATTERN.match(number or "")
        if match and int(match.group(1)) == year:
            highest = max(highest, int(match.group(2)))
    return f"{prefix}{highest + 1:04d}"


def _create_certificate(fields):
    """Create the row with a unique number, retrying if another one won.

    Two officers finishing requests at the same moment can work out the same
    next number. The unique index refuses the loser, and it tries again with
    the number the winner took, so nobody is handed a duplicate.
    """

    last_error = None
    for _attempt in range(NUMBER_ATTEMPTS):
        try:
            with transaction.atomic():
                return ServiceCertificate.objects.create(
                    certificate_no=next_certificate_number(),
                    public_token=secrets.token_urlsafe(TOKEN_BYTES),
                    **fields,
                )
        except IntegrityError as error:
            last_error = error
    raise last_error


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------


def person_name(user):
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    return ((profile.full_name if profile is not None else "") or user.get_username()).strip()


def _work_started_at(ticket):
    return ticket.accepted_at or ticket.approved_at or ticket.createdAt


def _work_completed_at(ticket):
    return ticket.provided_at or ticket.resolved_at or timezone.now()


def _work_done_rows(ticket):
    """What was actually done, taken from the ticket's work log.

    The officer can edit these rows before signing; this is only the starting
    point. Only notes a person wrote count: the system writes its own notes
    when it tells the requester, and those are not work.
    """

    rows = []
    for note in ticket.work_notes.all():
        if note.author_id is None:
            continue
        text = (note.body or "").strip()
        if text:
            rows.append({"description": text, "quantity": ""})
    if not rows:
        summary = (ticket.resolution_summary or "").strip()
        if summary:
            rows.append({"description": summary, "quantity": ""})
    if not rows:
        headline = (ticket.title or ticket.category or "").strip()
        if headline:
            rows.append({"description": headline, "quantity": ""})
    return rows


def content_fields(ticket):
    """The certificate's content, read from its ticket."""

    return {
        "service_request": ticket,
        "officer": ticket.assigned_to,
        "request_number": ticket.ticketNumber,
        "department_name": getattr(ticket.department, "name", "") or "",
        "campus_name": getattr(ticket.campus, "name", "") or "",
        "location": ticket.service_location or "",
        "nature_of_work": (ticket.title or ticket.category or "")[:255],
        "requested_by": (ticket.reportedBy or person_name(ticket.requester))[:255],
        "requested_on": ticket.createdAt,
        "work_started_at": _work_started_at(ticket),
        "work_completed_at": _work_completed_at(ticket),
        "work_done": _work_done_rows(ticket),
    }


def clean_work_done(rows):
    """Validate and normalise the work-done table the officer sent.

    Each row is a description plus an optional quantity. Empty rows are
    dropped; the rest are trimmed and capped so one request cannot store an
    unbounded amount of text.
    """

    if rows is None:
        return []
    if not isinstance(rows, list):
        raise CertificateRefused(
            "The work done must be a list of rows.", status_code=400
        )
    if len(rows) > 50:
        raise CertificateRefused(
            "A certificate can have at most 50 work-done rows.", status_code=400
        )

    cleaned = []
    for row in rows:
        if isinstance(row, str):
            description, quantity = row, ""
        elif isinstance(row, dict):
            description = row.get("description", "")
            quantity = row.get("quantity", "")
        else:
            raise CertificateRefused(
                "Each work-done row needs a description.", status_code=400
            )
        description = str(description or "").strip()[:1000]
        quantity = str(quantity or "").strip()[:50]
        if not description and not quantity:
            continue
        cleaned.append({"description": description, "quantity": quantity})
    if not cleaned:
        raise CertificateRefused(
            "A certificate needs at least one work-done row.", status_code=400
        )
    return cleaned


# ---------------------------------------------------------------------------
# Content hash: the proof an approved certificate has not been altered
# ---------------------------------------------------------------------------


def _stamp(value):
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return timezone.localtime(value).isoformat()
    return str(value)


def _signature_payload(signature):
    payload = {
        "role": signature.role,
        "name": signature.signed_name,
        "method": signature.method,
        "at": _stamp(signature.signed_at),
    }
    # Added only when there is something to say, so certificates approved
    # before these fields existed keep the hash they were approved with.
    if getattr(signature, "comment", ""):
        payload["comment"] = signature.comment
    if getattr(signature, "on_behalf_of", ""):
        payload["on_behalf_of"] = signature.on_behalf_of
    return payload


def content_payload(certificate):
    """Everything a signed certificate promises, in one canonical dict."""

    signatures = sorted(
        certificate.signatures.all(),
        key=lambda signature: signature.role or "",
    )
    return {
        "certificate_no": certificate.certificate_no,
        "request_number": certificate.request_number,
        "department": certificate.department_name,
        "campus": certificate.campus_name,
        "location": certificate.location,
        "nature_of_work": certificate.nature_of_work,
        "requested_by": certificate.requested_by,
        "requested_on": _stamp(certificate.requested_on),
        "work_started_at": _stamp(certificate.work_started_at),
        "work_completed_at": _stamp(certificate.work_completed_at),
        "work_done": [
            {
                "description": str(row.get("description", "")),
                "quantity": str(row.get("quantity", "")),
            }
            for row in (certificate.work_done or [])
            if isinstance(row, dict)
        ],
        "review_comment": certificate.review_comment,
        "review_result": certificate.review_result,
        "approved_at": _stamp(certificate.approved_at),
        "signatures": [_signature_payload(item) for item in signatures],
    }


def compute_content_hash(certificate):
    payload = content_payload(certificate)
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def store_content_hash(certificate):
    """Recompute the certificate's hash from the database and store it."""

    certificate.refresh_from_db()
    value = compute_content_hash(certificate)
    ServiceCertificate.objects.filter(pk=certificate.pk).update(
        content_hash=value
    )
    certificate.content_hash = value
    return value


def is_altered(certificate):
    """True when an approved certificate no longer matches its own hash."""

    if certificate.status != APPROVED or not certificate.content_hash:
        return False
    return compute_content_hash(certificate) != certificate.content_hash


def check_not_altered(certificate, request=None):
    """Log an altered certificate once per read. Returns True when altered."""

    if not is_altered(certificate):
        return False
    current_hash = compute_content_hash(certificate)
    logger.warning(
        "Certificate %s does not match the hash it was approved with.",
        certificate.certificate_no,
    )
    if request is not None:
        user = getattr(request, "user", None)
        actor = user if user is not None and user.is_authenticated else None
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            actor,
            TicketAuditEntry.ACTION_CERTIFICATE_ALTERED,
            field="content_hash",
            old_value=certificate.content_hash,
            new_value=current_hash,
        )
    return True


# ---------------------------------------------------------------------------
# Creation
# ---------------------------------------------------------------------------


def ensure_certificate(ticket, actor=None, created_at=None, trigger=None):
    """Make the certificate for a finished service request, exactly once.

    ``trigger`` must be one of ``CERTIFICATE_TRIGGERS``; a caller that does
    not pass an allowed trigger (a forward, a rejection, a cancel, a duplicate
    closure, the system or the requester) gets no certificate. The second
    allowed call finds the existing certificate and changes nothing.
    """

    if not certificate_applies_to(ticket, trigger):
        return None

    existing = ServiceCertificate.objects.filter(
        service_request_id=ticket.pk
    ).first()
    if existing is not None:
        return existing

    fields = content_fields(ticket)
    if fields["officer"] is None and actor is not None:
        fields["officer"] = actor
    try:
        certificate = _create_certificate(fields)
    except IntegrityError:
        # Another call created it between the check and the insert.
        existing = ServiceCertificate.objects.filter(
            service_request_id=ticket.pk
        ).first()
        if existing is None:
            raise
        return existing

    store_content_hash(certificate)
    record_audit(
        KIND_SERVICE,
        ticket,
        actor,
        TicketAuditEntry.ACTION_CERTIFICATE_CREATED,
        field="certificate",
        new_value=certificate.certificate_no,
        created_at=created_at,
    )
    notify_officer_to_sign(certificate)
    return certificate


# ---------------------------------------------------------------------------
# Signature images
# ---------------------------------------------------------------------------


def _bad_signature(message, status_code=400):
    return CertificateRefused(message, status_code=status_code)


def prepare_signature_image(upload):
    """Check a signature image and re-encode it to a clean PNG.

    Only PNG and JPEG, at most 1 MB. The bytes are decoded and re-drawn
    rather than stored as uploaded, so nothing hidden in the file (or in its
    name) survives, and a 1 MB photo becomes a few tens of kilobytes.
    """

    if upload is None:
        raise _bad_signature("Choose a signature image to upload.")
    if getattr(upload, "size", 0) > MAX_SIGNATURE_BYTES:
        raise _bad_signature("A signature image must be 1 MB or smaller.")

    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(upload)
    except (UnidentifiedImageError, OSError, ValueError):
        raise _bad_signature("That file is not a PNG or JPEG image.") from None
    if image.format not in SIGNATURE_FORMATS:
        raise _bad_signature("A signature image must be a PNG or a JPEG.")

    image = image.convert("RGBA" if image.mode in {"RGBA", "LA", "P"} else "RGB")
    if max(image.size) > MAX_SIGNATURE_PIXELS:
        image.thumbnail((MAX_SIGNATURE_PIXELS, MAX_SIGNATURE_PIXELS))
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return ContentFile(buffer.getvalue(), name="signature.png")


def scan_signature(upload):
    """Ask the virus scanner about an upload, if one is configured.

    Every other upload in this project leaves scanning commented out, so a
    missing scanner must never fail a signature. A scanner that answers is
    obeyed: an infected file is refused.
    """

    from ismp.malware_scanning import (
        MalwareDetected,
        MalwareScannerUnavailable,
        scan_uploaded_file,
    )

    try:
        scan_uploaded_file(upload)
    except MalwareDetected:
        raise _bad_signature("That file did not pass the virus scan.") from None
    except MalwareScannerUnavailable:
        logger.info("No virus scanner available; signature stored unscanned.")


# ---------------------------------------------------------------------------
# Who may do what
# ---------------------------------------------------------------------------


def _scope_covers(user, ticket):
    """True when the ticket sits inside what this user may reach.

    With placements enabled the question is answered by the placements, so it
    keeps working for somebody whose selection covers several places at once --
    the flat filter dictionary cannot express those, and refusing them here
    would hide a certificate from the very person asked to sign it.
    """

    if access.placements_enabled():
        scope = access.scope_or_none(user)
        if scope is None:
            return False
        return scope.allow(
            campus_id=ticket.campus_id,
            department_id=ticket.department_id,
            school_id=ticket.school_id,
        )

    scope = get_queue_scope(user)
    if scope is None:
        return False
    _profile, filters = scope
    return all(
        getattr(ticket, field, None) == value for field, value in filters.items()
    )


def _staff_shortcut(user):
    """Local development only: no identity provider, so Django staff stand in."""

    return (
        not settings.ISMP_AUTH_ENFORCED
        and user is not None
        and user.is_authenticated
        and user.is_staff
    )


def can_view(user, certificate):
    """Who may open a certificate's staff copy.

    The officer who did the work, the Supervisor/Head of that department and
    any Administrator. Each of them keeps their own copy for accountability.
    """

    if user is None or not user.is_authenticated:
        return False
    if _staff_shortcut(user):
        return True

    role = role_for(user)
    if role == ROLE_ADMINISTRATOR:
        return True

    ticket = certificate.service_request
    if role == ROLE_OFFICER:
        return (
            ticket.assigned_to_id == user.pk
            or certificate.officer_id == user.pk
            or _scope_covers(user, ticket)
        )
    if role in {ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD}:
        return _scope_covers(user, ticket)
    return False


def can_edit_work_done(user, certificate):
    return (
        certificate.status in EDITABLE_WORK_DONE_STATUSES
        and can_view(user, certificate)
        and role_for(user) in {ROLE_OFFICER, ROLE_ADMINISTRATOR}
    )


# ---------------------------------------------------------------------------
# The three signing steps
# ---------------------------------------------------------------------------

STEP_OFFICER = CertificateSignature.ROLE_OFFICER
STEP_SUPERVISOR = CertificateSignature.ROLE_SUPERVISOR
STEP_HEAD = CertificateSignature.ROLE_HEAD
STEP_ORDER = (STEP_OFFICER, STEP_SUPERVISOR, STEP_HEAD)

# The ISMP role whose own turn a step is. An Administrator may always sign any
# step, and must sign the ones whose owner is away or missing.
STEP_OWNER_ROLE = {
    STEP_OFFICER: ROLE_OFFICER,
    STEP_SUPERVISOR: ROLE_SUPERVISOR,
    STEP_HEAD: ROLE_DEPARTMENT_HEAD,
}

# What a backup's signature carries: "on behalf of the Department Supervisor".
STEP_ON_BEHALF_OF = {
    STEP_SUPERVISOR: "Department Supervisor",
    STEP_HEAD: "Head of Department",
}

# The status the certificate sits in while each step is waiting.
STEP_WAITING_STATUS = {
    STEP_OFFICER: AWAITING_OFFICER,
    STEP_SUPERVISOR: AWAITING_SUPERVISOR,
    STEP_HEAD: AWAITING_HEAD,
}

# The status that follows a completed step.
STEP_NEXT_STATUS = {
    STEP_OFFICER: AWAITING_SUPERVISOR,
    STEP_SUPERVISOR: AWAITING_HEAD,
}


def is_away(user):
    """True when this person marked themselves away from their certificate work."""

    if user is None:
        return False
    profile = getattr(user, "profile", None)
    return bool(profile is not None and profile.is_away)


def signed_steps(certificate):
    return {
        signature.role
        for signature in certificate.signatures.all()
        if signature.role
    }


def review_step(certificate):
    """The step waiting for a review signature, or "" when none is waiting."""

    if certificate.status == AWAITING_SUPERVISOR:
        return STEP_SUPERVISOR
    if certificate.status == AWAITING_HEAD:
        return STEP_HEAD
    return ""


def can_sign_as_officer(user, certificate):
    return can_sign_step(user, certificate, STEP_OFFICER)


def can_sign_as_supervisor(user, certificate):
    return can_sign_step(user, certificate, STEP_SUPERVISOR)


def can_sign_as_head(user, certificate):
    return can_sign_step(user, certificate, STEP_HEAD)


def can_return_for_changes(user, certificate):
    """True when this caller may send the certificate back for changes."""

    step = review_step(certificate)
    if not step:
        return False
    return can_sign_step(user, certificate, step)


def can_sign_step(user, certificate, step):
    """True when this caller may put their signature on this step.

    The step's own role signs it, and an Administrator may always stand in.
    Nobody signs a step that is not theirs to sign, nobody signs the same
    certificate twice, and a person marked away signs nothing.
    """

    if user is None or not user.is_authenticated:
        return False
    if step not in STEP_ORDER:
        return False

    waiting = STEP_WAITING_STATUS[step]
    allowed_statuses = {waiting}
    if step == STEP_OFFICER:
        # A returned certificate goes back to the officer to fix and sign.
        allowed_statuses.add(RETURNED_FOR_CHANGES)
    if certificate.status not in allowed_statuses:
        return False

    if not can_view(user, certificate):
        return False
    if is_away(user):
        return False
    if step in signed_steps(certificate):
        return False
    # One person puts one signature on a certificate: a supervisor who is also
    # the department's head signs one step, and an Administrator signs the rest.
    if certificate.signatures.filter(user_id=user.pk).exists():
        return False

    role = role_for(user)
    if role == ROLE_ADMINISTRATOR:
        return True
    return role == STEP_OWNER_ROLE[step]


def can_change_public_enabled(user):
    return role_for(user) == ROLE_ADMINISTRATOR


def _role_people(role, ticket, campus_scoped=False):
    """Active people holding ``role`` for this ticket's department and campus.

    With placements enabled the roster comes from the placements themselves.
    That matters in both directions: somebody who holds the role only as a
    second role is still found, and somebody whose profile remembers the role
    but whose placement was withdrawn is not asked to sign a certificate they
    are no longer entitled to.
    """

    if access.placements_enabled():
        code = access.role_code_for_label(role)
        if code is None:
            return []
        if code == access.ADMINISTRATOR_ROLE_CODE:
            # An Administrator signs anywhere; the placement is the whole school.
            holders = access.role_holders_q(code)
        else:
            if not ticket.department_id:
                return []
            holders = access.role_holders_q(
                code,
                department_id=ticket.department_id,
                campus_id=ticket.campus_id if campus_scoped else None,
            )
        return list(
            get_user_model()
            .objects.filter(pk__in=holders, is_active=True)
            .exclude(pk=ticket.requester_id)
            .order_by("pk")
        )

    profiles = UserProfile.objects.filter(role=role)
    if role != ROLE_ADMINISTRATOR:
        if not ticket.department_id:
            return []
        profiles = profiles.filter(department_id=ticket.department_id)
        if campus_scoped and ticket.campus_id is not None:
            profiles = profiles.filter(campus_id=ticket.campus_id)
    return list(
        get_user_model()
        .objects.filter(
            pk__in=profiles.values_list("user_id", flat=True),
            is_active=True,
        )
        .exclude(pk=ticket.requester_id)
        .order_by("pk")
    )


def _signed_user_ids(certificate):
    """Who has already put a signature on this certificate."""

    return set(
        certificate.signatures.exclude(user_id=None).values_list(
            "user_id", flat=True
        )
    )


def step_recipients(certificate, step):
    """Who signs this step next, and who must be told it is their turn.

    The step's own role first: the department's Supervisor for the supervisor
    step, the department's Head for the head step. When that person is away, or
    the school has nobody in that role for the department, an Administrator
    signs instead. If every Administrator is away the certificate still goes to
    all of them rather than to nobody.

    Nobody who has already signed is ever a recipient. One person puts one
    signature on a certificate, so offering a step to somebody who has signed an
    earlier one produces a notification they cannot act on -- and, when they are
    the only candidate, a certificate that nobody can ever move past that step.
    The ladder is therefore filtered by who may still sign, not just by role.
    """

    ticket = certificate.service_request
    owner = STEP_OWNER_ROLE.get(step)
    if owner is None or owner == ROLE_OFFICER:
        return []

    signed = _signed_user_ids(certificate)

    def eligible(people):
        return [person for person in people if person.pk not in signed]

    people = eligible(
        _role_people(owner, ticket, campus_scoped=owner == ROLE_SUPERVISOR)
    )
    if owner == ROLE_SUPERVISOR and not people:
        # Nobody on that campus: the department's supervisor wherever they sit.
        people = eligible(_role_people(owner, ticket))
    available = [person for person in people if not is_away(person)]
    if available:
        return available

    administrators = eligible(_role_people(ROLE_ADMINISTRATOR, ticket))
    free = [person for person in administrators if not is_away(person)]
    if free or administrators:
        return free or administrators

    if people:
        # The role holders exist but every one of them has already signed this
        # certificate, or is away, and no Administrator can step in. Say so
        # plainly instead of logging a "nobody holds the role" that is untrue.
        logger.warning(
            "Certificate %s cannot move past the %s step: every %s has already "
            "signed it or is away, and no Administrator is available.",
            certificate.certificate_no,
            step,
            owner,
        )
        return []

    logger.warning(
        "Certificate %s has nobody to sign it as %s.",
        certificate.certificate_no,
        step,
    )
    return []


def supervisor_recipients(ticket):
    """The people who must sign the supervisor step of this ticket's certificate."""

    certificate = certificate_for_ticket(ticket)
    if certificate is None:
        return []
    return step_recipients(certificate, STEP_SUPERVISOR)


# ---------------------------------------------------------------------------
# Notifications and links
# ---------------------------------------------------------------------------


def staff_link(certificate):
    base = (settings.ISMP_PUBLIC_URL or "").rstrip("/")
    path = (settings.ISMP_STAFF_CERTIFICATES_PATH or "/certificates").rstrip("/")
    return f"{base}{path}/{certificate.certificate_no}"


def public_link(certificate):
    base = (settings.ISMP_PUBLIC_URL or "").rstrip("/")
    path = (settings.ISMP_PUBLIC_CERTIFICATE_PATH or "/verify").rstrip("/")
    return f"{base}{path}/{certificate.public_token}"


def photos_link(certificate):
    return f"{public_link(certificate)}/photos"


def _ticket_number(certificate):
    return certificate.request_number or ""


def _notify(user, title, message, ticket_number):
    if user is None or not user.is_active:
        return None
    return Notification.objects.create(
        user=user,
        kind="ticket",
        title=title[:200],
        message=message,
        ticket_number=ticket_number or "",
    )


def notify_officer_to_sign(certificate):
    """Tell the Action Officer the certificate is ready to review and sign."""

    officer = certificate.officer
    _notify(
        officer,
        f"Completion certificate {certificate.certificate_no} ready to review and sign",
        f"The completion certificate for {_ticket_number(certificate)} is ready. "
        "Check the work done, add anything missing, then sign it.",
        _ticket_number(certificate),
    )
    from ismp.certificate_email import send_to_officer_to_sign

    send_to_officer_to_sign(certificate)


def notify_step_to_sign(certificate, step):
    """Tell the people whose turn it is that the certificate is waiting.

    The step's own role is told; when they are away or missing, every
    Administrator who is not away is told instead.
    """

    recipients = step_recipients(certificate, step)
    ticket_number = _ticket_number(certificate)
    officer = person_name(certificate.officer) or "The Action Officer"

    if step == STEP_SUPERVISOR:
        title = f"Certificate {certificate.certificate_no} is waiting for your signature"
        message = (
            f"{officer} signed off the work on {ticket_number}. Add your review "
            "comment and sign it, then it goes to the Head of Department."
        )
    else:
        title = (
            f"Certificate {certificate.certificate_no} is waiting for the Head "
            "of Department"
        )
        message = (
            f"{officer}'s certificate for {ticket_number} was signed by the "
            "supervisor. Add your comment and sign it to issue the certificate."
        )

    for person in recipients:
        _notify(person, title, message, ticket_number)

    from ismp.certificate_email import (
        send_to_head_to_sign,
        send_to_supervisor_to_sign,
    )

    if step == STEP_SUPERVISOR:
        send_to_supervisor_to_sign(certificate)
    else:
        send_to_head_to_sign(certificate)


def notify_supervisor_to_sign(certificate):
    """Tell the supervisor the officer signed and it is their turn."""

    notify_step_to_sign(certificate, STEP_SUPERVISOR)


def notify_officer_approved(certificate):
    """The issued certificate goes back to the officer, ready to download."""

    ticket_number = _ticket_number(certificate)
    _notify(
        certificate.officer,
        f"Certificate ready to download - {certificate.certificate_no}",
        f"Certificate {certificate.certificate_no} for {ticket_number} is issued. "
        f"Download it as a PDF: {staff_link(certificate)}",
        ticket_number,
    )
    from ismp.certificate_email import send_approved_to_officer

    send_approved_to_officer(certificate)


def notify_officer_returned(certificate):
    ticket_number = _ticket_number(certificate)
    _notify(
        certificate.officer,
        f"Certificate {certificate.certificate_no} needs follow-up",
        certificate.review_comment
        or "The supervisor asked for changes. Fix them and sign again.",
        ticket_number,
    )
    from ismp.certificate_email import send_returned_to_officer

    send_returned_to_officer(certificate)


def notify_reopened_after_approval(certificate):
    """The requester reopened a ticket whose certificate was already approved."""

    ticket_number = _ticket_number(certificate)
    title = f"Ticket {ticket_number} reopened after approval"
    message = (
        f"Certificate {certificate.certificate_no} was already approved when the "
        "requester reopened the ticket. The certificate is kept as it is; the "
        "ticket needs a new resolution."
    )
    people = {certificate.officer_id: certificate.officer}
    for person in supervisor_recipients(certificate.service_request):
        people.setdefault(person.pk, person)
    for person in people.values():
        _notify(person, title, message, ticket_number)


# ---------------------------------------------------------------------------
# Signing
# ---------------------------------------------------------------------------


def _delete_signature_image(signature):
    if not signature.image:
        return
    storage, name = signature.image.storage, signature.image.name
    try:
        storage.delete(name)
    except Exception:  # noqa: BLE001 - a stale file must not block a signature
        logger.warning("A replaced signature image could not be removed.")


def _request_ip(request):
    if request is None:
        return None
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    return forwarded or request.META.get("REMOTE_ADDR") or None


def _request_agent(request):
    if request is None:
        return ""
    return (request.META.get("HTTP_USER_AGENT") or "")[:255]


def _save_signature(
    certificate,
    role,
    user,
    method,
    typed_name,
    image,
    request=None,
    comment="",
    on_behalf_of="",
):
    """Store this person's signature, replacing any earlier one for the role."""

    signature = CertificateSignature.objects.filter(
        certificate=certificate, role=role
    ).first()
    if signature is None:
        signature = CertificateSignature(certificate=certificate, role=role)
    elif signature.image:
        _delete_signature_image(signature)

    signature.user = user
    # The real account name, whatever method was used: a typed signature draws
    # the typed text, it never replaces who the person is.
    signature.signed_name = person_name(user)[:150]
    signature.signer_role = (role_for(user) or "")[:100]
    signature.signed_at = timezone.now()
    signature.method = method
    signature.typed_name = (typed_name or "")[:150]
    signature.comment = (comment or "").strip()[:2000]
    signature.on_behalf_of = (on_behalf_of or "")[:100]
    signature.ip_address = _request_ip(request) or None
    signature.user_agent = _request_agent(request)
    if image is not None:
        signature.image.save("signature.png", image, save=False)
    signature.save()
    return signature


def on_behalf_of_for(user, step):
    """The "on behalf of" wording when an Administrator signs someone's step."""

    if role_for(user) != ROLE_ADMINISTRATOR:
        return ""
    return STEP_ON_BEHALF_OF.get(step, "")


def _lock_hashes(certificate):
    """Freeze the certificate's hash onto it and onto every signature."""

    locked = store_content_hash(certificate)
    CertificateSignature.objects.filter(certificate=certificate).update(
        content_hash=locked
    )
    return locked


def clear_signatures(certificate):
    """Drop every signature and its image: the certificate starts again."""

    for signature in certificate.signatures.all():
        _delete_signature_image(signature)
        signature.delete()


def sign_as_officer(
    certificate,
    user,
    method,
    typed_name="",
    image=None,
    comment="",
    request=None,
):
    """The officer confirms the work done. The certificate goes to the supervisor."""

    if not can_sign_as_officer(user, certificate):
        raise CertificateRefused(
            "Only the Action Officer who did the work can sign this certificate.",
            status_code=403,
        )

    with transaction.atomic():
        signature = _save_signature(
            certificate,
            STEP_OFFICER,
            user,
            method,
            typed_name,
            image,
            request=request,
            comment=comment,
        )
        certificate.status = AWAITING_SUPERVISOR
        certificate.review_comment = ""
        certificate.review_result = ""
        certificate.content_hash = ""
        certificate.save(
            update_fields=[
                "status",
                "review_comment",
                "review_result",
                "content_hash",
                "updated_at",
            ]
        )
        signature.content_hash = store_content_hash(certificate)
        CertificateSignature.objects.filter(pk=signature.pk).update(
            content_hash=signature.content_hash
        )
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            user,
            TicketAuditEntry.ACTION_CERTIFICATE_SIGNED,
            field="officer_signature",
            new_value=certificate.certificate_no,
        )
    notify_step_to_sign(certificate, STEP_SUPERVISOR)
    return certificate


def _require_review_comment(comment):
    comment = (comment or "").strip()[:2000]
    if not comment:
        raise CertificateRefused(
            "Add a comment before signing the certificate.",
            status_code=400,
        )
    return comment


def sign_as_supervisor(
    certificate,
    user,
    method,
    typed_name="",
    image=None,
    comment="",
    satisfactory=True,
    request=None,
):
    """The supervisor checks the work and signs. It then goes to the head."""

    step = STEP_SUPERVISOR
    if not can_sign_step(user, certificate, step):
        raise CertificateRefused(
            "Only the Department Supervisor can sign this step, or an "
            "Administrator standing in while the supervisor is away.",
            status_code=403,
        )
    if not satisfactory:
        return return_for_changes(certificate, user, comment)
    comment = _require_review_comment(comment)

    with transaction.atomic():
        signature = _save_signature(
            certificate,
            step,
            user,
            method,
            typed_name,
            image,
            request=request,
            comment=comment,
            on_behalf_of=on_behalf_of_for(user, step),
        )
        previous_status = certificate.status
        certificate.status = AWAITING_HEAD
        certificate.review_comment = comment
        certificate.review_result = ServiceCertificate.REVIEW_SATISFACTORY
        certificate.save(
            update_fields=[
                "status",
                "review_comment",
                "review_result",
                "updated_at",
            ]
        )
        signature.content_hash = store_content_hash(certificate)
        CertificateSignature.objects.filter(pk=signature.pk).update(
            content_hash=signature.content_hash
        )
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            user,
            TicketAuditEntry.ACTION_CERTIFICATE_SIGNED,
            field="supervisor_signature",
            old_value=previous_status,
            new_value=certificate.status,
        )
    notify_step_to_sign(certificate, STEP_HEAD)
    return certificate


def sign_as_head(
    certificate,
    user,
    method,
    typed_name="",
    image=None,
    comment="",
    satisfactory=True,
    request=None,
):
    """The head of department authorises the work. This issues the certificate."""

    step = STEP_HEAD
    if not can_sign_step(user, certificate, step):
        raise CertificateRefused(
            "Only the Head of Department can sign this step, or an "
            "Administrator standing in while the head is away.",
            status_code=403,
        )
    if not satisfactory:
        return return_for_changes(certificate, user, comment)
    comment = _require_review_comment(comment)

    with transaction.atomic():
        signature = _save_signature(
            certificate,
            step,
            user,
            method,
            typed_name,
            image,
            request=request,
            comment=comment,
            on_behalf_of=on_behalf_of_for(user, step),
        )
        certificate.status = APPROVED
        certificate.approved_at = timezone.now()
        certificate.review_comment = comment
        certificate.review_result = ServiceCertificate.REVIEW_SATISFACTORY
        certificate.save(
            update_fields=[
                "status",
                "approved_at",
                "review_comment",
                "review_result",
                "updated_at",
            ]
        )
        _lock_hashes(certificate)
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            user,
            TicketAuditEntry.ACTION_CERTIFICATE_APPROVED,
            field="status",
            old_value=AWAITING_HEAD,
            new_value=APPROVED,
        )
    notify_officer_approved(certificate)
    return certificate


def return_for_changes(certificate, user, comment):
    """The supervisor or the head sends the work back to the officer to redo.

    Every signature is cleared, because after the officer signs again the work
    has changed: both reviewers must look at it once more.
    """

    step = review_step(certificate)
    if not step:
        raise CertificateRefused(
            "This certificate is not waiting for a review.",
            status_code=409,
        )
    if not can_sign_step(user, certificate, step):
        raise CertificateRefused(
            "Only the person whose turn it is can return the certificate.",
            status_code=403,
        )
    comment = (comment or "").strip()[:2000]
    if not comment:
        raise CertificateRefused(
            "Say what needs following up before returning the certificate.",
            status_code=400,
        )

    with transaction.atomic():
        previous_status = certificate.status
        clear_signatures(certificate)
        certificate.status = RETURNED_FOR_CHANGES
        certificate.review_comment = comment
        certificate.review_result = ServiceCertificate.REVIEW_NEEDS_FOLLOW_UP
        certificate.approved_at = None
        certificate.save(
            update_fields=[
                "status",
                "review_comment",
                "review_result",
                "approved_at",
                "updated_at",
            ]
        )
        store_content_hash(certificate)
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            user,
            TicketAuditEntry.ACTION_CERTIFICATE_RETURNED,
            field="status",
            old_value=previous_status,
            new_value=RETURNED_FOR_CHANGES,
            reason=comment,
        )
    notify_officer_returned(certificate)
    return certificate


def edit_work_done(certificate, user, rows):
    """The officer's work-done rows, while the certificate is still with them."""

    if not can_edit_work_done(user, certificate):
        raise CertificateRefused(
            "The work done can only be changed before the certificate is signed.",
            status_code=403,
        )
    if certificate.status == APPROVED:
        raise CertificateRefused("An approved certificate cannot be changed.")

    with transaction.atomic():
        certificate.work_done = clean_work_done(rows)
        certificate.save(update_fields=["work_done", "updated_at"])
        store_content_hash(certificate)
    return certificate


def set_public_enabled(certificate, user, enabled):
    if not can_change_public_enabled(user):
        raise CertificateRefused(
            "Only an Administrator can switch the public link on or off.",
            status_code=403,
        )
    enabled = bool(enabled)
    if certificate.public_enabled == enabled:
        return certificate
    with transaction.atomic():
        certificate.public_enabled = enabled
        certificate.save(update_fields=["public_enabled", "updated_at"])
        record_audit(
            KIND_SERVICE,
            certificate.service_request,
            user,
            TicketAuditEntry.ACTION_CERTIFICATE_PUBLICITY,
            field="public_enabled",
            old_value="true" if not enabled else "false",
            new_value="true" if enabled else "false",
        )
    return certificate


# ---------------------------------------------------------------------------
# Reopening
# ---------------------------------------------------------------------------


def handle_reopen(ticket, actor=None):
    """The requester reopened the ticket: what happens to its certificate.

    Before approval the certificate goes back to the officer with both
    signatures cleared. After approval the approved certificate is kept
    exactly as it is and only flagged, for both staff sides to see.
    """

    certificate = certificate_for_ticket(ticket)
    if certificate is None:
        return None

    with transaction.atomic():
        previous_status = certificate.status
        if certificate.status == APPROVED:
            if not certificate.reopened_after_approval:
                certificate.reopened_after_approval = True
                certificate.reopened_at = timezone.now()
                certificate.save(
                    update_fields=[
                        "reopened_after_approval",
                        "reopened_at",
                        "updated_at",
                    ]
                )
                record_audit(
                    KIND_SERVICE,
                    ticket,
                    actor,
                    TicketAuditEntry.ACTION_CERTIFICATE_REOPENED,
                    field="reopened_after_approval",
                    old_value="false",
                    new_value="true",
                    reason="Ticket reopened after approval.",
                )
        else:
            clear_signatures(certificate)
            certificate.status = AWAITING_OFFICER
            certificate.review_comment = ""
            certificate.review_result = ""
            certificate.content_hash = ""
            certificate.save(
                update_fields=[
                    "status",
                    "review_comment",
                    "review_result",
                    "content_hash",
                    "updated_at",
                ]
            )
            record_audit(
                KIND_SERVICE,
                ticket,
                actor,
                TicketAuditEntry.ACTION_CERTIFICATE_REOPENED,
                field="status",
                old_value=previous_status,
                new_value=AWAITING_OFFICER,
                reason="Ticket reopened before approval.",
            )
    if certificate.reopened_after_approval:
        notify_reopened_after_approval(certificate)
    return certificate


# ---------------------------------------------------------------------------
# Evidence photos
# ---------------------------------------------------------------------------


def evidence_photos(certificate):
    """The certificate's evidence: the ticket attachments that are pictures."""

    return ServiceRequestAttachment.objects.filter(
        ticket_id=certificate.service_request_id,
        content_type__in=EVIDENCE_CONTENT_TYPES,
    ).order_by("created_at", "pk")
