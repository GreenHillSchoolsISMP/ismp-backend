"""Central location for ISMP help text and department FAQs."""

INFO_CONTENT = {
    "report-incident": {
        "title": "Report an Incident",
        "text": (
            "Use this option to report a problem, unexpected event, "
            "or concern that may require attention from the school."
        ),
        "sections": [
            {
                "heading": "What to include",
                "text": (
                    "Provide a clear title, select the appropriate incident "
                    "category and subcategory, identify the location, and "
                    "describe what happened. Include contact details where required."
                ),
            },
            {
                "heading": "What happens next?",
                "text": (
                    "After submitting your report, keep the ticket reference "
                    "provided so you can check its status."
                ),
            },
            {
                "heading": "Urgent situations",
                "text": (
                    "If someone is in immediate danger, contact the appropriate "
                    "school authority or emergency service directly. Do not rely "
                    "only on submitting an online report."
                ),
            },
        ],
    },
    "request-service": {
        "title": "Request a Service",
        "text": (
            "Use this option to request a school service or assistance "
            "that you need from the appropriate department."
        ),
        "sections": [
            {
                "heading": "Choosing a service",
                "text": (
                    "Browse the available service categories and select "
                    "the service that best matches what you need."
                ),
            },
            {
                "heading": "What to include",
                "text": (
                    "Describe the service you need clearly and provide "
                    "the relevant details requested in the form."
                ),
            },
            {
                "heading": "What happens next?",
                "text": (
                    "After submitting your request, keep the ticket reference "
                    "so you can follow up on its progress."
                ),
            },
            {
                "heading": "Approval and completion",
                "text": (
                    "Some services may require approval before work can begin. "
                    "Check the information shown for your selected service "
                    "for any applicable requirements or expected lead time."
                ),
            },
        ],
    },
}

# Department FAQs will be added in a later commit.
DEPARTMENT_FAQS = {}


def get_info_content(key=None):
    """Return all information-icon content or one item by its key."""
    if key is None:
        return INFO_CONTENT

    return INFO_CONTENT.get(key)


def get_department_faqs(department=None):
    """Return all department FAQs or the FAQs for one department."""
    if department is None:
        return DEPARTMENT_FAQS

    return DEPARTMENT_FAQS.get(department)
