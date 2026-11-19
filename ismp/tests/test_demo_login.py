import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import UserProfile

pytestmark = pytest.mark.django_db
User = get_user_model()
DOMAIN = "demo.greenhill.invalid"
PASSWORD = "demo-password-1"


@pytest.fixture(autouse=True)
def demo_on(settings):
    settings.ISMP_DEMO_LOGIN = True


@pytest.fixture
def demo_users():
    call_command("seed_demo_users", password=PASSWORD)


def login(client, name="demo.admin", password=PASSWORD):
    return client.post(
        reverse("demo-login"),
        {"username": f"{name}@{DOMAIN}", "password": password},
        format="json",
    )


def test_a_demo_account_can_sign_in_and_gets_its_role(demo_users):
    client = APIClient()
    response = login(client, "demo.head")

    assert response.status_code == 200
    assert response.data["signed_in"] is True
    assert response.data["user"]["role"] == "Department Head"


def test_the_session_endpoint_then_knows_who_is_signed_in(demo_users):
    client = APIClient()
    login(client, "demo.officer")

    session = client.get(reverse("sso-session")).data

    assert session["signed_in"] is True
    assert session["user"]["role"] == "Campus Action Officer"


def test_a_wrong_password_is_refused(demo_users):
    client = APIClient()
    response = login(client, password="not-the-password")
    assert response.status_code == 400
    assert client.get(reverse("sso-session")).data["signed_in"] is False


def test_a_real_account_cannot_use_the_demo_login(demo_users):
    real = User.objects.create_user("real@greenhillacademy.ac.ug", password="real-password-1")
    UserProfile.objects.update_or_create(user=real, defaults={"role": "Administrator"})
    response = APIClient().post(
        reverse("demo-login"),
        {"username": "real@greenhillacademy.ac.ug", "password": "real-password-1"},
        format="json",
    )
    assert response.status_code == 400


def test_an_inactive_demo_account_cannot_sign_in(demo_users):
    User.objects.filter(username=f"demo.admin@{DOMAIN}").update(is_active=False)
    assert login(APIClient()).status_code == 400


def test_there_is_no_public_list_of_accounts(demo_users):
    client = APIClient()
    assert client.get("/api/v1/auth/demo-users/").status_code == 404


def test_a_login_without_the_csrf_token_is_refused(demo_users):
    client = APIClient(enforce_csrf_checks=True)
    assert login(client).status_code == 403

    client.get(reverse("sso-session"))  # plants the cookie
    token = client.cookies["csrftoken"].value
    response = client.post(
        reverse("demo-login"),
        {"username": f"demo.admin@{DOMAIN}", "password": PASSWORD},
        format="json",
        HTTP_X_CSRFTOKEN=token,
    )
    assert response.status_code == 200


# ---- off means off --------------------------------------------------------


def test_with_the_flag_off_the_endpoints_do_not_exist(demo_users, settings):
    settings.ISMP_DEMO_LOGIN = False
    client = APIClient()
    assert login(client).status_code == 404


def test_turning_the_flag_off_ends_existing_demo_sessions(demo_users, settings):
    client = APIClient()
    login(client)
    settings.ISMP_DEMO_LOGIN = False
    assert client.get(reverse("sso-session")).data["signed_in"] is False


# ---- the roles really apply ----------------------------------------------


@override_settings(ISMP_AUTH_ENFORCED=True)
def test_a_demo_session_passes_the_signed_in_check_while_sign_in_is_enforced(demo_users):
    client = APIClient()
    login(client, "demo.staff")
    assert client.get(reverse("profile-detail")).status_code == 200
    assert APIClient().get(reverse("profile-detail")).status_code in (401, 403)


@override_settings(ISMP_AUTH_ENFORCED=True)
def test_the_demo_role_decides_what_an_account_may_open(demo_users):
    staff, admin = APIClient(), APIClient()
    login(staff, "demo.staff")
    login(admin, "demo.admin")

    assert staff.get(reverse("executive-report")).status_code == 403
    assert admin.get(reverse("executive-report")).status_code == 200


def test_signing_out_ends_the_demo_session(demo_users):
    client = APIClient()
    login(client)
    client.post(reverse("sso-logout"), format="json")
    assert client.get(reverse("sso-session")).data["signed_in"] is False


# ---- real people on a roster ----------------------------------------------


@pytest.fixture
def roster(tmp_path):
    import json

    path = tmp_path / "roster.json"
    path.write_text(
        json.dumps(
            [
                {"email": "jane.doe@gmail.com", "name": "Jane Doe", "role": "Administrator",
                 "password": "Strong-pass-77"},
            ]
        ),
        encoding="utf-8",
    )
    call_command("seed_demo_users", roster=str(path))
    return str(path)


def sign_in_as(email, password):
    return APIClient().post(
        reverse("demo-login"), {"username": email, "password": password}, format="json"
    )


def test_a_person_on_the_roster_signs_in_with_their_own_email(roster):
    response = sign_in_as("Jane.Doe@gmail.com", "Strong-pass-77")
    assert response.status_code == 200
    assert response.data["user"]["role"] == "Administrator"


def test_someone_with_a_real_account_who_is_not_on_the_roster_is_refused(roster):
    other = User.objects.create_user("other@gmail.com", password="Strong-pass-55")
    UserProfile.objects.update_or_create(user=other, defaults={"role": "Administrator"})
    assert sign_in_as("other@gmail.com", "Strong-pass-55").status_code == 400


def test_the_same_answer_is_given_for_a_wrong_password_and_an_unknown_email(roster):
    wrong = sign_in_as("jane.doe@gmail.com", "nope-nope-1")
    unknown = sign_in_as("nobody@gmail.com", "nope-nope-1")
    assert wrong.status_code == unknown.status_code == 400
    assert wrong.data == unknown.data


def test_taking_someone_off_the_roster_ends_their_demo_login(roster):
    client = APIClient()
    client.post(reverse("demo-login"), {"username": "jane.doe@gmail.com", "password": "Strong-pass-77"}, format="json")
    assert client.get(reverse("sso-session")).data["signed_in"] is True

    call_command("seed_demo_users", roster=roster, remove=True)

    assert client.get(reverse("sso-session")).data["signed_in"] is False
    assert sign_in_as("jane.doe@gmail.com", "Strong-pass-77").status_code == 400
