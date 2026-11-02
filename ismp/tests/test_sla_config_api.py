from datetime import date, time

from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from ismp.models import SlaBreak, SlaConfiguration, SlaDefaultTarget, SlaHoliday
from ismp.sla_config import load_calendar

BREAKS = [
    {"label": "Snack break", "start": "10:00", "end": "10:30"},
    {"label": "Lunch break", "start": "13:00", "end": "14:00"},
]


def make_user(name, is_staff):
    User = get_user_model()
    user = User(**{User.USERNAME_FIELD: name})
    user.is_staff = is_staff
    user.set_password("test-pass-123")
    user.save()
    return user


def week(edits=None):
    """A valid seven-day payload, with optional per-weekday changes."""
    days = [
        {
            "weekday": weekday,
            "is_working_day": weekday < 5,
            "start": "08:00" if weekday < 5 else None,
            "end": "17:00" if weekday < 5 else None,
            "breaks": [dict(b) for b in BREAKS] if weekday < 5 else [],
        }
        for weekday in range(7)
    ]
    for weekday, changes in (edits or {}).items():
        days[weekday].update(changes)
    return days


class AdminApiTestCase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("sla-admin", True)
        cls.regular = make_user("sla-regular", False)

    def setUp(self):
        self.client.force_authenticate(self.admin)


class AccessTests(AdminApiTestCase):
    URL_NAMES = [
        "sla-config",
        "sla-config-default-targets",
        "sla-config-working-hours",
        "sla-config-holidays",
    ]

    def test_anonymous_users_are_refused(self):
        self.client.force_authenticate(None)
        for name in self.URL_NAMES:
            response = self.client.get(reverse(name))
            self.assertIn(response.status_code, (401, 403), name)

    def test_non_admin_users_are_refused(self):
        self.client.force_authenticate(self.regular)
        for name in self.URL_NAMES:
            self.assertEqual(
                self.client.get(reverse(name)).status_code, 403, name
            )
        self.assertEqual(
            self.client.put(
                reverse("sla-config-working-hours"), week(), format="json"
            ).status_code,
            403,
        )


class ConfigReadTests(AdminApiTestCase):
    def test_everything_comes_back_in_one_call(self):
        data = self.client.get(reverse("sla-config")).json()

        self.assertEqual(data["time_zone"], "Africa/Kampala")
        self.assertEqual(
            data["default_targets"],
            [
                {"priority": "P1", "label": "Critical", "target_minutes": 240},
                {"priority": "P2", "label": "High", "target_minutes": 480},
                {"priority": "P3", "label": "Medium", "target_minutes": 1440},
                {"priority": "P4", "label": "Low", "target_minutes": 4320},
            ],
        )
        self.assertEqual(len(data["working_hours"]), 7)
        self.assertEqual(
            data["working_hours"][0],
            {
                "weekday": 0,
                "label": "Monday",
                "is_working_day": True,
                "start": "08:00",
                "end": "17:00",
                "breaks": BREAKS,
            },
        )
        self.assertEqual(
            data["working_hours"][5],
            {
                "weekday": 5,
                "label": "Saturday",
                "is_working_day": False,
                "start": None,
                "end": None,
                "breaks": [],
            },
        )
        self.assertEqual(data["holidays"], [])

    def test_the_parts_can_be_read_on_their_own(self):
        targets = self.client.get(reverse("sla-config-default-targets"))
        hours = self.client.get(reverse("sla-config-working-hours"))

        self.assertEqual(len(targets.json()), 4)
        self.assertEqual(len(hours.json()), 7)


class TimeZoneTests(AdminApiTestCase):
    def test_the_time_zone_can_be_changed(self):
        response = self.client.patch(
            reverse("sla-config"), {"time_zone": "UTC"}, format="json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["time_zone"], "UTC")
        self.assertEqual(SlaConfiguration.load().time_zone, "UTC")

    def test_an_unknown_time_zone_is_refused(self):
        response = self.client.patch(
            reverse("sla-config"), {"time_zone": "Mars/Olympus"}, format="json"
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("time_zone", response.json())
        self.assertEqual(SlaConfiguration.load().time_zone, "Africa/Kampala")


class DefaultTargetTests(AdminApiTestCase):
    url = "sla-config-default-targets"

    def payload(self, **minutes):
        values = {"P1": 240, "P2": 480, "P3": 1440, "P4": 4320}
        values.update(minutes)
        return [
            {"priority": p, "target_minutes": m} for p, m in values.items()
        ]

    def test_targets_are_updated(self):
        response = self.client.put(
            reverse(self.url), self.payload(P1=120, P4=2880), format="json"
        )

        self.assertEqual(response.status_code, 200)
        targets = dict(
            SlaDefaultTarget.objects.values_list("priority", "target_minutes")
        )
        self.assertEqual(targets["P1"], 120)
        self.assertEqual(targets["P4"], 2880)
        self.assertEqual(response.json()[0]["label"], "Critical")
        self.assertEqual(response.json()[0]["target_minutes"], 120)

    def test_the_get_payload_can_be_sent_back(self):
        current = self.client.get(reverse(self.url)).json()
        response = self.client.put(reverse(self.url), current, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), current)

    def test_bad_payloads_are_refused(self):
        bad = {
            "a priority is missing": self.payload()[:3],
            "a priority is repeated": self.payload() + self.payload()[:1],
            "an unknown priority": self.payload()[:3]
            + [{"priority": "P9", "target_minutes": 60}],
            "zero minutes": self.payload(P1=0),
            "negative minutes": self.payload(P1=-5),
            "not a list": {"P1": 240},
        }
        for name, payload in bad.items():
            with self.subTest(name):
                response = self.client.put(
                    reverse(self.url), payload, format="json"
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(
            SlaDefaultTarget.objects.get(priority="P1").target_minutes, 240
        )


class WorkingHoursTests(AdminApiTestCase):
    url = "sla-config-working-hours"

    def test_the_get_payload_can_be_sent_back_unchanged(self):
        current = self.client.get(reverse(self.url)).json()
        response = self.client.put(reverse(self.url), current, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), current)
        self.assertEqual(SlaBreak.objects.count(), 10)

    def test_a_day_can_be_shortened_and_its_breaks_replaced(self):
        response = self.client.put(
            reverse(self.url),
            week({4: {"end": "13:00", "breaks": [BREAKS[0]]}}),
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        friday = response.json()[4]
        self.assertEqual(friday["end"], "13:00")
        self.assertEqual(friday["breaks"], [BREAKS[0]])
        self.assertEqual(response.json()[0]["breaks"], BREAKS)
        self.assertEqual(SlaBreak.objects.count(), 9)

    def test_a_day_can_be_switched_off_and_a_weekend_day_on(self):
        response = self.client.put(
            reverse(self.url),
            week(
                {
                    2: {
                        "is_working_day": False,
                        "start": None,
                        "end": None,
                        "breaks": [],
                    },
                    5: {
                        "is_working_day": True,
                        "start": "09:00",
                        "end": "12:00",
                    },
                }
            ),
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        calendar = load_calendar()
        self.assertEqual(calendar.week[2], ())
        self.assertEqual(calendar.week[5], ((time(9), time(12)),))

    def test_a_day_off_ignores_stray_times(self):
        response = self.client.put(
            reverse(self.url),
            week({6: {"start": "08:00", "end": "17:00"}}),
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()[6]["start"])

    def test_bad_payloads_are_refused_and_nothing_changes(self):
        everything_off = [
            {
                "weekday": d,
                "is_working_day": False,
                "start": None,
                "end": None,
                "breaks": [],
            }
            for d in range(7)
        ]
        duplicated = week()
        duplicated[6]["weekday"] = 5
        bad = {
            "a weekday is missing": week()[:6],
            "a weekday is repeated": duplicated,
            "every day is off": everything_off,
            "start after end": week({0: {"start": "17:00", "end": "08:00"}}),
            "working day without times": week(
                {0: {"start": None, "end": None}}
            ),
            "break outside the hours": week(
                {0: {"breaks": [
                    {"label": "Early", "start": "07:00", "end": "07:30"}
                ]}}
            ),
            "overlapping breaks": week(
                {0: {"breaks": [
                    {"label": "A", "start": "10:00", "end": "11:00"},
                    {"label": "B", "start": "10:30", "end": "11:30"},
                ]}}
            ),
            "break ends before it starts": week(
                {0: {"breaks": [
                    {"label": "Odd", "start": "11:00", "end": "10:00"}
                ]}}
            ),
            "breaks cover the whole day": week(
                {0: {"breaks": [
                    {"label": "All", "start": "08:00", "end": "17:00"}
                ]}}
            ),
            "time in the wrong format": week({0: {"start": "8am"}}),
            "a day off with breaks": week({5: {"breaks": [BREAKS[0]]}}),
            "not a list": {"working_hours": []},
        }
        for name, payload in bad.items():
            with self.subTest(name):
                response = self.client.put(
                    reverse(self.url), payload, format="json"
                )
                self.assertEqual(response.status_code, 400)

        after = self.client.get(reverse(self.url)).json()
        self.assertEqual(after, week_with_labels())
        self.assertEqual(SlaBreak.objects.count(), 10)


def week_with_labels():
    labels = [
        "Monday", "Tuesday", "Wednesday", "Thursday",
        "Friday", "Saturday", "Sunday",
    ]
    days = week()
    for day in days:
        day["label"] = labels[day["weekday"]]
    return days


class HolidayTests(AdminApiTestCase):
    def test_a_holiday_is_added_and_used_by_the_calendar(self):
        response = self.client.post(
            reverse("sla-config-holidays"),
            {"date": "2026-12-25", "name": "Christmas Day"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["date"], "2026-12-25")
        self.assertIn(date(2026, 12, 25), load_calendar().holidays)

    def test_holidays_are_listed_by_date(self):
        SlaHoliday.objects.create(date=date(2026, 12, 25), name="Christmas")
        SlaHoliday.objects.create(date=date(2026, 10, 9), name="Independence")

        response = self.client.get(reverse("sla-config-holidays"))

        self.assertEqual(
            [h["date"] for h in response.json()],
            ["2026-10-09", "2026-12-25"],
        )

    def test_a_date_cannot_be_added_twice(self):
        SlaHoliday.objects.create(date=date(2026, 12, 25), name="Christmas")

        response = self.client.post(
            reverse("sla-config-holidays"),
            {"date": "2026-12-25", "name": "Again"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("date", response.json())

    def test_bad_holidays_are_refused(self):
        for payload in (
            {"date": "not-a-date", "name": "X"},
            {"date": "2026-12-25"},
            {"date": "2026-12-25", "name": ""},
        ):
            with self.subTest(payload):
                response = self.client.post(
                    reverse("sla-config-holidays"), payload, format="json"
                )
                self.assertEqual(response.status_code, 400)

    def test_one_holiday_can_be_read_changed_and_deleted(self):
        holiday = SlaHoliday.objects.create(
            date=date(2026, 12, 25), name="Christmas"
        )
        url = reverse("sla-config-holiday-detail", args=[holiday.pk])

        self.assertEqual(self.client.get(url).json()["name"], "Christmas")

        put = self.client.put(
            url, {"date": "2026-12-26", "name": "Boxing Day"}, format="json"
        )
        self.assertEqual(put.status_code, 200)
        self.assertEqual(put.json()["date"], "2026-12-26")

        patch = self.client.patch(url, {"name": "Holiday"}, format="json")
        self.assertEqual(patch.status_code, 200)
        self.assertEqual(patch.json()["name"], "Holiday")

        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_a_missing_holiday_is_404(self):
        url = reverse("sla-config-holiday-detail", args=[99999])
        self.assertEqual(self.client.get(url).status_code, 404)