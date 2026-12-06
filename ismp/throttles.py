from rest_framework.throttling import AnonRateThrottle


class PublicIncidentThrottle(AnonRateThrottle):
    """Limit how many incident reports one IP address can send per hour.

    AnonRateThrottle only counts callers who are not logged in, so staff and
    signed-in reporters are never limited.
    """

    scope = "public_incident"

class TrackVerifyThrottle(AnonRateThrottle):
    """Slow down anyone scanning ticket numbers from one address."""

    scope = "track_verify"


class GeocodeThrottle(AnonRateThrottle):
    """Limit place-name lookups per address, since each one costs a Maps call."""

    scope = "geocode"


class PublicCertificateThrottle(AnonRateThrottle):
    """Slow down anyone trying certificate links from one address.

    The token is long and random, so guessing it is hopeless anyway; this
    stops a link being shared so widely that it costs us the bandwidth.
    """

    scope = "public_certificate"
