"""Keep GreenHill Auth tokens on the server (backend-for-frontend).

With ISMP_BFF_SESSIONS on, ISMP never hands a token to the browser. The
code-for-token swap stores the access, refresh and ID tokens encrypted in an
``SsoSession`` row and returns one opaque session cookie instead. Every later
request is authenticated with that cookie, and the access token is renewed
quietly before it expires, so nobody is asked for a password while the Auth
session is still valid.

Losing the ability to renew ends the session: the next request is anonymous
again and the frontend sends the user to Auth (``prompt=none`` first).
"""

import hashlib
import hmac
import logging
import os
import secrets
from datetime import timedelta
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from ismp import auth_identity
from ismp.auth_roles import sync_grants
from ismp.auth_roles import sync_placement
from ismp.auth_roles import sync_role
from ismp.auth_systems import authorized_systems_from_claims, clean_system_names
from ismp.models import SsoSession, UserProfile

logger = logging.getLogger(__name__)

AUTH_ISSUER = os.environ.get(
    "AUTH_ISSUER",
    "https://greenhill-auth-backend2.onrender.com/o",
).rstrip("/")

# How long Auth is given to answer a token, userinfo or revoke call.
AUTH_TIMEOUT_SECONDS = 10

# Used when Auth does not say how long the access token lasts.
DEFAULT_ACCESS_TOKEN_SECONDS = 2 * 60 * 60

# Settings are read at call time so tests and management commands can
# override them; the module-level constants only cover addresses and limits.


class TokenStoreUnavailable(RuntimeError):
    """TOKEN_ENCRYPTION_KEY is missing, or cannot open a stored token."""


def sessions_active():
    """True only when the master switch and the session switch are both on.

    ``ISMP_AUTH_ENFORCED`` is the master switch that turns sign-in enforcement
    on at all; ``ISMP_BFF_SESSIONS`` chooses *where* the tokens are kept once
    it is on. Requiring both means a single forgotten flag cannot silently
    change how ISMP behaves.
    """

    return bool(settings.ISMP_AUTH_ENFORCED and settings.ISMP_BFF_SESSIONS)


def allowed_redirect_uris():
    raw = os.environ.get("SSO_REDIRECT_URIS", "http://localhost:5173/callback")
    return {item for item in raw.replace(",", " ").split() if item}


def client_credentials():
    return (
        os.environ.get("INCIDENT_CLIENT_ID", ""),
        os.environ.get("INCIDENT_CLIENT_SECRET", ""),
    )


def _fernet():
    key = settings.TOKEN_ENCRYPTION_KEY
    if not key:
        raise TokenStoreUnavailable(
            "Set TOKEN_ENCRYPTION_KEY to keep Auth tokens on the server."
        )
    try:
        return Fernet(key.encode())
    except (TypeError, ValueError) as error:
        raise TokenStoreUnavailable(
            "TOKEN_ENCRYPTION_KEY is not a valid Fernet key."
        ) from error


def encrypt_token(value):
    if not value:
        return ""
    return _fernet().encrypt(value.encode()).decode()


def decrypt_token(value):
    if not value:
        return ""
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, TypeError) as error:
        raise TokenStoreUnavailable(
            "A stored Auth token cannot be opened with TOKEN_ENCRYPTION_KEY."
        ) from error


def hash_session_id(raw_id):
    """Only the hash of the cookie value is stored, never the value itself."""

    key = settings.TOKEN_ENCRYPTION_KEY.encode()
    return hmac.new(key, raw_id.encode(), hashlib.sha256).hexdigest()


def _userinfo_claims(session):
    """Ask Auth who a session's access token belongs to, or ``None`` if it will
    not say.

    The stored access token is the only credential used, it is sent to Auth and
    never logged. Auth's access tokens are opaque, so every question about the
    person behind one -- which systems they may open, what name, photo and
    role to show -- can only be answered by this call.
    """

    try:
        access_token = decrypt_token(session.access_token)
    except TokenStoreUnavailable:
        return None
    if not access_token:
        return None
    try:
        response = requests.get(
            f"{AUTH_ISSUER}/userinfo/",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=AUTH_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        claims = response.json()
    except ValueError:
        return None
    if not isinstance(claims, dict):
        return None
    return claims


def _systems_from_userinfo(session):
    """Ask Auth which systems a session may open, or ``None`` if it will not say."""

    claims = _userinfo_claims(session)
    if claims is None:
        return None
    return authorized_systems_from_claims(claims)


def session_systems(session):
    """The systems the signed-in session may open, or ``[]`` when unknown.

    Sign-in records the list with the rest of the session. A session created
    before that is filled once from Auth's ``/o/userinfo/`` answer and written
    down, so the call is made at most once in its life; a failure is recorded
    as "no systems" rather than retried on every page, because the list only
    decides which tiles the app switcher draws.
    """

    if session is None:
        return []
    if session.authorized_systems is None:
        names = _systems_from_userinfo(session)
        if names is None:
            logger.warning(
                "Auth could not report the systems for a stored session; "
                "reporting none."
            )
            names = []
        SsoSession.objects.filter(pk=session.pk).update(
            authorized_systems=names
        )
        session.authorized_systems = names
    return clean_system_names(session.authorized_systems)


# How long the copied name and photo are trusted before Auth is asked again.
# It is what lets every profile read check for a change without a userinfo call
# each time, and it is the delay a person sees between editing their name in
# Auth and reading it here.
IDENTITY_SYNC_SECONDS = 5 * 60


def identity_sync_due(session):
    """Whether the copied name and photo are old enough to ask Auth again."""

    if session is None or session.pk is None:
        return False
    if session.profile_synced_at is None:
        return True
    return (
        timezone.now() - session.profile_synced_at
        >= timedelta(seconds=IDENTITY_SYNC_SECONDS)
    )


def sync_identity(session, force=False):
    """Copy the name, photo and role Auth holds now onto the ISMP profile.

    A session asks Auth at most once per ``IDENTITY_SYNC_SECONDS``, so every
    read of the profile may call this without one userinfo call per request.
    ``force`` is for the moments the contract says must always look -- a token
    renewal -- where the window would otherwise skip a look that just came due.

    A call that fails is recorded as an attempt rather than retried with every
    request: a page that waits on a broken Auth several times a minute is worse
    for the reader than a name that catches up on the next window. Returns True
    when something was actually written.
    """

    if not force and not identity_sync_due(session):
        return False

    changed = []
    claims = _userinfo_claims(session)
    if claims is not None:
        profile = UserProfile.objects.filter(user_id=session.user_id).first()
        if profile is not None:
            changed = auth_identity.apply_identity(
                session.user, profile, claims
            )
            # Auth owns the role too, so a renewal picks up a grant or a
            # removal without waiting for the next sign-in.
            if sync_role(profile, claims):
                changed.append("role")
            # Authority lives in the grant table, not in the label above: a
            # person may hold several roles at once and the label only records
            # the strongest.
            if sync_grants(profile, claims):
                changed.append("grants")
            if sync_placement(profile, claims):
                changed.append("placement")

    now = timezone.now()
    SsoSession.objects.filter(pk=session.pk).update(profile_synced_at=now)
    session.profile_synced_at = now
    return bool(changed)


def cookie_name():
    return settings.ISMP_SESSION_COOKIE_NAME


def _cookie_options():
    return {
        "path": "/",
        "secure": settings.ISMP_SESSION_COOKIE_SECURE,
        "httponly": True,
        "samesite": settings.ISMP_SESSION_COOKIE_SAMESITE,
    }


def set_session_cookie(response, raw_id):
    response.set_cookie(
        cookie_name(),
        raw_id,
        max_age=settings.ISMP_SESSION_MAX_SECONDS,
        **_cookie_options(),
    )
    return response


def clear_session_cookie(response):
    response.delete_cookie(
        cookie_name(),
        path="/",
        samesite=settings.ISMP_SESSION_COOKIE_SAMESITE,
    )
    return response


def _access_expiry(expires_in):
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        seconds = DEFAULT_ACCESS_TOKEN_SECONDS
    return timezone.now() + timedelta(seconds=seconds)


def start_session(user, tokens, systems=()):
    """Store the tokens for a freshly signed-in browser.

    ``systems`` is the ``authorized_systems`` claim Auth sent at sign-in, kept
    with the session so the app switcher never has to ask Auth again. Returns
    ``(raw_id, session)``; only ``raw_id`` ever reaches the browser.
    """

    access_token = tokens.get("access_token") or ""
    if not access_token:
        raise ValueError("Auth returned no access token.")

    raw_id = secrets.token_urlsafe(32)
    now = timezone.now()
    session = SsoSession.objects.create(
        session_hash=hash_session_id(raw_id),
        user=user,
        access_token=encrypt_token(access_token),
        refresh_token=encrypt_token(tokens.get("refresh_token")),
        id_token=encrypt_token(tokens.get("id_token")),
        access_expires_at=_access_expiry(tokens.get("expires_in")),
        authorized_systems=clean_system_names(systems),
        last_seen_at=now,
        expires_at=now
        + timedelta(seconds=settings.ISMP_SESSION_MAX_SECONDS),
        # The claims this sign-in was built from have just been copied onto the
        # profile, so there is nothing to ask Auth again for yet.
        profile_synced_at=now,
    )
    return raw_id, session


def _live_session(raw_id):
    if not raw_id:
        return None
    try:
        session_hash = hash_session_id(raw_id)
    except TokenStoreUnavailable:
        return None
    return (
        SsoSession.objects.select_related("user")
        .filter(
            session_hash=session_hash,
            revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        .first()
    )


def load_session(raw_id):
    """The signed-in session for a cookie value, or None when it has ended."""

    session = _live_session(raw_id)
    if session is None:
        return None

    now = timezone.now()
    idle_limit = timedelta(seconds=settings.ISMP_SESSION_IDLE_SECONDS)
    if now - session.last_seen_at > idle_limit:
        end_session(session, reason="idle", revoke=True)
        return None
    return session


def touch_session(session):
    """Record activity, at most once a minute to keep writes out of every call."""

    now = timezone.now()
    if now - session.last_seen_at < timedelta(seconds=60):
        return
    SsoSession.objects.filter(pk=session.pk, revoked_at__isnull=True).update(
        last_seen_at=now
    )
    session.last_seen_at = now


def renewal_due(session):
    if not session.refresh_token:
        return False
    margin = timedelta(seconds=settings.ISMP_SESSION_RENEW_MARGIN_SECONDS)
    return session.access_expires_at - margin <= timezone.now()


def renew_session(session):
    """Renew the access token behind a session.

    Returns True while the session can still be used: either nothing was due,
    or Auth answered with a fresh token. Returns False once the session is over.
    """

    if not renewal_due(session):
        return True

    client_id, client_secret = client_credentials()
    if not client_id or not client_secret:
        logger.warning("Sign-in is not configured, so sessions cannot renew.")
        return False

    # One renewal at a time per session: a second worker waits for the lock and
    # then sees the fresh token, so a rotated refresh token is never replayed.
    with transaction.atomic():
        locked = SsoSession.objects.filter(
            pk=session.pk, revoked_at__isnull=True
        )
        if connection.features.has_select_for_update:
            locked = locked.select_for_update()
        locked = locked.first()
        if locked is None:
            return False
        if not renewal_due(locked):
            # Another request renewed it while this one waited for the lock.
            session.access_token = locked.access_token
            session.access_expires_at = locked.access_expires_at
            session.last_seen_at = locked.last_seen_at
            return True

        try:
            refresh_token = decrypt_token(locked.refresh_token)
        except TokenStoreUnavailable:
            logger.warning("A stored refresh token cannot be opened.")
            end_session(locked, reason="undecryptable", revoke=False)
            return False

        try:
            upstream = requests.post(
                f"{AUTH_ISSUER}/token/",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=AUTH_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            # A network hiccup is not a reason to sign anybody out: keep the
            # session and let the request try the token it already has.
            logger.warning("Auth could not be reached to renew a session.")
            return True

        if upstream.status_code != 200:
            # invalid_grant: the Auth session ended, or the chain was revoked.
            end_session(locked, reason="renewal-refused", revoke=False)
            return False

        try:
            payload = upstream.json()
        except ValueError:
            payload = {}
        access_token = payload.get("access_token")
        if not access_token:
            end_session(locked, reason="renewal-empty", revoke=False)
            return False

        now = timezone.now()
        refresh_token_new = payload.get("refresh_token")
        updates = {
            "access_token": encrypt_token(access_token),
            "access_expires_at": _access_expiry(payload.get("expires_in")),
            "last_seen_at": now,
        }
        # Auth rotates the refresh token on every use; keep the newest one.
        if refresh_token_new:
            updates["refresh_token"] = encrypt_token(refresh_token_new)
        id_token = payload.get("id_token")
        if id_token:
            updates["id_token"] = encrypt_token(id_token)
        SsoSession.objects.filter(pk=locked.pk).update(**updates)
        for field, value in updates.items():
            setattr(session, field, value)

    # Every renewal looks, whatever the window says: a token renewal is one of
    # the two moments the name, photo and role are contracted to be copied, and
    # it happens far less often than the five-minute window would allow.
    sync_identity(session, force=True)
    return True


def revoke_at_auth(session):
    """Tell Auth the tokens behind a session must stop working."""

    client_id, client_secret = client_credentials()
    if not client_id or not client_secret:
        return False

    revoked = False
    for field, hint in (
        ("refresh_token", "refresh_token"),
        ("access_token", "access_token"),
    ):
        try:
            token = decrypt_token(getattr(session, field))
        except TokenStoreUnavailable:
            continue
        if not token:
            continue
        try:
            requests.post(
                f"{AUTH_ISSUER}/revoke_token/",
                data={
                    "token": token,
                    "token_type_hint": hint,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=AUTH_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            logger.warning("Auth could not be reached to revoke a token.")
            continue
        revoked = True
    return revoked


def end_session(session, *, reason="", revoke=True):
    """End a session, forgetting the tokens it held."""

    if session is None:
        return
    if revoke:
        revoke_at_auth(session)
    now = timezone.now()
    SsoSession.objects.filter(pk=session.pk).update(
        revoked_at=now,
        revocation_reason=reason[:64],
        access_token="",
        refresh_token="",
        id_token="",
    )
    session.revoked_at = now
    # Signing out ends what the person was acting as, too. Without this the
    # next sign-in on the same browser would inherit the previous role and
    # place, which is the one thing a shared machine must never do.
    _revoke_context(session.user_id)


def _revoke_context(user_id):
    """Revoke the live role context of ``user_id``, if there is one."""

    from ismp import access, context_service
    from ismp.models import UserContext

    if not access.placements_enabled():
        return
    context_service.revoke_live_by_id(user_id, UserContext.REASON_LOGOUT)


def session_from_request(request):
    """The session cookie's session, renewed and touched, or None."""

    session = load_session(request.COOKIES.get(cookie_name(), ""))
    if session is None:
        return None
    if not session.user.is_active:
        end_session(session, reason="inactive", revoke=True)
        return None
    if not renew_session(session):
        return None
    touch_session(session)
    return session


def _id_token_hint(session):
    """The session's stored ID token, or "" when there is none to send.

    Must be read *before* ``end_session`` forgets the tokens. The value is a
    credential while Auth's session lives, so it is returned to the caller
    only: it is never logged, here or anywhere it is passed on.
    """

    if session is None or not session.id_token:
        return ""
    try:
        return decrypt_token(session.id_token)
    except TokenStoreUnavailable:
        # The stored token cannot be opened (key changed, or corrupt row).
        # Sign-out still works without a hint; say so without the value.
        logger.warning(
            "Signing out without id_token_hint: the stored ID token cannot "
            "be opened with TOKEN_ENCRYPTION_KEY."
        )
        return ""


def logout_url(session=None):
    """Where the browser goes after ISMP ends the session.

    Auth's sign-out page ends the Auth session and revokes every application's
    tokens. This is OIDC RP-Initiated Logout: ``id_token_hint`` names the Auth
    session being ended, ``client_id`` identifies this application,
    ``post_logout_redirect_uri`` is the registered return address and
    ``state`` is an opaque value Auth echoes back on that address.

    ``session`` is the session being ended, and must be passed *before*
    ``end_session`` runs, because that is what forgets the ID token. Without a
    usable hint (no session, no ID token stored, or a token that cannot be
    decrypted) the address falls back to ``client_id`` +
    ``post_logout_redirect_uri`` + ``state``, which Auth accepts.
    """

    client_id, _secret = client_credentials()
    query = {}
    hint = _id_token_hint(session)
    if hint:
        query["id_token_hint"] = hint
    if client_id:
        query["client_id"] = client_id
    if settings.SSO_POST_LOGOUT_REDIRECT_URI:
        query["post_logout_redirect_uri"] = settings.SSO_POST_LOGOUT_REDIRECT_URI
        # Auth echoes ``state`` on the return address, so it is only useful
        # when there is an address to return to.
        query["state"] = secrets.token_urlsafe(16)
    if not query:
        return f"{AUTH_ISSUER}/logout/"
    return f"{AUTH_ISSUER}/logout/?{urlencode(query)}"
