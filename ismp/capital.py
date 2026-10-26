"""Capital procurement rule (DH-04).

A purchase requisition whose estimated cost reaches the configured threshold
is capital spend and needs Level 4 (Administrator) sign-off. The threshold is
``settings.CAPITAL_PROCUREMENT_THRESHOLD``; while it is unset, empty, not a
number, or not above zero, nothing counts as capital.
"""

from decimal import Decimal, InvalidOperation

from django.conf import settings


def capital_threshold():
    """Return the threshold as a Decimal, or None when none is set."""
    raw = getattr(settings, "CAPITAL_PROCUREMENT_THRESHOLD", None)
    if raw is None:
        return None
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value


def is_capital(estimated_cost):
    """Return True when this cost is at or above the capital threshold."""
    threshold = capital_threshold()
    if threshold is None:
        return False
    return Decimal(str(estimated_cost)) >= threshold
