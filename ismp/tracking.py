import hmac
import re
import secrets

from ismp.models import Incident

# No 0/O or 1/I/L, so codes are easy to read out loud or copy by hand.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def generate_tracking_code():
    """A random code such as K7M2-9QXA, unique across incidents."""
    while True:
        raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
        code = f"{raw[:4]}-{raw[4:]}"
        if not Incident.objects.filter(tracking_code=code).exists():
            return code

def _compact(value):
    """Letters and digits only, upper case: 'k7m2 9qxa' -> 'K7M29QXA'."""
    return re.sub(r"[^A-Za-z0-9]", "", value).upper()


def _digits(value):
    return re.sub(r"[^0-9]", "", value)


def _same(a, b):
    # compare_digest takes the same time however many characters match,
    # so response timing gives nothing away.
    return hmac.compare_digest(a.encode(), b.encode())


def proof_matches(incident, proof):
    """True if `proof` shows the caller is the person who made this report.

    The tracking code, the reporter's email, or the reporter's phone each
    work on their own. Anonymous reports have no email or phone stored, so
    for them only the code can match.
    """
    if incident.tracking_code and _same(
        _compact(proof), _compact(incident.tracking_code)
    ):
        return True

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