"""The placement authorization system, tested as behaviour.

Every test here answers a question a person would ask: may this account work on
that ticket, which department is it acting for, what happens when the placement
behind a session disappears. None of them assert on the shape of a helper,
because the whole point of the change is that the answer stops depending on
which screen is asking.

The engine is switched on per test with ``override_settings``. That is not
decoration: ``access.placements_enabled`` reads the setting at call time, so the
same code path is exercised that a deployment flip would exercise.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import APIException
from rest_framework.test import APIRequestFactory, APIClient

from ismp import (
    access,
    audit,
    context_service,
    permissions,
    placement_service,
    requisitions,
    tiers,
)
from ismp.models import (
    ADMINISTRATOR_ROLE_CODE,
    SCOPE_CAMPUS,
    SCOPE_DEPARTMENT,
    SCOPE_ORGANISATION,
    SCOPE_SCHOOL,
    SELECTION_ALL,
    SELECTION_ONE,
    Campus,
    CampusDepartmentOffering,
    Category,
    Department,
    Incident,
    Notification,
    RoleGrant,
    RolePlacement,
    School,
    SchoolDepartmentOffering,
    Subcategory,
    UserContext,
    UserProfile,
)

ENABLED = override_settings(ISMP_PLACEMENTS_ENABLED=True)

ACTION_OFFICER = access.ROLE_OFFICER
SUPERVISOR = access.ROLE_SUPERVISOR
HEAD = access.ROLE_DEPARTMENT_HEAD


def new_user(username):
    return get_user_model().objects.create_user(username=username)


def profile_of(user, **fields):
    profile, _created = UserProfile.objects.get_or_create(user=user)
    for name, value in fields.items():
        setattr(profile, name, value)
    if fields:
        profile.save()
    return profile


class PlacementFixture(TestCase):
    """Two campuses, two departments, one school, and the offerings between."""

    def setUp(self):
        self.campus = Campus.objects.create(name="Main Campus")
        self.other_campus = Campus.objects.create(name="North Campus")
        self.department = Department.objects.create(name="ICT")
        self.other_department = Department.objects.create(name="Facilities")
        self.school = School.objects.create(name="Junior School", campus=self.campus)

        self.campus_offering = CampusDepartmentOffering.objects.create(
            campus=self.campus, department=self.department
        )
        self.other_campus_offering = CampusDepartmentOffering.objects.create(
            campus=self.other_campus, department=self.department
        )
        self.school_offering = SchoolDepartmentOffering.objects.create(
            school=self.school, department=self.department
        )


# ---------------------------------------------------------------------------
# What a placement covers
# ---------------------------------------------------------------------------


@ENABLED
class PlacementCoverageTests(PlacementFixture):
    def test_campus_placement_covers_its_own_campus_only(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        self.assertTrue(
            access.covers(
                user, campus_id=self.campus.pk, department_id=self.department.pk
            )
        )
        self.assertFalse(
            access.covers(
                user,
                campus_id=self.other_campus.pk,
                department_id=self.department.pk,
            )
        )

    def test_campus_placement_does_not_cover_a_ticket_with_no_campus(self):
        """Decision 19: a missing location is not a match."""

        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        self.assertFalse(
            access.covers(user, department_id=self.department.pk, campus_id=None)
        )

    def test_department_placement_covers_every_campus(self):
        user = new_user("head")
        placement_service.place(user, HEAD, department=self.department)

        for campus in (self.campus, self.other_campus):
            self.assertTrue(
                access.covers(
                    user, department_id=self.department.pk, campus_id=campus.pk
                )
            )
        self.assertFalse(
            access.covers(
                user,
                department_id=self.other_department.pk,
                campus_id=self.campus.pk,
            )
        )

    def test_school_placement_reaches_its_campus_through_the_school(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, school=self.school, department=self.department
        )

        [ref] = access.live_placements(user, ACTION_OFFICER)
        self.assertEqual(ref.scope_kind, SCOPE_SCHOOL)
        self.assertEqual(ref.campus_id, self.campus.pk)
        self.assertEqual(ref.department_id, self.department.pk)

    def test_a_profile_role_that_no_placement_backs_grants_nothing(self):
        user = new_user("legacy-officer")
        profile_of(
            user,
            role="Action Officer",
            campus=self.campus,
            department=self.department,
        )

        self.assertEqual(access.live_placements(user), [])
        self.assertFalse(
            access.covers(
                user, campus_id=self.campus.pk, department_id=self.department.pk
            )
        )

    def test_deactivating_an_offering_withdraws_the_placements_that_named_it(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        self.assertEqual(len(access.live_placements(user)), 1)

        placement_service.offer_campus_department(
            self.campus, self.department, active=False
        )

        self.assertEqual(access.live_placements(user), [])
        placement = RolePlacement.objects.get(user=user)
        self.assertEqual(
            placement.revocation_reason, UserContext.REASON_OFFERING_INACTIVE
        )

    def test_a_non_administrator_cannot_be_placed_organisation_wide(self):
        user = new_user("not-an-admin")

        with self.assertRaises(IntegrityError), transaction.atomic():
            RolePlacement.objects.create(
                user=user,
                role_code=SUPERVISOR,
                scope_kind=SCOPE_ORGANISATION,
            )


# ---------------------------------------------------------------------------
# Who holds a role
# ---------------------------------------------------------------------------


@ENABLED
class RoleHolderTests(PlacementFixture):
    def _holders(self, role_code, **location):
        return set(
            access.role_holders_q(role_code, **location).values_list(
                "user_id", flat=True
            )
        )

    def test_a_department_wide_holder_survives_a_campus_filter(self):
        head = new_user("head")
        placement_service.place(head, HEAD, department=self.department)
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        holders = self._holders(
            HEAD, department_id=self.department.pk, campus_id=self.other_campus.pk
        )

        self.assertIn(head.pk, holders)
        self.assertNotIn(officer.pk, holders)

    def test_holders_are_scoped_to_the_department_asked_about(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        self.assertEqual(
            self._holders(ACTION_OFFICER, department_id=self.department.pk),
            {officer.pk},
        )
        self.assertEqual(
            self._holders(ACTION_OFFICER, department_id=self.other_department.pk),
            set(),
        )

    def test_a_withdrawn_grant_removes_the_holder(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        self.assertEqual(
            self._holders(ACTION_OFFICER, department_id=self.department.pk),
            {officer.pk},
        )

        placement_service.revoke_role(officer, ACTION_OFFICER)

        self.assertEqual(
            self._holders(ACTION_OFFICER, department_id=self.department.pk), set()
        )


# ---------------------------------------------------------------------------
# A requisition is matched against placements, not profile columns
# ---------------------------------------------------------------------------


@ENABLED
class RequisitionScopeTests(PlacementFixture):
    """Requisitions carry a campus and a department, and nothing else.

    That makes them a good test of the rule that the acting placement decides:
    the queue and the approver list both used to be read from the profile, so a
    Supervisor who moved campus kept being shown -- and alerted about -- the
    campus they left.
    """

    def test_the_scope_is_used_as_a_filter(self):
        self.assertEqual(
            requisitions._scope_condition(
                {"campus_id": self.campus.pk, "department_id": self.department.pk}
            ),
            Q(campus_id=self.campus.pk, department_id=self.department.pk),
        )

    def test_an_empty_scope_matches_everything(self):
        self.assertEqual(requisitions._scope_condition({}), Q())

    def test_a_school_scope_cannot_be_expressed_and_says_so(self):
        self.assertIsNone(
            requisitions._scope_condition(
                {"department_id": self.department.pk, "school_id": self.school.pk}
            )
        )

    def test_the_supervisor_alerted_is_the_one_placed_there_now(self):
        supervisor = new_user("supervisor")
        profile_of(
            supervisor,
            role=SUPERVISOR,
            campus=self.other_campus,
            department=self.department,
        )
        # The profile still names North Campus; the placement says Main.
        placement_service.place(
            supervisor,
            SUPERVISOR,
            campus=self.campus,
            department=self.department,
        )

        self.assertEqual(
            set(
                requisitions._supervisor_ids(
                    self.campus.pk, self.department.pk
                )
            ),
            {supervisor.pk},
        )
        self.assertEqual(
            set(
                requisitions._supervisor_ids(
                    self.other_campus.pk, self.department.pk
                )
            ),
            set(),
        )


# ---------------------------------------------------------------------------
# Choosing what to work as
# ---------------------------------------------------------------------------


@ENABLED
class ContextSelectionTests(PlacementFixture):
    def test_an_account_with_no_context_is_told_to_choose(self):
        user = new_user("unplaced")

        with self.assertRaises(access.ContextRequired):
            access.scope_for_user(user)

    def test_one_placement_is_selected_without_asking(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        context, _handle = context_service.auto_select(user)

        self.assertEqual(context.role_code, ACTION_OFFICER)
        self.assertEqual(context.selection, SELECTION_ONE)

    def test_two_placements_require_a_choice(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        placement_service.place(
            user,
            ACTION_OFFICER,
            campus=self.other_campus,
            department=self.department,
        )

        with self.assertRaises(access.ContextRequired):
            context_service.auto_select(user)

    def test_switching_narrows_the_scope_to_the_chosen_placement(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        placement_service.place(
            user,
            ACTION_OFFICER,
            campus=self.other_campus,
            department=self.department,
        )
        first = access.live_placements(user, ACTION_OFFICER)[0]

        context, _handle = context_service.switch(
            user,
            ACTION_OFFICER,
            selection=SELECTION_ONE,
            placement_id=first.placement_id,
        )
        scope = access.scope_for_context(user, context)

        self.assertEqual(scope.filters["campus_id"], first.campus_id)
        self.assertTrue(
            scope.allow(
                campus_id=first.campus_id, department_id=self.department.pk
            )
        )
        self.assertFalse(
            scope.allow(
                campus_id=self.other_campus.pk, department_id=self.department.pk
            )
        )

    def test_asking_for_a_placement_that_is_not_yours_is_refused(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        stranger = new_user("stranger")
        placement_service.place(
            stranger,
            ACTION_OFFICER,
            campus=self.other_campus,
            department=self.department,
        )
        theirs = access.live_placements(stranger, ACTION_OFFICER)[0]

        with self.assertRaises(access.NoPlacementError):
            context_service.switch(
                user,
                ACTION_OFFICER,
                selection=SELECTION_ONE,
                placement_id=theirs.placement_id,
            )

    def test_an_all_selection_that_cannot_be_one_filter_is_refused_loudly(self):
        """Decision 20: never degrade a scope into ``filter(**{})``."""

        user = new_user("mixed")
        placement_service.place(
            user, HEAD, department=self.department
        )
        placement_service.place(
            user, HEAD, department=self.other_department
        )

        with self.assertRaises(access.AllScopeNotFilterable):
            context_service.switch(user, HEAD, selection=SELECTION_ALL)

    def test_an_administrator_is_organisation_wide(self):
        admin = new_user("admin")
        placement_service.place(admin, ADMINISTRATOR_ROLE_CODE)

        [ref] = access.live_placements(admin, ADMINISTRATOR_ROLE_CODE)
        self.assertTrue(ref.is_organisation)

        context, _handle = context_service.switch(admin, ADMINISTRATOR_ROLE_CODE)
        scope = access.scope_for_context(admin, context)
        self.assertTrue(scope.is_organisation)
        self.assertTrue(scope.allow(campus_id=self.other_campus.pk))

    def test_an_administrators_capabilities_are_not_a_department_heads(self):
        """Decision 12: capabilities from different roles are never combined."""

        admin_capabilities = access.capabilities_for(ADMINISTRATOR_ROLE_CODE)

        self.assertIn(access.CAP_SIGN_SUPERVISOR, admin_capabilities)
        self.assertIn(access.CAP_VIEW_ALL_TICKETS, admin_capabilities)
        self.assertNotIn(access.CAP_SIGN_DEPARTMENT_HEAD, admin_capabilities)
        self.assertNotIn(access.CAP_VIEW_DEPARTMENT_DASHBOARD, admin_capabilities)


# ---------------------------------------------------------------------------
# A context that is no longer valid
# ---------------------------------------------------------------------------


@ENABLED
class ContextLifetimeTests(PlacementFixture):
    def _officer(self, username="officer"):
        user = new_user(username)
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        return user

    def test_a_second_switch_revokes_the_first(self):
        user = self._officer()
        first, _handle = context_service.auto_select(user)
        context_service.switch(user, ACTION_OFFICER)

        self.assertEqual(
            UserContext.objects.filter(user=user, revoked_at__isnull=True).count(), 1
        )
        first.refresh_from_db()
        self.assertEqual(first.revocation_reason, UserContext.REASON_SWITCHED)

    def test_a_wrong_handle_is_superseded(self):
        user = self._officer()
        _context, handle = context_service.auto_select(user)

        self.assertIsNotNone(context_service.resolve(user, handle))
        with self.assertRaises(access.ContextSuperseded):
            context_service.resolve(user, "not-the-handle")

    def test_revoking_the_placement_supersedes_the_context(self):
        user = self._officer()
        context_service.auto_select(user)
        placement = RolePlacement.objects.get(user=user)

        placement_service.revoke_placement(placement)

        with self.assertRaises(APIException):
            access.scope_for_user(user)

    def test_an_expired_context_is_revoked_and_told_to_reload(self):
        user = self._officer()
        context, _handle = context_service.auto_select(user)
        UserContext.objects.filter(pk=context.pk).update(
            idle_expires_at=timezone.now() - timedelta(minutes=1)
        )

        with self.assertRaises(access.ContextSuperseded):
            context_service.resolve(user)

        context.refresh_from_db()
        self.assertEqual(
            context.revocation_reason, UserContext.REASON_EXPIRED_IDLE
        )

    def test_the_sweeper_revokes_contexts_that_have_run_out(self):
        user = self._officer()
        context, _handle = context_service.auto_select(user)
        # The deadline cannot precede the creation date -- a CHECK constraint
        # says so -- so the row is aged as a whole rather than by moving one
        # end of the interval past the other.
        UserContext.objects.filter(pk=context.pk).update(
            created_at=timezone.now() - timedelta(minutes=10),
            absolute_expires_at=timezone.now() - timedelta(seconds=1),
        )

        swept = context_service.sweep_expired()

        self.assertEqual(swept, 1)
        context.refresh_from_db()
        self.assertIsNotNone(context.revoked_at)

    def test_when_the_engine_is_off_the_profile_still_answers(self):
        user = new_user("legacy")
        profile_of(user, role="Action Officer", campus=self.campus)

        from ismp.campus_queue import role_for

        # The class is switched on; the whole point of this one is the switch
        # being off, which is the state every existing deployment is in.
        with override_settings(ISMP_PLACEMENTS_ENABLED=False):
            self.assertEqual(role_for(user), "Action Officer")


# ---------------------------------------------------------------------------
# The HTTP surface
# ---------------------------------------------------------------------------


@ENABLED
class ContextApiTests(PlacementFixture):
    def setUp(self):
        super().setUp()
        self.user = new_user("officer")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _place_twice(self):
        placement_service.place(
            self.user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        placement_service.place(
            self.user,
            ACTION_OFFICER,
            campus=self.other_campus,
            department=self.department,
        )

    def test_get_lists_the_choices_and_writes_nothing(self):
        self._place_twice()

        response = self.client.get("/api/v1/auth/context/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["operational"])
        self.assertTrue(response.data["pick_required"])
        self.assertEqual(
            UserContext.objects.filter(user=self.user).count(), 0
        )

    def test_get_reports_an_account_that_has_never_been_set_up(self):
        response = self.client.get("/api/v1/auth/context/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["setup_required"])
        self.assertFalse(response.data["pick_required"])

    def test_post_returns_the_handle_exactly_once(self):
        placement_service.place(
            self.user, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        response = self.client.post(
            "/api/v1/auth/context/",
            {"role_code": ACTION_OFFICER, "selection": SELECTION_ONE},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertIn("handle", response.data)
        self.assertEqual(response.data["header"], "X-ISMP-Context")
        later = self.client.get("/api/v1/auth/context/")
        self.assertNotIn("handle", later.data.get("context") or {})

    def test_post_with_a_placement_that_is_not_yours_is_a_conflict(self):
        self._place_twice()
        # Facilities has to be recorded as running on this campus before the
        # person can be placed there at all; the point of the test is the
        # ownership check, not the offering check.
        CampusDepartmentOffering.objects.create(
            campus=self.campus, department=self.other_department
        )
        stranger = new_user("stranger")
        placement_service.place(
            stranger,
            ACTION_OFFICER,
            campus=self.campus,
            department=self.other_department,
        )
        theirs = access.live_placements(stranger, ACTION_OFFICER)[0]

        response = self.client.post(
            "/api/v1/auth/context/",
            {"role_code": ACTION_OFFICER, "placement_id": theirs.placement_id},
            format="json",
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"].code, "no_placement")

    def test_delete_stands_the_account_down(self):
        placement_service.place(
            self.user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(self.user)

        response = self.client.delete("/api/v1/auth/context/")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            UserContext.objects.filter(user=self.user, revoked_at__isnull=True).count(),
            0,
        )

    def test_the_switch_is_refused_while_the_engine_is_off(self):
        placement_service.place(
            self.user, ACTION_OFFICER, campus=self.campus, department=self.department
        )

        with override_settings(ISMP_PLACEMENTS_ENABLED=False):
            response = self.client.post(
                "/api/v1/auth/context/",
                {"role_code": ACTION_OFFICER},
                format="json",
            )

        self.assertEqual(response.status_code, 400)


# ---------------------------------------------------------------------------
# The permission layer
# ---------------------------------------------------------------------------


@ENABLED
class PermissionLayerTests(PlacementFixture):
    def _request(self, user):
        request = APIRequestFactory().get("/api/v1/anything/")
        request.user = user
        return request

    def test_a_missing_context_is_a_409_not_a_403(self):
        user = new_user("unplaced")

        with self.assertRaises(access.ContextRequired):
            permissions.HasOperationalContext().has_permission(
                self._request(user), None
            )

    def test_a_live_context_passes(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(user)

        self.assertTrue(
            permissions.HasOperationalContext().has_permission(
                self._request(user), None
            )
        )

    def test_capability_is_refused_when_the_role_does_not_hold_it(self):
        user = new_user("officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(user)

        class View:
            required_capability = access.CAP_VIEW_DEPARTMENT_DASHBOARD

        with self.assertRaises(access.NotPermitted):
            permissions.HasCapability().has_permission(self._request(user), View())

    def test_is_administrator_ignores_the_profile_role(self):
        user = new_user("pretend-admin")
        profile_of(user, role="Administrator")

        self.assertFalse(
            permissions.IsAdministrator().has_permission(self._request(user), None)
        )

        placement_service.place(user, ADMINISTRATOR_ROLE_CODE)

        self.assertTrue(
            permissions.IsAdministrator().has_permission(self._request(user), None)
        )


# ---------------------------------------------------------------------------
# The pieces that used to read the profile columns
# ---------------------------------------------------------------------------


@ENABLED
class ActingRoleSweepTests(PlacementFixture):
    def test_the_tier_ladder_asks_who_holds_the_role_now(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        supervisor = new_user("supervisor")
        placement_service.place(
            supervisor, SUPERVISOR, campus=self.campus, department=self.department
        )
        head = new_user("head")
        placement_service.place(head, HEAD, department=self.department)

        class Ticket:
            department_id = self.department.pk
            campus_id = self.campus.pk

        ticket = Ticket()

        self.assertEqual(
            tiers.oversight_user_ids(ticket), {supervisor.pk, head.pk}
        )
        self.assertEqual(
            tiers.tier_user_ids(ticket), {officer.pk, supervisor.pk, head.pk}
        )

    def test_the_audit_snapshot_records_the_acting_role_and_place(self):
        user = new_user("officer")
        profile_of(user, role="Action Officer")
        placement_service.place(
            user, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(user)

        snapshot = audit._context_snapshot(user)

        self.assertEqual(snapshot["actor_role_code"], ACTION_OFFICER)
        self.assertEqual(snapshot["actor_scope"], SCOPE_CAMPUS)
        self.assertEqual(snapshot["actor_campus"], "Main Campus")
        self.assertEqual(snapshot["actor_department"], "ICT")

    def test_a_department_head_is_recorded_without_a_campus(self):
        user = new_user("head")
        placement_service.place(user, HEAD, department=self.department)
        context_service.auto_select(user)

        snapshot = audit._context_snapshot(user)

        self.assertEqual(snapshot["actor_scope"], SCOPE_DEPARTMENT)
        self.assertEqual(snapshot["actor_department"], "ICT")
        self.assertEqual(snapshot["actor_campus"], "")

    def test_the_snapshot_is_empty_and_harmless_when_the_engine_is_off(self):
        user = new_user("officer")

        with override_settings(ISMP_PLACEMENTS_ENABLED=False):
            self.assertEqual(audit._context_snapshot(user), {})

    def test_grants_and_placements_are_separate_facts(self):
        user = new_user("granted-only")
        placement_service.grant_role(user, ACTION_OFFICER)

        self.assertEqual(
            list(RoleGrant.objects.filter(user=user).values_list("role_code", flat=True)),
            [ACTION_OFFICER],
        )
        self.assertEqual(access.live_placements(user), [])
        self.assertEqual(context_service.selectable_roles(user), [])


# ---------------------------------------------------------------------------
# Notifications name tickets, so they are authorized too
# ---------------------------------------------------------------------------


@ENABLED
class NotificationScopeTests(PlacementFixture):
    """A notification is a link, and a link is a leak if it is not authorized."""

    def setUp(self):
        super().setUp()
        self.category = Category.objects.create(
            department=self.department, name="Hardware"
        )
        self.subcategory = Subcategory.objects.create(
            category=self.category, name="Laptop", priority="P3", sla="24 hours"
        )

    def ticket(self, number, *, campus, requester=None):
        return Incident.objects.create(
            department=self.department,
            category=self.category,
            subcategory=self.subcategory,
            campus=campus,
            title=f"Ticket {number}",
            location="Block A",
            description="x",
            priority="P3",
            sla="24 hours",
            status="OPEN",
            ticket_number=number,
            requester=requester,
        )

    def notify(self, user, number):
        return Notification.objects.create(
            user=user, kind="ticket", title=number, ticket_number=number
        )

    def acting_client(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def listed_numbers(self, client):
        response = client.get(reverse("notification-list"))
        self.assertEqual(response.status_code, 200)
        return {row["ticket_number"] for row in response.json()}

    def test_a_notification_for_a_ticket_outside_the_acting_scope_is_withheld(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(officer)

        self.ticket("INC-MAIN", campus=self.campus)
        self.ticket("INC-NORTH", campus=self.other_campus)
        self.notify(officer, "INC-MAIN")
        self.notify(officer, "INC-NORTH")
        self.notify(officer, "")

        listed = self.listed_numbers(self.acting_client(officer))

        self.assertIn("INC-MAIN", listed)
        self.assertNotIn("INC-NORTH", listed)
        self.assertIn("", listed)

    def test_a_requester_always_sees_their_own_ticket(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(officer)

        self.ticket("INC-OWN", campus=self.other_campus, requester=officer)
        self.notify(officer, "INC-OWN")

        self.assertIn("INC-OWN", self.listed_numbers(self.acting_client(officer)))

    def test_without_a_live_context_ticket_notifications_are_withheld(self):
        """An unanswerable question defaults to not shown, never to shown."""

        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        self.ticket("INC-MAIN", campus=self.campus)
        self.notify(officer, "INC-MAIN")
        self.notify(officer, "")

        listed = self.listed_numbers(self.acting_client(officer))

        self.assertNotIn("INC-MAIN", listed)
        self.assertIn("", listed)

    def test_marking_a_withheld_notification_read_is_a_404(self):
        officer = new_user("officer")
        placement_service.place(
            officer, ACTION_OFFICER, campus=self.campus, department=self.department
        )
        context_service.auto_select(officer)
        self.ticket("INC-NORTH", campus=self.other_campus)
        hidden = self.notify(officer, "INC-NORTH")

        response = self.acting_client(officer).post(
            reverse("notification-read", args=[hidden.pk])
        )

        self.assertEqual(response.status_code, 404)
        hidden.refresh_from_db()
        self.assertFalse(hidden.read)

    def test_the_filter_is_inert_while_the_engine_is_off(self):
        officer = new_user("officer")
        profile_of(officer, role="Action Officer")
        self.ticket("INC-NORTH", campus=self.other_campus)
        self.notify(officer, "INC-NORTH")

        with override_settings(ISMP_PLACEMENTS_ENABLED=False):
            self.assertIn("INC-NORTH", self.listed_numbers(self.acting_client(officer)))

