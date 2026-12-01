import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError

from ismp.campus_queue import role_for
from ismp.models import Campus, Department, UserProfile

pytestmark = pytest.mark.django_db
User = get_user_model()
DOMAIN = "demo.greenhill.invalid"


@pytest.fixture
def placement():
    return (
        Campus.objects.create(name="Demo Campus"),
        Department.objects.create(name="Demo ICT"),
    )


def test_it_creates_one_account_per_role_with_that_role(placement):
    call_command("seed_demo_users", password="demo-password-1")

    roles = {
        u.username: u.profile.role for u in User.objects.filter(username__endswith=DOMAIN)
    }
    assert roles == {
        f"demo.admin@{DOMAIN}": "Administrator",
        f"demo.head@{DOMAIN}": "Department Head",
        f"demo.supervisor@{DOMAIN}": "Department Supervisor",
        f"demo.officer@{DOMAIN}": "Campus Action Officer",
        f"demo.staff@{DOMAIN}": "Staff",
    }
    admin = User.objects.get(username=f"demo.admin@{DOMAIN}")
    assert admin.check_password("demo-password-1")
    assert role_for(admin) == "Administrator"


def test_scoped_roles_get_a_campus_and_department_and_the_admin_does_not(placement):
    campus, department = placement
    call_command("seed_demo_users", password="demo-password-1")

    officer = UserProfile.objects.get(user__username=f"demo.officer@{DOMAIN}")
    admin = UserProfile.objects.get(user__username=f"demo.admin@{DOMAIN}")
    assert (officer.campus, officer.department) == (campus, department)
    assert (admin.campus, admin.department) == (None, None)


def test_a_named_campus_and_department_are_used(placement):
    other_campus = Campus.objects.create(name="Other Campus")
    other_department = Department.objects.create(name="Other Dept")
    call_command(
        "seed_demo_users",
        password="demo-password-1",
        campus="other campus",
        department="Other Dept",
    )

    head = UserProfile.objects.get(user__username=f"demo.head@{DOMAIN}")
    assert (head.campus, head.department) == (other_campus, other_department)


def test_an_unknown_campus_is_an_error(placement):
    with pytest.raises(CommandError, match="No campus called 'Nowhere'"):
        call_command("seed_demo_users", password="demo-password-1", campus="Nowhere")


def test_running_it_twice_resets_the_password_without_duplicates(placement):
    call_command("seed_demo_users", password="first-password")
    call_command("seed_demo_users", password="second-password")

    assert User.objects.filter(username__endswith=DOMAIN).count() == 5
    admin = User.objects.get(username=f"demo.admin@{DOMAIN}")
    assert admin.check_password("second-password")
    assert not admin.check_password("first-password")


@pytest.mark.parametrize("password", [None, "", "short"])
def test_it_refuses_to_run_without_a_proper_password(placement, password, monkeypatch):
    monkeypatch.delenv("ISMP_DEMO_PASSWORD", raising=False)
    with pytest.raises(CommandError, match="password"):
        call_command("seed_demo_users", password=password)
    assert not User.objects.filter(username__endswith=DOMAIN).exists()


def test_the_password_can_come_from_the_environment(placement, monkeypatch):
    monkeypatch.setenv("ISMP_DEMO_PASSWORD", "from-the-environment")
    call_command("seed_demo_users")
    admin = User.objects.get(username=f"demo.admin@{DOMAIN}")
    assert admin.check_password("from-the-environment")


def test_remove_deletes_only_the_demo_accounts(placement):
    real = User.objects.create_user("real.person@greenhillacademy.ac.ug", password="x")
    call_command("seed_demo_users", password="demo-password-1")

    call_command("seed_demo_users", remove=True)

    assert not User.objects.filter(username__endswith=DOMAIN).exists()
    assert User.objects.filter(pk=real.pk).exists()


def test_it_works_before_any_campus_or_department_exists():
    call_command("seed_demo_users", password="demo-password-1")
    assert User.objects.filter(username__endswith=DOMAIN).count() == 5


# ---- a roster of real people ----------------------------------------------

import json  # noqa: E402

from django.contrib.auth.models import Group  # noqa: E402

from ismp.demo_accounts import DEMO_GROUP  # noqa: E402

ROSTER = [
    {"email": "Admin.Person@example.com", "name": "Ada Min", "role": "Administrator",
     "password": "Strong-pass-77"},
    {"email": "head.person@example.com", "name": "Hed Person", "role": "Department Head",
     "password": "Strong-pass-88"},
]


def write_roster(tmp_path, entries=ROSTER):
    path = tmp_path / "roster.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return str(path)


def test_a_roster_creates_real_accounts_in_the_demo_group(tmp_path, placement):
    call_command("seed_demo_users", roster=write_roster(tmp_path))

    admin = User.objects.get(username="admin.person@example.com")
    head = User.objects.get(username="head.person@example.com")
    assert admin.check_password("Strong-pass-77")
    assert (admin.profile.role, admin.email) == ("Administrator", "admin.person@example.com")
    assert (head.profile.role, head.profile.campus.name) == ("Department Head", "Demo Campus")
    assert set(Group.objects.get(name=DEMO_GROUP).user_set.all()) == {admin, head}
    # The throwaway accounts are not made when a roster is given.
    assert not User.objects.filter(username__endswith=DOMAIN).exists()


def test_a_missing_password_is_generated_and_printed_once(tmp_path, placement, capsys):
    entries = [{"email": "gen@example.com", "name": "Gen Erated", "role": "Staff"}]
    call_command("seed_demo_users", roster=write_roster(tmp_path, entries))

    out = capsys.readouterr().out
    generated = out.split("password:")[1].strip().split()[0]
    assert len(generated) >= 12
    assert User.objects.get(username="gen@example.com").check_password(generated)


def test_the_roster_can_come_from_the_environment(placement, monkeypatch):
    monkeypatch.setenv("ISMP_DEMO_ROSTER", json.dumps(ROSTER))
    call_command("seed_demo_users")
    assert User.objects.filter(username="admin.person@example.com").exists()


def test_rerunning_a_roster_updates_the_role_and_password(tmp_path, placement):
    call_command("seed_demo_users", roster=write_roster(tmp_path))
    changed = [dict(ROSTER[0], role="Staff", password="Another-pass-99"), ROSTER[1]]
    call_command("seed_demo_users", roster=write_roster(tmp_path, changed))

    admin = User.objects.get(username="admin.person@example.com")
    assert admin.profile.role == "Staff"
    assert admin.check_password("Another-pass-99")
    assert User.objects.filter(username__contains="person@example.com").count() == 2


def test_an_email_cannot_be_listed_twice(tmp_path, placement):
    entries = [
        {"email": "same@example.com", "name": "A", "role": "Administrator", "password": "Strong-pass-77"},
        {"email": "SAME@example.com", "name": "B", "role": "Staff", "password": "Strong-pass-77"},
    ]
    with pytest.raises(CommandError, match="listed twice"):
        call_command("seed_demo_users", roster=write_roster(tmp_path, entries))
    assert not User.objects.filter(username="same@example.com").exists()


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"email": "not-an-email", "name": "A", "role": "Staff"}, "not a valid email"),
        ({"email": "a@example.com", "name": "A", "role": "Superhero"}, "role must be one of"),
        ({"email": "a@example.com", "name": "A", "role": "Staff", "password": "short"}, "at least 8"),
    ],
)
def test_a_bad_roster_entry_is_refused_before_anything_is_saved(tmp_path, placement, entry, message):
    good = {"email": "ok@example.com", "name": "Ok", "role": "Staff", "password": "Strong-pass-77"}
    with pytest.raises(CommandError, match=message):
        call_command("seed_demo_users", roster=write_roster(tmp_path, [good, entry]))
    assert not User.objects.filter(username="ok@example.com").exists()


def test_removing_a_roster_turns_the_demo_login_off_but_keeps_the_people(tmp_path, placement):
    path = write_roster(tmp_path)
    call_command("seed_demo_users", roster=path)

    call_command("seed_demo_users", roster=path, remove=True)

    admin = User.objects.get(username="admin.person@example.com")
    assert not admin.groups.filter(name=DEMO_GROUP).exists()
    assert admin.profile.role == "Administrator"


# ---- a roster pasted imperfectly into a host's settings page ---------------


def roster_json(entries=ROSTER):
    return json.dumps(entries, separators=(",", ":"))


@pytest.mark.parametrize(
    "mangle",
    [
        lambda text: text[1:-1],  # outer brackets lost, as pasted on Render once
        lambda text: text + ",",  # a stray trailing comma
        lambda text: f"'{text}'",  # wrapped in single quotes
        lambda text: f'"{text}"'.replace('"[', "[").replace(']"', "]") if False else f"  {text}\n",
    ],
)
def test_an_imperfectly_pasted_roster_still_loads(placement, monkeypatch, mangle):
    monkeypatch.setenv("ISMP_DEMO_ROSTER", mangle(roster_json()))
    call_command("seed_demo_users")
    assert User.objects.filter(username__endswith="@example.com").count() == 2


def test_a_roster_that_is_really_broken_says_how_to_fix_it(placement, monkeypatch):
    monkeypatch.setenv("ISMP_DEMO_ROSTER", '[{"email": "a@example.com"')
    with pytest.raises(CommandError, match="start with \[ and end with \]"):
        call_command("seed_demo_users")


def test_the_error_never_prints_the_passwords(placement, monkeypatch):
    monkeypatch.setenv("ISMP_DEMO_ROSTER", roster_json()[:-1] + ",oops")
    with pytest.raises(CommandError) as raised:
        call_command("seed_demo_users")
    assert "Strong-pass" not in str(raised.value)
