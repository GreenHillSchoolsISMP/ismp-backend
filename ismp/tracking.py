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