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

DEPARTMENT_FAQS = {
    "ICT": [
        {
            "question": "How do I report a computer or software problem?",
            "answer": (
                "Submit an incident and describe the device, application, "
                "error message, and what you were doing when the problem occurred."
            ),
        },
        {
            "question": "What should I do if I cannot access my account?",
            "answer": (
                "Report the access problem and identify the affected account or "
                "system. Do not include your password in the report."
            ),
        },
        {
            "question": "How do I request ICT support?",
            "answer": (
                "Open Request a Service, select the relevant available ICT "
                "service, and provide the details requested."
            ),
        },
    ],
    "Facilities": [
        {
            "question": "How do I report a maintenance problem?",
            "answer": (
                "Describe the problem, its location, and any visible damage. "
                "Include relevant details that can help staff identify it."
            ),
        },
        {
            "question": "What if a classroom or facility is damaged?",
            "answer": (
                "Submit an incident with the location and a clear description "
                "of the damage. Report any immediate danger directly to the "
                "appropriate school authority."
            ),
        },
        {
            "question": "How do I request a facilities service?",
            "answer": (
                "Select the relevant available service and explain what work "
                "or assistance is needed."
            ),
        },
    ],
    "Security": [
        {
            "question": "How do I report a security concern?",
            "answer": (
                "Describe what happened, where and when it occurred, and "
                "provide any relevant information you can safely share."
            ),
        },
        {
            "question": "What should I do if someone is in immediate danger?",
            "answer": (
                "Contact the appropriate school authority or emergency service "
                "directly. Do not wait for an online ticket to be reviewed."
            ),
        },
        {
            "question": "Can I report suspicious activity?",
            "answer": (
                "Yes. Submit an incident with factual details and avoid "
                "confronting anyone if doing so could put you at risk."
            ),
        },
    ],
    "Transport": [
        {
            "question": "How do I report a transport problem?",
            "answer": (
                "Provide the relevant route or vehicle details, the time and "
                "location, and a description of the problem."
            ),
        },
        {
            "question": "How do I request transport assistance?",
            "answer": (
                "Check the available transport services and submit the relevant "
                "request with the information requested in the form."
            ),
        },
        {
            "question": "What if a transport arrangement changes?",
            "answer": (
                "Contact the appropriate school transport contact directly "
                "when a timely response is needed, and use the platform to "
                "record the issue when appropriate."
            ),
        },
    ],
    "Student Affairs": [
        {
            "question": "How do I raise a student-related concern?",
            "answer": (
                "Submit an incident with a clear description and the relevant "
                "details. Share personal information only when necessary."
            ),
        },
        {
            "question": "Can I ask for student support?",
            "answer": (
                "Check the available services and select the one that best "
                "matches the support you need."
            ),
        },
        {
            "question": "What if my concern is sensitive?",
            "answer": (
                "Provide only the necessary details and contact the appropriate "
                "school authority directly if the matter needs urgent or "
                "confidential attention."
            ),
        },
    ],
    "Administration": [
        {
            "question": "How do I report an administrative problem?",
            "answer": (
                "Describe the issue, the relevant process or document, and "
                "any reference details needed to understand the problem."
            ),
        },
        {
            "question": "How do I request administrative assistance?",
            "answer": (
                "Select an available administrative service and complete the "
                "requested information in the service form."
            ),
        },
        {
            "question": "How can I follow up on my request?",
            "answer": (
                "Keep your ticket reference and use the available ticket "
                "tracking feature to check its status."
            ),
        },
    ],
    "HR": [
        {
            "question": "How do I raise a staff-related concern?",
            "answer": (
                "Use the appropriate incident or service option and provide "
                "the information needed to understand the concern."
            ),
        },
        {
            "question": "How do I request HR assistance?",
            "answer": (
                "Choose the relevant available HR service and submit the "
                "requested details."
            ),
        },
        {
            "question": "How should I handle confidential HR information?",
            "answer": (
                "Include only information necessary for the request. Use the "
                "school's approved confidential communication process when "
                "sensitive details should not be entered into a general ticket."
            ),
        },
    ],
    "Marketing & Communication": [
        {
            "question": "How do I report a communication problem?",
            "answer": (
                "Describe the communication issue, identify the relevant "
                "channel or material, and provide any useful reference details."
            ),
        },
        {
            "question": "How do I request communication support?",
            "answer": (
                "Select an available service for communication support and "
                "describe the purpose, audience, and assistance needed."
            ),
        },
        {
            "question": "What information should I provide for a publicity request?",
            "answer": (
                "Provide the purpose, relevant dates, intended audience, and "
                "the materials or details requested by the form."
            ),
        },
    ],
    "Boarding & Pastoral": [
        {
            "question": "How do I report a boarding-house issue?",
            "answer": (
                "Describe the issue and identify the relevant boarding area "
                "or location. Share only the personal details needed to "
                "understand the concern."
            ),
        },
        {
            "question": "How do I request pastoral support?",
            "answer": (
                "Check the available services and choose the option that best "
                "matches the support needed."
            ),
        },
        {
            "question": "What if a student needs urgent help?",
            "answer": (
                "Contact the appropriate school authority or emergency service "
                "directly. Do not rely only on submitting an online ticket."
            ),
        },
    ],
}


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
