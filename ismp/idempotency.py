"""Replay protection for service-request submissions.

A client that retries a submission (double click, flaky network, proxy
timeout) must not create a second request. Two mechanisms cover that:

* an ``Idempotency-Key`` request header, when the client sends one. The key
  is stored on the ticket and is globally unique, so a retry finds the
  original request instead of creating a new one.
* a fingerprint of the payload, for retries that arrive without a key. Only
  fingerprints recorded inside ``SERVICE_REQUEST_IDEMPOTENCY_WINDOW`` seconds
  are treated as the same submission, so a user can legitimately resubmit
  the same details later.

The fingerprint covers the uploaded file names, sizes and declared content
types but not their bytes. Two uploads with identical metadata and different
content would therefore be treated as one retry.
"""

import hashlib
import json

from django.conf import settings

IDEMPOTENCY_HEADER = "Idempotency-Key"
REPLAY_HEADER = "Idempotent-Replay"

MAX_KEY_LENGTH = 64
DEFAULT_WINDOW_SECONDS = 600


def replay_window_seconds():
    """How long an identical payload counts as a retry, in seconds."""
    return getattr(
        settings,
        "SERVICE_REQUEST_IDEMPOTENCY_WINDOW",
        DEFAULT_WINDOW_SECONDS,
    )


def clean_key(raw_key):
    """Return a storable idempotency key, or ``None`` when absent.

    Keys longer than the column are hashed rather than truncated, so two
    different long keys can never collapse into the same stored value.
    """
    if not isinstance(raw_key, str):
        return None

    key = raw_key.strip()

    if not key:
        return None

    if len(key) <= MAX_KEY_LENGTH:
        return key

    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def request_fingerprint(request, user):
    """Return a stable hash of the caller, the endpoint and the payload."""
    material = {
        "path": request.path,
        "user": getattr(user, "pk", None),
        "payload": _normalise(request.data),
    }

    encoded = json.dumps(
        material,
        sort_keys=True,
        default=str,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def _normalise(value):
    """Reduce request data to something JSON-serialisable and stable."""
    if hasattr(value, "read"):
        return {
            "filename": _basename(value.name),
            "size": getattr(value, "size", None),
            "content_type": getattr(value, "content_type", None),
        }

    # Multipart submissions arrive as a QueryDict, where plain `.items()`
    # would collapse repeated keys and lose all but one attachment.
    if hasattr(value, "lists"):
        return {
            key: [_normalise(item) for item in value.getlist(key)]
            for key in value
        }

    if isinstance(value, dict):
        return {key: _normalise(item) for key, item in value.items()}

    if isinstance(value, (list, tuple)):
        return [_normalise(item) for item in value]

    return value


def _basename(filename):
    if not isinstance(filename, str):
        return filename

    return filename.replace("\\", "/").rsplit("/", 1)[-1]
