"""A test client that is signed in as a real account.

The backend never makes up a user, so any request that needs to know who is
acting has to come from someone signed in.
"""

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient


def signed_in_client(username="test.requester"):
    user, _created = get_user_model().objects.get_or_create(
        username=username,
        defaults={
            "email": f"{username}@greenhill.edu",
            "first_name": "Test",
            "last_name": "Requester",
        },
    )
    client = APIClient()
    client.force_authenticate(user)
    return client
