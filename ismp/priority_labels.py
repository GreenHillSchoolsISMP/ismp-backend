"""The plain names for the priority codes, in one place.

P1 to P4 mean little to people outside the team, so anything shown to a
person (emails, settings) shows the name next to the code.
"""

PRIORITY_LABELS = {
    "P1": "Critical",
    "P2": "High",
    "P3": "Medium",
    "P4": "Low",
}


def priority_display(priority):
    """Return e.g. ``P3 · Medium``, the code alone when it has no name."""
    if not priority:
        return "No priority"
    label = PRIORITY_LABELS.get(priority)
    return f"{priority} · {label}" if label else str(priority)