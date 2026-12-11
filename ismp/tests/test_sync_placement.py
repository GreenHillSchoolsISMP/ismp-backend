from django.contrib.auth import get_user_model
from django.test import TestCase

from ismp.auth_roles import sync_placement
from ismp.models import Campus, Department, UserProfile


class SyncPlacementTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="placement-test")
        self.profile, _ = UserProfile.objects.get_or_create(user=user)
        self.campus = Campus.objects.create(name="Test Campus")
        self.department = Department.objects.create(name="Test Department")

    def test_single_placement_is_saved(self):
        claims = {"campuses": ["test campus"], "departments": ["Test Department"]}

        self.assertTrue(sync_placement(self.profile, claims))

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.campus, self.campus)
        self.assertEqual(self.profile.department, self.department)

    def test_unclear_placement_leaves_profile_alone(self):
        self.profile.department = self.department
        self.profile.save(update_fields=["department"])

        for claims in (
            {},
            {"departments": []},
            {"departments": ["Unknown"]},
            {"departments": ["Test Department", "Another"]},
        ):
            self.assertFalse(sync_placement(self.profile, claims))

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.department, self.department)
