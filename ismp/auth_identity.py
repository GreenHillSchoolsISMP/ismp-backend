"""Copy the name and the photo from GreenHill Auth onto the ISMP row.

Auth owns those two facts. They are edited on the GreenHill account page and
arrive here as claims -- ``name`` (or ``given_name`` and ``family_name``) and
``picture``. ISMP keeps a copy so a page can draw a name without calling Auth,
and this module is the only place that copy is written, so a sign-in, a token
renewal and a profile read can never disagree about how a claim is read.

Nothing here calls the network and nothing here queries the database: callers
hand in the rows and the claims they already have in hand.
"""

# UserProfile.full_name is 150 characters and the photo column is free text;
# both bounds are checked here so a long claim cannot reach the row.
NAME_LIMIT = 150
PART_LIMIT = 150
PICTURE_LIMIT = 500

# The account row owns these; the profile row owns the rest.
_ON_ACCOUNT = ("first_name", "last_name")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def name_from_claims(claims):
    """The person's full name as Auth spells it, or ``""`` when it says nothing."""

    name = _text(claims.get("name"))
    if name:
        return name[:NAME_LIMIT]
    joined = " ".join(
        part
        for part in (
            _text(claims.get("given_name")),
            _text(claims.get("family_name")),
        )
        if part
    )
    return joined[:NAME_LIMIT]


def _split(name):
    """The two halves Auth means by ``given_name`` and ``family_name``."""

    parts = name.split(None, 1)
    if not parts:
        return "", ""
    last = parts[1] if len(parts) > 1 else ""
    return parts[0][:PART_LIMIT], last[:PART_LIMIT]


def picture_from_claims(claims):
    """Auth's link to the person's photo, or ``""`` when there is none.

    Only http(s) links are kept. The value ends up in an ``<img src>``, and a
    claim is remote input that must not be able to name a scheme of its own.
    """

    picture = _text(claims.get("picture"))
    if not picture.lower().startswith(("http://", "https://")):
        return ""
    return picture[:PICTURE_LIMIT]


def identity_from_claims(claims):
    """The fields Auth is the authority on, ready to be written down.

    Only what Auth actually answered is included, so a claim it does not send
    leaves the stored value alone -- a token that carries no ``name`` must not
    blank a person's name. The photo is the exception: an Auth that speaks the
    ``profile_version`` contract also says when someone has *no* photo, by
    leaving ``picture`` out, so a photo removed in Auth has to go here too.
    """

    fields = {}
    name = name_from_claims(claims)
    if name:
        fields["full_name"] = name
        fields["first_name"], fields["last_name"] = _split(name)
    if "profile_version" in claims or "picture" in claims:
        fields["avatar"] = picture_from_claims(claims)
    return fields


def apply_identity(user, profile, claims):
    """Write the name and the photo Auth reports onto ``user`` and ``profile``.

    Both rows must exist already. Returns the names of the fields that changed,
    so a caller can tell whether a read is stale and a test can assert on what a
    claim did; saving happens here because the two rows are saved together.
    """

    changed = []
    for field, value in identity_from_claims(claims).items():
        holder = user if field in _ON_ACCOUNT else profile
        if getattr(holder, field, None) != value:
            setattr(holder, field, value)
            changed.append(field)

    account_fields = [field for field in changed if field in _ON_ACCOUNT]
    profile_fields = [field for field in changed if field not in _ON_ACCOUNT]
    if account_fields:
        user.save(update_fields=account_fields)
    if profile_fields:
        profile.save(update_fields=profile_fields)
    return changed
