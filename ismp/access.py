"""The one authorization engine.

Everything that asks "may this person see or do this?" comes through here. The
queues, the certificate ladders, the escalation recipients, the reports and the
resources all consume :func:`placements_covering`, so two screens can never
disagree about whether a placement covers a ticket.

Why a module of its own: ISMP used to answer that question from three columns
on ``UserProfile``. That works for one job in one place and fails for everybody
else, and it fails *silently* -- a Head whose campus is empty simply sees no
tickets, and nothing says why. Authority now comes from
:class:`~ismp.models.RoleGrant`, :class:`~ismp.models.RolePlacement` and
:class:`~ismp.models.UserContext`, and the profile columns are display only.

Two rules shape the code below.

**Nothing is inferred.** A wider scope is never derived from a narrower one: a
campus placement does not cover other campuses, a department placement does not
come from a campus pairing, and an organisation-wide scope is only ever the
Administrator's own row, which the database itself refuses for anyone else.

**Nothing falls back.** A missing, expired or revoked context is an error the
caller must handle, never an empty filter and never an unrestricted one. An
empty filter is the most dangerous possible default here: ``filter(**{})``
matches everything.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import F, IntegerField, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException

from ismp.models import (
    ADMINISTRATOR_ROLE_CODE,
    SCOPE_CAMPUS,
    SCOPE_DEPARTMENT,
    SCOPE_ORGANISATION,
    SCOPE_SCHOOL,
    SELECTION_ALL,
    SELECTION_ONE,
    RolePlacement,
    UserContext,
)

ROLE_OFFICER = "ismp.action_officer"
ROLE_SUPERVISOR = "ismp.department_supervisor"
ROLE_DEPARTMENT_HEAD = "ismp.department_head"

ROLE_LABELS = {
    "ismp.staff": "Staff",
    "ismp.teacher": "Teacher",
    "ismp.public_reporter": "Public Reporter",
    "ismp.action_officer": "Action Officer",
    "ismp.department_supervisor": "Department Supervisor",
    "ismp.department_head": "Department Head",
    "ismp.administrator": "Administrator",
}

ROLE_BY_LABEL = {label: code for code, label in ROLE_LABELS.items()}


def role_code_for_label(label):
    """The code behind a ``UserProfile.role`` label, or ``None``."""

    return ROLE_BY_LABEL.get(str(label or "").strip())


def role_label_for_code(code):
    return ROLE_LABELS.get(code, "")


def placements_enabled():
    """Whether authority comes from placements rather than from the profile.

    Read through the settings object at call time, never cached, so a test can
    flip it per case and so a deployment can flip it without a code change.
    """

    from django.conf import settings

    return bool(getattr(settings, "ISMP_PLACEMENTS_ENABLED", False))


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class AccessConfigurationError(APIException):
    """A deployment problem: the engine was asked for something it cannot do."""

    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_detail = "The authorization engine is not configured for this request."
    default_code = "access_configuration_error"


class NoPlacementError(APIException):
    """The account holds no valid placement for the role it is asking about.

    This is the distinguishable "setup required" state of decision 18: it is
    neither a 401 (the person is signed in) nor a 403 (nobody has said they may
    not), and the client shows a "your account is not set up yet" screen.
    """

    status_code = status.HTTP_409_CONFLICT
    default_detail = (
        "This account has no valid placement yet. An administrator must assign one."
    )
    default_code = "no_placement"


class ContextRequired(APIException):
    """There is no live context and none may be chosen silently."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = "Choose the role and placement to work as."
    default_code = "context_required"


class ContextSuperseded(APIException):
    """The presented handle is not the account's live context.

    Decision 10 makes the context account-wide, so a second device switching
    roles does not create a second context -- it invalidates the first. The
    stale tab is told so plainly and must re-bootstrap; it is never quietly
    re-pointed at a different placement.
    """

    status_code = status.HTTP_409_CONFLICT
    default_detail = (
        "Your working context changed on another device or tab. Reload to continue."
    )
    default_code = "context_superseded"


class AllScopeNotFilterable(APIException):
    """An ALL scope that cannot be written as a flat field dictionary.

    A caller using the legacy ``filter(**scope)`` shape gets this instead of a
    filter that quietly matches more rows than it should.
    """

    status_code = status.HTTP_409_CONFLICT
    default_detail = (
        "This selection covers several placements that cannot be combined into "
        "one filter. Use the context scope helpers instead."
    )
    default_code = "all_scope_not_filterable"


class NotPermitted(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = "You do not have permission to perform this action."
    default_code = "not_permitted"


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------
#
# Capabilities are what a role may *do*, separately from where it may do it.
# Keeping them apart is what stops an organisation-wide scope from silently
# satisfying a department-scoped capability: an Administrator sees everything
# but has no Department Head dashboard (decision 12).

CAP_VIEW_QUEUE = "view_queue"
CAP_WORK_TICKETS = "work_tickets"
CAP_TAKE_UP_TICKETS = "take_up_tickets"
CAP_RESOLVE_TICKETS = "resolve_tickets"
CAP_REASSIGN_TICKETS = "reassign_tickets"
CAP_TRANSFER_TICKETS = "transfer_tickets"
CAP_ESCALATE_TICKETS = "escalate_tickets"
CAP_SIGN_SUPERVISOR = "sign_supervisor"
CAP_SIGN_DEPARTMENT_HEAD = "sign_department_head"
CAP_VIEW_DEPARTMENT_DASHBOARD = "view_department_dashboard"
CAP_VIEW_EXECUTIVE_REPORT = "view_executive_report"
CAP_MANAGE_RESOURCES = "manage_resources"
CAP_ADJUST_RESOURCE_COUNTS = "adjust_resource_counts"
CAP_MANAGE_OFFERINGS = "manage_offerings"
CAP_MANAGE_PLACEMENTS = "manage_placements"
CAP_VIEW_ALL_TICKETS = "view_all_tickets"

# The order matters only for readability; the sets below are what is enforced.
_ROLE_CAPABILITIES = {
    ROLE_OFFICER: frozenset(
        {
            CAP_VIEW_QUEUE,
            CAP_WORK_TICKETS,
            CAP_TAKE_UP_TICKETS,
            CAP_RESOLVE_TICKETS,
            CAP_ADJUST_RESOURCE_COUNTS,
        }
    ),
    ROLE_SUPERVISOR: frozenset(
        {
            CAP_VIEW_QUEUE,
            CAP_WORK_TICKETS,
            CAP_TAKE_UP_TICKETS,
            CAP_RESOLVE_TICKETS,
            CAP_REASSIGN_TICKETS,
            CAP_TRANSFER_TICKETS,
            CAP_ESCALATE_TICKETS,
            CAP_SIGN_SUPERVISOR,
            CAP_MANAGE_RESOURCES,
            CAP_ADJUST_RESOURCE_COUNTS,
        }
    ),
    ROLE_DEPARTMENT_HEAD: frozenset(
        {
            CAP_VIEW_QUEUE,
            CAP_WORK_TICKETS,
            CAP_TAKE_UP_TICKETS,
            CAP_RESOLVE_TICKETS,
            CAP_REASSIGN_TICKETS,
            CAP_TRANSFER_TICKETS,
            CAP_ESCALATE_TICKETS,
            CAP_SIGN_DEPARTMENT_HEAD,
            CAP_VIEW_DEPARTMENT_DASHBOARD,
            CAP_VIEW_EXECUTIVE_REPORT,
            CAP_MANAGE_RESOURCES,
            CAP_ADJUST_RESOURCE_COUNTS,
        }
    ),
    # An Administrator runs the system, not a department. Note what is absent:
    # the department dashboard and the department-head signature. An
    # Administrator performs head-equivalent work from their own dashboard and
    # is recorded as an Administrator when they do.
    ADMINISTRATOR_ROLE_CODE: frozenset(
        {
            CAP_VIEW_QUEUE,
            CAP_WORK_TICKETS,
            CAP_TAKE_UP_TICKETS,
            CAP_RESOLVE_TICKETS,
            CAP_REASSIGN_TICKETS,
            CAP_TRANSFER_TICKETS,
            CAP_ESCALATE_TICKETS,
            CAP_SIGN_SUPERVISOR,
            CAP_MANAGE_RESOURCES,
            CAP_ADJUST_RESOURCE_COUNTS,
            CAP_MANAGE_OFFERINGS,
            CAP_MANAGE_PLACEMENTS,
            CAP_VIEW_ALL_TICKETS,
        }
    ),
}


def capabilities_for(role_code):
    return _ROLE_CAPABILITIES.get(role_code, frozenset())


# ---------------------------------------------------------------------------
# Placements
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlacementRef:
    """One placement, with the locations it actually names resolved.

    ``department_id`` and ``campus_id`` are *effective* values: for a school
    placement they come from the school's offering and the school's campus, so
    a caller never has to know how the row stores itself.
    """

    placement_id: int
    role_code: str
    scope_kind: str
    campus_id: int | None = None
    school_id: int | None = None
    department_id: int | None = None

    @property
    def is_organisation(self):
        return self.scope_kind == SCOPE_ORGANISATION

    def as_dict(self):
        return {
            "placement_id": self.placement_id,
            "role_code": self.role_code,
            "scope_kind": self.scope_kind,
            "campus_id": self.campus_id,
            "school_id": self.school_id,
            "department_id": self.department_id,
        }

    def covers(self, *, campus_id=None, department_id=None, school_id=None):
        """Whether this placement covers a record with these locations.

        Missing values are "not stated" and never match a scoped placement: a
        school placement does not cover a record with no school (decision 19),
        and a campus placement does not cover a record with no campus.
        """

        if self.is_organisation:
            return True
        if self.scope_kind == SCOPE_DEPARTMENT:
            return department_id is not None and department_id == self.department_id
        if self.scope_kind == SCOPE_CAMPUS:
            return (
                department_id is not None
                and campus_id is not None
                and department_id == self.department_id
                and campus_id == self.campus_id
            )
        if self.scope_kind == SCOPE_SCHOOL:
            return (
                department_id is not None
                and campus_id is not None
                and school_id is not None
                and department_id == self.department_id
                and campus_id == self.campus_id
                and school_id == self.school_id
            )
        return False

    def q(self):
        """This placement as a queryset condition.

        The organisation case returns an unrestricted ``Q()``, which is exactly
        why :meth:`ContextScope.ticket_q` refuses to build one for anybody but
        an Administrator holding that placement.
        """

        if self.is_organisation:
            return Q()
        if self.scope_kind == SCOPE_DEPARTMENT:
            return Q(department_id=self.department_id)
        if self.scope_kind == SCOPE_CAMPUS:
            return Q(
                department_id=self.department_id,
                campus_id=self.campus_id,
            )
        if self.scope_kind == SCOPE_SCHOOL:
            return Q(
                department_id=self.department_id,
                campus_id=self.campus_id,
                school_id=self.school_id,
            )
        return Q(pk__in=[])


def _effective_placement_qs(queryset=None):
    """Placements annotated with their effective department and campus.

    ``Coalesce`` rather than a generated column: PostgreSQL generated columns
    cannot reach a joined table, and the department of a campus or school
    placement lives on the offering. A single-source column is a plain ``F``:
    coalescing one expression is not a coalesce, and Django rejects it.
    """

    queryset = queryset if queryset is not None else RolePlacement.objects.all()
    return queryset.annotate(
        effective_department_id=Coalesce(
            "department_id",
            "campus_offering__department_id",
            "school_offering__department_id",
            output_field=IntegerField(),
        ),
        effective_campus_id=Coalesce(
            "campus_offering__campus_id",
            "school_offering__school__campus_id",
            output_field=IntegerField(),
        ),
        effective_school_id=F("school_offering__school_id"),
    )


def _to_ref(row):
    return PlacementRef(
        placement_id=row.pk,
        role_code=row.role_code,
        scope_kind=row.scope_kind,
        campus_id=row.effective_campus_id,
        school_id=row.effective_school_id,
        department_id=row.effective_department_id,
    )


def live_placement_rows(user, role_code=None):
    """Active placements whose offering is still live.

    A placement points at an offering; deactivating the offering withdraws the
    placement without editing a single placement row. That is why the offering
    is joined here rather than trusted at creation time only.
    """

    queryset = _effective_placement_qs(
        RolePlacement.objects.filter(
            user_id=user.pk,
            is_active=True,
            revoked_at__isnull=True,
        )
    ).filter(
        Q(scope_kind=SCOPE_ORGANISATION)
        | Q(scope_kind=SCOPE_DEPARTMENT)
        | Q(campus_offering__is_active=True)
        | Q(school_offering__is_active=True)
    )
    if role_code is not None:
        queryset = queryset.filter(role_code=role_code)
    return queryset.order_by("role_code", "scope_kind", "id")


def live_placements(user, role_code=None):
    """The placements this account may use, optionally for one role only."""

    if user is None or not getattr(user, "is_authenticated", False):
        return []
    return [_to_ref(row) for row in live_placement_rows(user, role_code)]


def placement_ref(placement_id):
    """One placement by id, or ``None`` when it is gone or withdrawn."""

    if not placement_id:
        return None
    row = (
        _effective_placement_qs(
            RolePlacement.objects.filter(
                pk=placement_id,
                is_active=True,
                revoked_at__isnull=True,
            )
        )
        .filter(
            Q(scope_kind=SCOPE_ORGANISATION)
            | Q(scope_kind=SCOPE_DEPARTMENT)
            | Q(campus_offering__is_active=True)
            | Q(school_offering__is_active=True)
        )
        .first()
    )
    return _to_ref(row) if row is not None else None


def placements_covering(
    user,
    *,
    campus_id=None,
    department_id=None,
    school_id=None,
    role_code=None,
):
    """The placements of ``user`` that cover this location. **The** matcher.

    Every recipient ladder, queue and report asks this question, so it is
    answered in one place. ``role_code`` narrows to the role being asked about,
    which is what keeps permissions from different roles from being combined
    (decision 8).
    """

    return [
        ref
        for ref in live_placements(user, role_code)
        if ref.covers(
            campus_id=campus_id,
            department_id=department_id,
            school_id=school_id,
        )
    ]


def covers(user, *, campus_id=None, department_id=None, school_id=None, role_code=None):
    """Whether any placement of ``user`` covers this location."""

    return bool(
        placements_covering(
            user,
            campus_id=campus_id,
            department_id=department_id,
            school_id=school_id,
            role_code=role_code,
        )
    )


def role_holders_q(role_code, *, department_id=None, campus_id=None):
    """The ``user_id`` values of live placements for one role.

    The other half of :func:`placements_covering`: instead of asking "*this
    person's* placements", it asks "*who* holds this role here", which is what a
    recipient ladder and a roster both need. The location is the *effective* one,
    so a campus placement counts towards the department its offering names and a
    school placement counts towards its school's campus;
    ``UserProfile.department`` is never consulted.

    A department-wide placement covers every campus, so it survives a campus
    filter. Returns a queryset of ids, so it can be used as
    ``User.objects.filter(pk__in=role_holders_q(...))`` without loading rows.
    """

    queryset = _effective_placement_qs(
        RolePlacement.objects.filter(
            role_code=role_code,
            is_active=True,
            revoked_at__isnull=True,
        )
    ).filter(
        Q(scope_kind=SCOPE_ORGANISATION)
        | Q(scope_kind=SCOPE_DEPARTMENT)
        | Q(campus_offering__is_active=True)
        | Q(school_offering__is_active=True)
    )
    if department_id is not None:
        queryset = queryset.filter(
            Q(scope_kind=SCOPE_ORGANISATION)
            | Q(effective_department_id=department_id)
        )
    if campus_id is not None:
        queryset = queryset.filter(
            Q(scope_kind=SCOPE_ORGANISATION)
            | Q(scope_kind=SCOPE_DEPARTMENT)
            | Q(effective_campus_id=campus_id)
        )
    return queryset.values("user_id")


# ---------------------------------------------------------------------------
# Scope filters
# ---------------------------------------------------------------------------


class ScopeFilters(dict):
    """A queue filter that also knows what it means.

    It is a real ``dict`` because 79 call sites already do
    ``Model.objects.filter(**filters)``. It also carries the condition and the
    placements, so a caller that can handle several placements uses
    :meth:`apply` and gets the exact answer.

    A non-Administrator scope never degrades to ``{}`` (decision 20). When the
    selection cannot be written as one flat dictionary the constructor raises
    :class:`AllScopeNotFilterable` -- a loud failure rather than a filter that
    matches everything.
    """

    def __init__(self, mapping, *, role_code, selection, placements, condition, organisation=False):
        super().__init__(mapping)
        self.role_code = role_code
        self.selection = selection
        self.placements = tuple(placements)
        self.condition = condition
        self.is_organisation = organisation
        # The label the old code expects where it used ``profile.role``.
        self.role_label = role_label_for_code(role_code)

    def apply(self, queryset):
        """Narrow ``queryset`` to exactly what this scope covers."""

        return queryset.filter(self.condition)

    def allow(self, *, campus_id=None, department_id=None, school_id=None):
        return any(
            placement.covers(
                campus_id=campus_id,
                department_id=department_id,
                school_id=school_id,
            )
            for placement in self.placements
        )

    # Kept for call sites written against the older name.
    allows = allow

    def __getitem__(self, key):
        return super().__getitem__(key)


def _uniform(placements):
    return bool(placements) and len({p.scope_kind for p in placements}) == 1


def _same_department(placements):
    return len({p.department_id for p in placements}) == 1


def build_scope_filters(role_code, selection, placements):
    """Turn a role's selection into the dict that 79 call sites already use."""

    placements = tuple(placements)

    if not placements:
        raise NoPlacementError()

    if any(p.is_organisation for p in placements):
        # Only an Administrator can hold one -- the database says so -- and for
        # an Administrator "everything" is the honest representation.
        condition = Q()
        return ScopeFilters(
            {},
            role_code=role_code,
            selection=selection,
            placements=placements,
            condition=condition,
            organisation=True,
        )

    if selection == SELECTION_ONE or len(placements) == 1:
        placement = placements[0]
        if placement.scope_kind == SCOPE_DEPARTMENT:
            mapping = {"department_id": placement.department_id}
        elif placement.scope_kind == SCOPE_CAMPUS:
            mapping = {
                "department_id": placement.department_id,
                "campus_id": placement.campus_id,
            }
        elif placement.scope_kind == SCOPE_SCHOOL:
            mapping = {
                "department_id": placement.department_id,
                "campus_id": placement.campus_id,
                "school_id": placement.school_id,
            }
        else:  # pragma: no cover - the database forbids other kinds
            raise AccessConfigurationError("Unknown placement scope.")
        return ScopeFilters(
            mapping,
            role_code=role_code,
            selection=selection,
            placements=placements,
            condition=placement.q(),
        )

    # ALL. Only a uniform, single-department selection can be written flat.
    condition = Q(pk__in=[])
    for placement in placements:
        condition |= placement.q()

    if not _uniform(placements) or not _same_department(placements):
        raise AllScopeNotFilterable()

    kind = placements[0].scope_kind
    department_id = placements[0].department_id
    if kind == SCOPE_DEPARTMENT:
        mapping = {"department_id": department_id}
    elif kind == SCOPE_CAMPUS:
        mapping = {
            "department_id": department_id,
            "campus_id__in": sorted({p.campus_id for p in placements}),
        }
    elif kind == SCOPE_SCHOOL:
        mapping = {
            "department_id": department_id,
            "school_id__in": sorted({p.school_id for p in placements}),
        }
    else:  # pragma: no cover
        raise AllScopeNotFilterable()

    return ScopeFilters(
        mapping,
        role_code=role_code,
        selection=selection,
        placements=placements,
        condition=condition,
    )


# ---------------------------------------------------------------------------
# The active context
# ---------------------------------------------------------------------------


class ContextScope:
    """What the account is currently allowed to reach.

    Built from the live :class:`~ismp.models.UserContext` row, never from the
    profile. An ALL selection is recomputed on every request, which is what
    makes a revoked placement shrink the scope immediately instead of waiting
    for the person to choose again.
    """

    def __init__(self, user, context, placements, filters):
        self.user = user
        self.context = context
        self.role_code = context.role_code
        self.selection = context.selection
        self.placements = tuple(placements)
        self.filters = filters

    # -- capability -------------------------------------------------------
    @property
    def capabilities(self):
        return capabilities_for(self.role_code)

    def can(self, capability):
        return capability in self.capabilities

    def require(self, capability):
        if not self.can(capability):
            raise NotPermitted()
        return True

    # -- location ---------------------------------------------------------
    @property
    def is_organisation(self):
        return any(p.is_organisation for p in self.placements)

    @property
    def role_label(self):
        return role_label_for_code(self.role_code)

    def allow(self, *, campus_id=None, department_id=None, school_id=None):
        return self.filters.allow(
            campus_id=campus_id,
            department_id=department_id,
            school_id=school_id,
        )

    allows = allow

    def placement_for(self, *, campus_id=None, department_id=None, school_id=None):
        for placement in self.placements:
            if placement.covers(
                campus_id=campus_id,
                department_id=department_id,
                school_id=school_id,
            ):
                return placement
        return None

    # -- queries ----------------------------------------------------------
    def ticket_q(self):
        """The condition that selects exactly the covered tickets.

        For a non-Administrator this is never an empty ``Q()``: the guards
        below make a bare ``AccessConfigurationError`` preferable to a screen
        that lists the whole school.
        """

        if self.is_organisation:
            if self.role_code != ADMINISTRATOR_ROLE_CODE:
                raise AccessConfigurationError(
                    "Only an Administrator may hold an organisation-wide scope."
                )
            return Q()
        condition = Q(pk__in=[])
        for placement in self.placements:
            condition |= placement.q()
        if not self.placements:
            raise NoPlacementError()
        return condition

    def apply(self, queryset):
        return queryset.filter(self.ticket_q())

    # -- presentation -----------------------------------------------------
    def describe(self):
        return {
            "role_code": self.role_code,
            "role_label": self.role_label,
            "selection": self.selection,
            "scope_kind": (
                self.placements[0].scope_kind
                if len(self.placements) == 1
                else (SCOPE_ORGANISATION if self.is_organisation else "MIXED")
            ),
            "placement_ids": [p.placement_id for p in self.placements],
            "capabilities": sorted(self.capabilities),
        }


def scope_from_placements(user, role_code, selection, placements):
    filters = build_scope_filters(role_code, selection, placements)
    return ContextScope(user, _ShimContext(role_code, selection), placements, filters)


class _ShimContext:
    """A context-shaped record for a scope built without a database row."""

    def __init__(self, role_code, selection):
        self.pk = None
        self.role_code = role_code
        self.selection = selection
        self.placement_id = None


def context_is_live(context, now=None):
    """Whether a context row may still be used.

    Expiry is revocation: a partial index predicate cannot contain ``now()``,
    so "expired" is a stored ``revoked_at`` rather than a timestamp comparison
    the database could have enforced.
    """

    if context.revoked_at is not None:
        return False
    now = now or timezone.now()
    return now < context.idle_expires_at and now < context.absolute_expires_at


def scope_for_context(user, context):
    """Build the :class:`ContextScope` for an already-validated context row."""

    placements = live_placements(user, context.role_code)

    if context.selection == SELECTION_ONE:
        if context.placement_id is None:
            raise ContextSuperseded()
        chosen = next(
            (p for p in placements if p.placement_id == context.placement_id),
            None,
        )
        if chosen is None:
            # The placement behind the selection was withdrawn. Never silently
            # move to another one (decision 17).
            raise ContextSuperseded()
        placements = [chosen]
        if not placements:
            raise NoPlacementError()

    if not placements:
        raise NoPlacementError()

    filters = build_scope_filters(context.role_code, context.selection, placements)
    return ContextScope(user, context, placements, filters)


def live_context_row(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return UserContext.objects.filter(
        user_id=user.pk, revoked_at__isnull=True
    ).first()


def scope_for_user(user):
    """The scope of this account's live context, or an error.

    Raises :class:`ContextSuperseded` when the selection no longer exists and
    :class:`ContextRequired` when there is no live context at all. It never
    picks a placement on its own; auto-selection is the context service's job
    and it only ever chooses when exactly one valid placement exists.
    """

    context = live_context_row(user)
    if context is None:
        raise ContextRequired()
    if context.revoked_at is not None:
        raise ContextSuperseded()
    return scope_for_context(user, context)


def scope_or_none(user):
    """``scope_for_user`` without the exception, for optional-access paths."""

    try:
        return scope_for_user(user)
    except APIException:
        return None


# ---------------------------------------------------------------------------
# Background jobs
# ---------------------------------------------------------------------------


class SystemScope:
    """An explicit non-human actor for management commands and evaluators.

    Requirement: a background job must never inherit somebody's saved active
    context. It also must not borrow an Administrator account, because then the
    audit trail would name a person who was asleep. A job gets a named actor and
    the single capability it exists for, and nothing else.
    """

    SOURCE = "SYSTEM"

    def __init__(self, name, capabilities, *, unrestricted_tickets=False):
        self.name = name
        self.capabilities = frozenset(capabilities)
        self.unrestricted_tickets = unrestricted_tickets
        self.role_code = "ismp.system"
        self.selection = SELECTION_ALL
        self.placements = ()
        self.is_organisation = False

    def can(self, capability):
        return capability in self.capabilities

    def require(self, capability):
        if not self.can(capability):
            raise NotPermitted()
        return True

    def allow(self, **_kwargs):
        return bool(self.unrestricted_tickets)

    def ticket_q(self):
        if not self.unrestricted_tickets:
            raise NotPermitted()
        return Q()

    def apply(self, queryset):
        return queryset.filter(self.ticket_q())

    @property
    def role_label(self):
        return "System"

    def describe(self):
        return {
            "role_code": self.role_code,
            "role_label": "System",
            "actor": self.name,
            "capabilities": sorted(self.capabilities),
        }


# The catalogues of job. Each names only what the job actually needs.
SYSTEM_SLA_EVALUATION = "sla_evaluation"
SYSTEM_CLOSURE_EVALUATION = "closure_evaluation"
SYSTEM_REOPEN_ROUTING = "reopen_routing"
SYSTEM_CONTEXT_SWEEP = "context_sweep"

_SYSTEM_JOBS = {
    SYSTEM_SLA_EVALUATION: (
        "GreenHill ISMP SLA evaluator",
        frozenset({CAP_VIEW_ALL_TICKETS, CAP_ESCALATE_TICKETS}),
    ),
    SYSTEM_CLOSURE_EVALUATION: (
        "GreenHill ISMP closure evaluator",
        frozenset({CAP_VIEW_ALL_TICKETS, CAP_RESOLVE_TICKETS}),
    ),
    SYSTEM_REOPEN_ROUTING: (
        "GreenHill ISMP reopen router",
        frozenset({CAP_VIEW_ALL_TICKETS, CAP_REASSIGN_TICKETS}),
    ),
    SYSTEM_CONTEXT_SWEEP: (
        "GreenHill ISMP context sweeper",
        frozenset(),
    ),
}


def system_scope(job):
    """The explicit actor for a named background job.

    An unknown job name is a programming error, not a default: silently
    granting "everything" to a typo is how a job ends up able to do more than
    anybody intended.
    """

    if job not in _SYSTEM_JOBS:
        raise AccessConfigurationError(f"Unknown system job: {job!r}")
    name, capabilities = _SYSTEM_JOBS[job]
    return SystemScope(name, capabilities, unrestricted_tickets=CAP_VIEW_ALL_TICKETS in capabilities)
