import hmac
import re
from datetime import timedelta

from django.utils import timezone

MAX_TRACK_ATTEMPTS = 5
TRACK_LOCK_MINUTES = 15
TRACK_FAILED = {
    "error": "We could not verify those details. "
    "Check your ticket number and try again."
}
TRACK_LOCKED = {
    "error": "Too many failed attempts. Please try again in 15 minutes."
}


def _digits(value):
    return re.sub(r"[^0-9]", "", value)


def _same(a, b):
    # compare_digest takes the same time however many characters match,
    # so response timing gives nothing away.
    return hmac.compare_digest(a.encode(), b.encode())


def proof_matches(incident, proof):
    """True if `proof` shows the caller is the person who made this report.

    The reporter's email or phone number each work on their own. Anonymous
    reports have neither stored, so nobody can prove they made one.
    """
    if incident.reporter_email and _same(
        proof.strip().lower(), incident.reporter_email.strip().lower()
    ):
        return True

    if incident.reporter_phone:
        given = _digits(proof)
        stored = _digits(incident.reporter_phone)
        # 0700123456 and +256700123456 are the same number: compare the last
        # nine digits so either way of writing it works.
        if len(given) >= 9 and len(stored) >= 9:
            return _same(given[-9:], stored[-9:])

    return False


def verify_incident_proof(incident, proof, now=None):
    """Verify proof on a row-locked Incident and update its shared lockout.

    The caller must hold a transaction and a ``select_for_update`` lock on
    ``incident`` so verification attempts cannot race each other.
    """
    now = now or timezone.now()
    if incident.track_locked_until and incident.track_locked_until > now:
        return 429, TRACK_LOCKED

    if proof_matches(incident, proof):
        if incident.track_failed_attempts or incident.track_locked_until:
            incident.track_failed_attempts = 0
            incident.track_locked_until = None
            incident.save(
                update_fields=["track_failed_attempts", "track_locked_until"]
            )
        return None, None

    incident.track_failed_attempts += 1
    locked = incident.track_failed_attempts >= MAX_TRACK_ATTEMPTS
    if locked:
        incident.track_locked_until = now + timedelta(
            minutes=TRACK_LOCK_MINUTES
        )
        incident.track_failed_attempts = 0
    incident.save(
        update_fields=["track_failed_attempts", "track_locked_until"]
    )
    if locked:
        return 429, TRACK_LOCKED
    return 403, TRACK_FAILED