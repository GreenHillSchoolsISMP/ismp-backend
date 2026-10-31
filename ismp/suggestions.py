"""Helpers for the suggested-resolver list on unassigned tickets."""

from ismp.models import Incident, SuggestedResolver


def _owner(ticket):
    if isinstance(ticket, Incident):
        return {"incident": ticket}
    return {"service_request": ticket}


def set_suggested(ticket, user_ids):
    """Replace the officers this ticket is suggested for."""
    owner = _owner(ticket)
    SuggestedResolver.objects.filter(**owner).delete()
    SuggestedResolver.objects.bulk_create(
        [
            SuggestedResolver(resolver_id=user_id, **owner)
            for user_id in dict.fromkeys(user_ids)
        ]
    )


def clear_suggested(ticket):
    """Remove the suggestions, for example once the ticket is picked."""
    SuggestedResolver.objects.filter(**_owner(ticket)).delete()


def suggested_user_ids(ticket):
    return list(
        SuggestedResolver.objects.filter(**_owner(ticket)).values_list(
            "resolver_id", flat=True
        )
    )