"""Issue, resolve, switch and revoke the account's active working context.

An account may hold several roles in several places, but it acts as exactly one
of them at a time -- on every device at once. This module owns that single rule.

Three things here are worth reading before changing anything.

**The browser never names a placement.** A data request carries nothing but an
opaque handle; the server reads the persisted row and decides. If the client
could name a placement, the client would be the authority, and the whole point
of decision 14 would be lost.

**Expiry is revocation.** PostgreSQL requires an index predicate to be
immutable, so "live" cannot be ``now() < expires_at``. The sweeper writes
``revoked_at`` and liveness is ``revoked_at IS NULL``.

**A switch is serialised on the user row.** Two switches arriving together must
not both create a context; the partial unique index would raise, so the work is
serialised before it gets there and the loser supersedes the winner's row
cleanly.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from ismp import access
from ismp.access import (
    ADMINISTRATOR_ROLE_CODE,
    ContextRequired,
    ContextSuperseded,
    NoPlacementError,
)
from ismp.models import (
    SCOPE_DEPARTMENT,
    SCOPE_ORGANISATION,
    SCOPE_SCHOOL,
    RoleContextSwitch,
    RoleGrant,
    RolePlacement,
    UserContext,
)

# How often a context's idle clock is written back. Sliding it on every request
# would mean a write per page; a minute of slack changes nothing a person can
# observe.
TOUCH_INTERVAL_SECONDS = 60

HANDLE_BYTES = 32


# ---------------------------------------------------------------------------
# Handles
# ---------------------------------------------------------------------------


def hash_handle(raw_handle):
    """The only form of a handle that is ever stored or logged."""

    key = (settings.TOKEN_ENCRYPTION_KEY or "ismp-context").encode()
    return hmac.new(
        key, f"context:{raw_handle}".encode(), hashlib.sha256
    ).hexdigest()


def new_handle():
    return secrets.token_urlsafe(HANDLE_BYTES)


def context_header_name():
    """The request header a browser presents its handle in."""

    return (getattr(settings, "ISMP_CONTEXT_HEADER", "X-ISMP-Context") or "").strip() or (
        "X-ISMP-Context"
    )


def presented_handle(request):
    """The handle a request carries, or ``""``.

    A header, never a query parameter and never a path segment: a handle in a
    URL is a handle in an access log and in a ``Referer``.
    """

    if request is None:
        return ""
    name = context_header_name()
    meta_key = "HTTP_" + name.upper().replace("-", "_")
    headers = getattr(request, "headers", None)
    if headers is not None:
        value = headers.get(name)
        if value:
            return str(value).strip()
    meta = getattr(request, "META", None) or {}
    return str(meta.get(meta_key) or "").strip()


# ---------------------------------------------------------------------------
# Lifetimes
# ---------------------------------------------------------------------------


def _absolute_deadline(now=None):
    now = now or timezone.now()
    absolute = int(getattr(settings, "ISMP_SESSION_MAX_SECONDS", 8 * 60 * 60))
    return now + timedelta(seconds=absolute)


def idle_expiry(now=None, absolute=None):
    now = now or timezone.now()
    idle = int(getattr(settings, "ISMP_SESSION_IDLE_SECONDS", 2 * 60 * 60))
    candidate = now + timedelta(seconds=idle)
    if absolute is not None and candidate > absolute:
        return absolute
    return candidate


def is_expired(context, now=None):
    now = now or timezone.now()
    return now >= context.idle_expires_at or now >= context.absolute_expires_at


def expiry_reason(context, now=None):
    now = now or timezone.now()
    if now >= context.absolute_expires_at:
        return UserContext.REASON_EXPIRED_ABSOLUTE
    return UserContext.REASON_EXPIRED_IDLE


# ---------------------------------------------------------------------------
# Revocation
# ---------------------------------------------------------------------------


def revoke(context, reason, when=None):
    """Revoke one context row. Idempotent."""

    if context is None or context.revoked_at is not None:
        return False
    UserContext.objects.filter(pk=context.pk, revoked_at__isnull=True).update(
        revoked_at=when or timezone.now(),
        revocation_reason=reason,
    )
    return True


def revoke_live(user, reason, when=None):
    """Revoke whatever this account is currently acting as."""

    return UserContext.objects.filter(
        user_id=user.pk, revoked_at__isnull=True
    ).update(revoked_at=when or timezone.now(), revocation_reason=reason)


def revoke_live_by_id(user_id, reason, when=None):
    """``revoke_live`` for a caller that holds an id rather than a user.

    Sign-out has the session row, which stores ``user_id``; loading a whole
    user object just to read its primary key would be a wasted query in the
    most common sign-out path.
    """

    if not user_id:
        return 0
    return UserContext.objects.filter(
        user_id=user_id, revoked_at__isnull=True
    ).update(revoked_at=when or timezone.now(), revocation_reason=reason)


def revoke_for_role(user, role_code, reason):
    """Revoke the live context when it is acting as ``role_code``.

    Only when it is: a grant being withdrawn from a role the person is not
    currently acting as changes nothing about the context they are in.
    """

    context = access.live_context_row(user)
    if context is not None and context.role_code == role_code:
        return revoke(context, reason)
    return False


def revoke_naming_placement(placement, reason):
    """Revoke any ONE context whose selection was this placement.

    An ALL context is not revoked: its scope is computed from the live
    placements on every request, so it shrinks by itself. Revoking it would
    throw somebody out of a role they still legitimately hold.
    """

    revoked = 0
    for context in UserContext.objects.filter(
        placement_id=placement.pk, revoked_at__isnull=True
    ):
        if revoke(context, reason):
            revoked += 1
    return revoked


def revoke_naming_offering(campus_offering_ids=None, school_offering_ids=None, reason=None):
    """Revoke ONE contexts that selected a placement built on a dead offering.

    ALL contexts are left alone for the same reason as above: the join in
    ``access.live_placement_rows`` already drops the placement, so ALL shrinks
    without a second write.
    """

    reason = reason or UserContext.REASON_OFFERING_INACTIVE
    placements = RolePlacement.objects.filter(
        Q(campus_offering_id__in=campus_offering_ids or [])
        | Q(school_offering_id__in=school_offering_ids or [])
    )
    revoked = 0
    for placement in placements:
        revoked += revoke_naming_placement(placement, reason)
    return revoked


def sweep_expired(now=None):
    """Revoke every context past either clock. Returns how many.

    Called by the ``run_context_sweeper`` command. Expiry has to happen even
    when nobody is looking, because a context that only expires when it is used
    is a context that never expires for a stolen handle.
    """

    now = now or timezone.now()
    expired_idle = UserContext.objects.filter(
        revoked_at__isnull=True, idle_expires_at__lte=now
    )
    expired_absolute = UserContext.objects.filter(
        revoked_at__isnull=True, absolute_expires_at__lte=now
    )
    count = expired_absolute.update(
        revoked_at=now, revocation_reason=UserContext.REASON_EXPIRED_ABSOLUTE
    )
    count += expired_idle.update(
        revoked_at=now, revocation_reason=UserContext.REASON_EXPIRED_IDLE
    )
    return count


# ---------------------------------------------------------------------------
# Grants and placements
# ---------------------------------------------------------------------------


def live_grants(user):
    """The role codes this account holds right now."""

    return list(
        RoleGrant.objects.filter(user_id=user.pk, revoked_at__isnull=True)
        .order_by("role_code")
        .values_list("role_code", flat=True)
    )


def placements_by_role(user):
    """Every usable placement grouped by the role it belongs to."""

    grouped = {}
    for ref in access.live_placements(user):
        grouped.setdefault(ref.role_code, []).append(ref)
    return grouped


def selectable_roles(user):
    """Roles the account may actually act as: granted *and* placed."""

    granted = set(live_grants(user))
    grouped = placements_by_role(user)
    return sorted(role for role in granted if grouped.get(role))


# ---------------------------------------------------------------------------
# Creating a context
# ---------------------------------------------------------------------------


def _validate_selection(user, role_code, selection, placement_id):
    granted = set(live_grants(user))
    if role_code not in granted:
        raise NoPlacementError()

    placements = access.live_placements(user, role_code)
    if role_code == ADMINISTRATOR_ROLE_CODE:
        # An Administrator's only scope is the organisation. Every other shape
        # is refused by a database constraint anyway; refusing it here says why.
        placements = [p for p in placements if p.is_organisation]

    if not placements:
        raise NoPlacementError()

    if selection == access.SELECTION_ONE:
        if placement_id is None:
            if len(placements) != 1:
                raise ContextRequired()
            return placements[0]
        chosen = next((p for p in placements if p.placement_id == placement_id), None)
        if chosen is None:
            # Asking for a placement that is not yours is a rejected request,
            # not a fallback to one that is.
            raise NoPlacementError()
        return chosen

    # ALL names no placement, so it can only be accepted if the set it covers
    # can be written as one filter. Proving that here means the refusal arrives
    # while the person is choosing a role, instead of at the first screen that
    # asks the scope a question (decision 20: never degrade to ``filter()``).
    access.build_scope_filters(role_code, selection, placements)
    return None


def _create(user, role_code, selection, placement, source, supersede_reason):
    """Write the new live row, superseding whatever was there."""

    now = timezone.now()
    absolute = _absolute_deadline(now)
    raw = new_handle()

    # ``placement`` is a PlacementRef -- the engine's read view of a row -- and
    # both tables here hold a foreign key, so what is stored is its id.
    selected_id = placement.placement_id if placement is not None else None

    previous = access.live_context_row(user)
    if previous is not None:
        revoke(previous, supersede_reason, when=now)

    try:
        context = UserContext.objects.create(
            user_id=user.pk,
            role_code=role_code,
            selection=selection,
            placement_id=selected_id,
            handle_hash=hash_handle(raw),
            created_at=now,
            last_used_at=now,
            idle_expires_at=idle_expiry(now, absolute),
            absolute_expires_at=absolute,
        )
    except IntegrityError:  # pragma: no cover - serialised by the caller
        raise ContextSuperseded() from None

    RoleContextSwitch.objects.create(
        user_id=user.pk,
        from_context=previous,
        to_context=context,
        role_code=role_code,
        selection=selection,
        placement_id=selected_id,
        source=source,
    )
    return context, raw


def _locked(user):
    """Serialise switches on the account row.

    ``select_for_update`` on the user is what makes "exactly one live context"
    hold under two simultaneous requests, rather than relying on the unique
    index to raise and be handled afterwards.
    """

    from django.contrib.auth import get_user_model

    return get_user_model().objects.select_for_update().filter(pk=user.pk).first()


def switch(user, role_code, *, selection=None, placement_id=None, source=RoleContextSwitch.SOURCE_USER):
    """Make ``user`` act as ``role_code`` with this selection. Returns (context, handle).

    ``selection`` defaults to ONE when a single placement is available,
    otherwise ALL, so an ordinary "switch role" button needs no extra decision
    from the caller.
    """

    if selection is None:
        placements = access.live_placements(user, role_code)
        selection = (
            access.SELECTION_ONE if len(placements) == 1 else access.SELECTION_ALL
        )

    with transaction.atomic():
        locked = _locked(user)
        if locked is None:
            raise NoPlacementError()
        placement = _validate_selection(user, role_code, selection, placement_id)
        return _create(
            user,
            role_code,
            selection,
            placement,
            source,
            UserContext.REASON_SWITCHED,
        )


def candidate_selections(user):
    """Every (role, selection, placement) the account could choose from.

    Presented by bootstrap so the client can draw a role picker without asking
    the server a second time. Each placement carries the names a person reads
    ("Department Head · ICT · Kibuli Campus"), never just ids: the client must
    not have to join three tables to draw one line of text.
    """

    granted = set(live_grants(user))
    wanted = {}
    for ref in access.live_placements(user):
        if ref.role_code not in granted:
            continue
        wanted.setdefault(ref.role_code, []).append(ref)

    defaults = set(
        RolePlacement.objects.filter(
            user_id=user.pk,
            is_default=True,
            is_active=True,
            revoked_at__isnull=True,
        ).values_list("pk", flat=True)
    )

    options = []
    for role_code in sorted(wanted):
        placements = wanted[role_code]
        entry = {
            "role_code": role_code,
            "role_label": access.role_label_for_code(role_code),
            "placements": describe_placements(placements, defaults=defaults),
            "supports_all": len(placements) > 1,
            "default_placement_id": next(
                (
                    ref.placement_id
                    for ref in placements
                    if ref.placement_id in defaults
                ),
                None,
            ),
        }
        options.append(entry)
    return options


# ---------------------------------------------------------------------------
# Presentation
# ---------------------------------------------------------------------------
#
# The engine thinks in ids; a person reads names. Everything below turns one
# into the other in a single place, so the switcher, the toast and the header
# can never disagree about what a placement is called.


def _name_map(model, ids):
    return dict(model.objects.filter(pk__in=ids).values_list("pk", "name"))


def describe_placement(ref, *, campuses=None, departments=None, schools=None, is_default=False):
    """One placement, named: role, department and the place it covers.

    ``label`` is the whole line ("Department Head · ICT · Kibuli Campus") and
    ``scope_label`` is the place alone ("ICT · Kibuli Campus"), which is what a
    toast puts after the role it already names.
    """

    role_label = access.role_label_for_code(ref.role_code)
    department = (departments or {}).get(ref.department_id) or ""
    campus = (campuses or {}).get(ref.campus_id) or ""
    school = (schools or {}).get(ref.school_id) or ""

    if ref.scope_kind == SCOPE_ORGANISATION:
        parts = ["All schools"]
    elif ref.scope_kind == SCOPE_DEPARTMENT:
        parts = [department, "All campuses"]
    elif ref.scope_kind == SCOPE_SCHOOL:
        parts = [department, campus, school]
    else:
        parts = [department, campus]

    scope_label = " · ".join(part for part in parts if part)
    payload = ref.as_dict()
    payload.update(
        {
            "role_label": role_label,
            "department": department or None,
            "campus": campus or None,
            "school": school or None,
            "scope_label": scope_label,
            "label": " · ".join(part for part in (role_label, scope_label) if part),
            "is_default": bool(is_default),
        }
    )
    return payload


def describe_placements(refs, *, defaults=None):
    """The named form of every placement in ``refs``, in two extra queries."""

    refs = list(refs)
    if not refs:
        return []
    from ismp.models import Campus, Department, School

    campuses = _name_map(Campus, {r.campus_id for r in refs if r.campus_id})
    departments = _name_map(
        Department, {r.department_id for r in refs if r.department_id}
    )
    schools = _name_map(School, {r.school_id for r in refs if r.school_id})
    defaults = defaults or set()
    return [
        describe_placement(
            ref,
            campuses=campuses,
            departments=departments,
            schools=schools,
            is_default=ref.placement_id in defaults,
        )
        for ref in refs
    ]


def describe_active(user):
    """The live context as the header reads it, or ``None`` when there is none.

    Used by the session payload so the account menu can name the role and place
    on the first paint, without a second request. A context whose placement has
    been withdrawn is reported as absent rather than described from a stale row.
    """

    if not access.placements_enabled():
        return None
    context = access.live_context_row(user)
    if context is None or not access.context_is_live(context):
        return None
    try:
        scope = access.scope_for_context(user, context)
    except (ContextSuperseded, NoPlacementError):
        return None
    return describe_scope(scope)


def describe_scope(scope):
    """A resolved scope, named for people rather than for the database."""

    payload = scope.describe()
    described = describe_placements(scope.placements)
    payload["placements"] = described

    if scope.selection == access.SELECTION_ONE and described:
        payload["placement_id"] = described[0]["placement_id"]
        payload["scope_label"] = described[0]["scope_label"]
        payload["label"] = described[0]["label"]
        return payload

    # ALL: the same role across several places, so the line names the set.
    departments = {row["department"] for row in described if row["department"]}
    if len(departments) == 1:
        scope_label = f"{departments.pop()} · All campuses"
    else:
        scope_label = f"{len(described)} places"
    payload["scope_label"] = scope_label
    payload["label"] = " · ".join(
        part for part in (payload.get("role_label"), scope_label) if part
    )
    return payload



def auto_select(user):
    """Choose a context only when the choice is not a choice.

    Decision 16: exactly one valid placement, or an explicitly approved
    default. Anything else is :class:`ContextRequired` -- a person must pick,
    and the server must not guess on their behalf.
    """

    granted = set(live_grants(user))
    candidates = [
        ref for ref in access.live_placements(user) if ref.role_code in granted
    ]

    if not candidates:
        raise NoPlacementError()

    defaults = list(
        RolePlacement.objects.filter(
            user_id=user.pk,
            is_default=True,
            is_active=True,
            revoked_at__isnull=True,
        ).order_by("id")
    )
    for placement in defaults:
        ref = access.placement_ref(placement.pk)
        if ref is not None and ref.role_code in granted:
            context, raw = switch(
                user,
                ref.role_code,
                selection=access.SELECTION_ONE,
                placement_id=ref.placement_id,
                source=RoleContextSwitch.SOURCE_AUTO,
            )
            return context, raw

    if len(candidates) == 1:
        ref = candidates[0]
        context, raw = switch(
            user,
            ref.role_code,
            selection=access.SELECTION_ONE,
            placement_id=ref.placement_id,
            source=RoleContextSwitch.SOURCE_AUTO,
        )
        return context, raw

    raise ContextRequired()


# ---------------------------------------------------------------------------
# Resolving a request
# ---------------------------------------------------------------------------


def touch(context, now=None):
    """Slide the idle clock, at most once a minute."""

    now = now or timezone.now()
    if (now - context.last_used_at).total_seconds() < TOUCH_INTERVAL_SECONDS:
        return
    new_idle = idle_expiry(now, context.absolute_expires_at)
    UserContext.objects.filter(pk=context.pk, revoked_at__isnull=True).update(
        last_used_at=now, idle_expires_at=new_idle
    )
    context.last_used_at = now
    context.idle_expires_at = new_idle


def resolve(user, handle=""):
    """The live context for this account, checked against the handle presented.

    Raises :class:`ContextSuperseded` when the presented handle is not the live
    one -- that is the tab that switched elsewhere, and it must reload rather
    than continue against a scope its screen does not describe.
    """

    context = access.live_context_row(user)
    if context is None:
        raise ContextRequired()

    if is_expired(context):
        revoke(context, expiry_reason(context))
        raise ContextSuperseded()

    if handle:
        if not hmac.compare_digest(context.handle_hash, hash_handle(handle)):
            raise ContextSuperseded()
    else:
        # A device that never created the context has no handle to present.
        # The row is still authoritative; only a *wrong* handle is a conflict.
        pass

    touch(context)
    return context


def resolve_for_request(request):
    """Resolve the context of an already-authenticated request.

    Called from the permission layer, i.e. after DRF has run authentication, so
    ``request.user`` and ``request.auth`` are both settled. Ordinary Django
    middleware runs before that and would see ``AnonymousUser``.

    Returns ``None`` when placements are disabled, when the request is
    anonymous, or when the account simply has no context yet -- the last case
    is what makes ``/api/auth/context/`` reachable while "not configured".
    """

    if not access.placements_enabled():
        return None
    if request is None:
        return None
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None

    cached = getattr(request, "_ismp_context", None)
    if cached is not None:
        return cached

    context = resolve(user, presented_handle(request))
    setattr(request, "_ismp_context", context)
    return context


def scope_for_request(request):
    """The :class:`access.ContextScope` for a request, or raise."""

    context = resolve_for_request(request)
    if context is None:
        raise ContextRequired()
    return access.scope_for_context(request.user, context)


def ensure(user, handle=""):
    """Resolve, or auto-select when the account has never chosen.

    Used by the queue entry points so an account with exactly one placement
    starts working on its first request, while an account with several is asked
    to choose.
    """

    try:
        return resolve(user, handle)
    except ContextRequired:
        context, raw = auto_select(user)
        return context
