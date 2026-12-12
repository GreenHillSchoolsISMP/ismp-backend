"""The account's own switcher: what it lists, what it sets, what it refuses.

These tests are about the HTTP surface a browser actually calls. Three answers
matter and each has its own reason:

* a listing names the role and place in words, because the panel shows one line
  per assignment and the client must not join tables to draw it;
* a switch is idempotent -- ``PUT`` sets the context and answers with it -- and
  the handle is handed out exactly once;
* a role or place the account does not hold is a 403, while an account holding
  nothing at all stays a 409 "not set up yet". The two are different problems
  and the client shows a different screen for each.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from ismp import access, context_service, placement_service
from ismp.models import (
    Campus,
    CampusDepartmentOffering,
    Department,
    RolePlacement,
    UserContext,
    UserProfile,
)

ENABLED = override_settings(ISMP_PLACEMENTS_ENABLED=True)

ACTION_OFFICER = access.ROLE_OFFICER
HEAD = access.ROLE_DEPARTMENT_HEAD

ME_CONTEXT = "/api/v1/me/context/"


def new_user(username):
    return get_user_model().objects.create_user(username=username)


class MeContextFixture(TestCase):
    def setUp(self):
        self.campus = Campus.objects.create(name="Kibuli Campus")
        self.other_campus = Campus.objects.create(name="Buwaate Campus")
        self.department = Department.objects.create(name="ICT")
        self.other_department = Department.objects.create(name="Facilities")
        CampusDepartmentOffering.objects.create(
            campus=self.campus, department=self.department
        )
        CampusDepartmentOffering.objects.create(
            campus=self.other_campus, department=self.department
        )

        self.user = new_user("officer")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def place_twice(self):
        placement_service.place(
            self.user,
            ACTION_OFFICER,
            campus=self.campus,
            department=self.department,
        )
        placement_service.place(
            self.user,
            ACTION_OFFICER,
            campus=self.other_campus,
            department=self.department,
        )
        return access.live_placements(self.user, ACTION_OFFICER)


@ENABLED
class MeContextReadTests(MeContextFixture):
    def test_each_choice_is_named_role_department_campus(self):
        self.place_twice()

        response = self.client.get(ME_CONTEXT)

        self.assertEqual(response.status_code, 200)
        options = response.data["options"]
        self.assertEqual(len(options), 1)
        labels = [row["label"] for row in options[0]["placements"]]
        self.assertIn("Action Officer · ICT · Kibuli Campus", labels)
        self.assertIn("Action Officer · ICT · Buwaate Campus", labels)
        self.assertTrue(response.data["switchable"])

    def test_a_single_assignment_is_reported_as_not_switchable(self):
        placement_service.place(
            self.user,
            ACTION_OFFICER,
            campus=self.campus,
            department=self.department,
        )

        response = self.client.get(ME_CONTEXT)

        self.assertFalse(response.data["switchable"])
        self.assertEqual(len(response.data["options"][0]["placements"]), 1)

    def test_the_default_placement_is_marked(self):
        placements = self.place_twice()
        row = RolePlacement.objects.get(pk=placements[1].placement_id)
        row.is_default = True
        row.save(update_fields=["is_default"])

        response = self.client.get(ME_CONTEXT)

        option = response.data["options"][0]
        self.assertEqual(option["default_placement_id"], row.pk)
        marked = {
            row["placement_id"]: row["is_default"]
            for row in option["placements"]
        }
        self.assertTrue(marked[row.pk])


@ENABLED
class MeContextSwitchTests(MeContextFixture):
    def test_put_sets_the_context_and_answers_with_it(self):
        first, _second = self.place_twice()

        response = self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": first.placement_id},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("handle", response.data)
        self.assertEqual(response.data["label"], "Action Officer · ICT · Kibuli Campus")
        self.assertEqual(response.data["placement_id"], first.placement_id)
        self.assertEqual(
            UserContext.objects.filter(user=self.user, revoked_at__isnull=True).count(),
            1,
        )

    def test_put_again_replaces_the_live_context_rather_than_adding_one(self):
        first, second = self.place_twice()

        self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": first.placement_id},
            format="json",
        )
        response = self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": second.placement_id},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        live = UserContext.objects.filter(
            user=self.user, revoked_at__isnull=True
        ).get()
        self.assertEqual(live.placement_id, second.placement_id)

    def test_a_role_the_account_does_not_hold_is_a_403(self):
        self.place_twice()

        response = self.client.put(
            ME_CONTEXT, {"role_code": HEAD}, format="json"
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["detail"].code, "not_permitted")

    def test_a_placement_that_belongs_to_somebody_else_is_a_403(self):
        self.place_twice()
        stranger = new_user("stranger")
        placement_service.place(
            stranger,
            ACTION_OFFICER,
            campus=self.campus,
            department=self.department,
        )
        theirs = access.live_placements(stranger, ACTION_OFFICER)[0]

        response = self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": theirs.placement_id},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            UserContext.objects.filter(user=self.user, revoked_at__isnull=True).count(),
            0,
        )

    def test_an_account_holding_nothing_is_still_told_it_is_not_set_up(self):
        response = self.client.put(
            ME_CONTEXT, {"role_code": ACTION_OFFICER}, format="json"
        )

        # 409, not 403: nobody has refused this person anything, they simply
        # have no placement yet.
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"].code, "no_placement")

    def test_delete_stands_the_account_down(self):
        first, _second = self.place_twice()
        context_service.switch(
            self.user,
            ACTION_OFFICER,
            selection=access.SELECTION_ONE,
            placement_id=first.placement_id,
        )

        response = self.client.delete(ME_CONTEXT)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            UserContext.objects.filter(user=self.user, revoked_at__isnull=True).count(),
            0,
        )


@ENABLED
class MeContextRequestScopeTests(MeContextFixture):
    """Every later request is scoped by what the switch stored."""

    def test_a_request_carrying_the_handle_resolves_the_same_context(self):
        first, _second = self.place_twice()

        switched = self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": first.placement_id},
            format="json",
        )
        handle = switched.data["handle"]

        context = context_service.resolve(self.user, handle)
        scope = access.scope_for_context(self.user, context)

        self.assertEqual(scope.filters["campus_id"], first.campus_id)
        self.assertTrue(
            scope.allow(
                campus_id=first.campus_id, department_id=self.department.pk
            )
        )

    def test_a_handle_from_a_superseded_context_is_refused(self):
        first, second = self.place_twice()

        switched = self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": first.placement_id},
            format="json",
        )
        old_handle = switched.data["handle"]

        self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": second.placement_id},
            format="json",
        )

        with self.assertRaises(access.ContextSuperseded):
            context_service.resolve(self.user, old_handle)

    def test_the_session_names_the_active_role_and_place(self):
        first, _second = self.place_twice()
        self.client.put(
            ME_CONTEXT,
            {"role_code": ACTION_OFFICER, "placement_id": first.placement_id},
            format="json",
        )

        from ismp.bff_views import session_payload

        payload = session_payload(self.user)
        context = payload["user"]["context"]

        self.assertEqual(context["role_label"], "Action Officer")
        self.assertEqual(context["scope_label"], "ICT · Kibuli Campus")
        self.assertEqual(context["placement_id"], first.placement_id)

    def test_the_session_omits_the_context_while_the_engine_is_off(self):
        from ismp.bff_views import session_payload

        placement_service.place(
            self.user,
            ACTION_OFFICER,
            campus=self.campus,
            department=self.department,
        )
        UserProfile.objects.get_or_create(user=self.user)

        with override_settings(ISMP_PLACEMENTS_ENABLED=False):
            payload = session_payload(self.user)

        self.assertNotIn("context", payload["user"])
