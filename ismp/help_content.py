"""Central location for ISMP help text and department FAQs.

The API views will use these functions to provide content to the frontend.
Keep help content separate from incident and ticket database models.
"""

# Information-icon content will be added in the next commits.
INFO_CONTENT = {}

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
