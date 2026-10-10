# Backend development

This repository contains the Django REST API for the Greenhill Schools Incident and Service Management Platform (ISMP).

## Local setup

Use Python 3.13 and install the dependencies from `requirements.txt`. Run `python manage.py migrate` followed by `python manage.py runserver`.

Without database environment variables, the application uses a local SQLite database.

For local PostgreSQL and Docker development, run:

```bash
docker compose up --build
```

The API will be available at `http://localhost:8000`.

## Help content

The API provides information content for the incident-reporting and service-request screens.

### Help endpoint

Use the following endpoint to retrieve help content:

`GET /api/v1/help/<key>/`

Available keys:

| Key | Purpose |
| --- | --- |
| `report-incident` | Guidance for reporting an incident |
| `request-service` | Guidance for requesting a service |

Examples:

```http
GET /api/v1/help/report-incident/
GET /api/v1/help/request-service/
```

A successful response returns a JSON object containing a title, explanatory text, and sections with headings and guidance.

If the requested key does not exist, the endpoint returns HTTP `404` with this response:

```json
{
  "detail": "Help content not found."
}
```

### Department FAQs

Department FAQ content is maintained in `ismp/help_content.py` in the `DEPARTMENT_FAQS` dictionary.

The current FAQ collections cover ICT, Facilities, Security, Transport, Student Affairs, Administration, HR, Marketing & Communication, and Boarding & Pastoral.

The helper function `get_department_faqs()` returns all department FAQs, while `get_department_faqs(department)` returns the FAQs for a specified department. An unknown department returns `None`.

**Note:** The department FAQ data currently has no dedicated API endpoint. The functions provide access to the content within the backend.

### Maintaining help content

The information-icon content is maintained in `INFO_CONTENT`. Use `get_info_content()` to retrieve all information content or `get_info_content(key)` to retrieve one item.

When adding or updating help content, update the tests in `ismp/tests/test_help_content.py` to verify the content and expected endpoint responses.

## Quality checks

Run the following commands before committing changes:

```bash
python manage.py check
python -m pytest -q
```

The Django system check identifies common configuration issues. The test suite checks application behavior, including the help-content functions and API responses.

The GitHub Actions workflow also runs checks against PostgreSQL, scans for unresolved merge-conflict markers, and builds the Docker image on pushes and pull requests to `dev` and `main`.

## Branch workflow

Create feature branches from `dev` and open pull requests into `dev`. Promote reviewed changes from `dev` to `main` through a pull request.

Review the relevant GitHub Actions results before merging.

## Current implementation and limitations

The backend includes category and subcategory retrieval, incident submission and retrieval, ticket tracking, service requests, and help-content retrieval.

The department FAQs are currently available through backend helper functions rather than a dedicated API endpoint.

Authentication, authorization, and production deployment configuration must be reviewed and completed as the project evolves. The Docker image currently uses Django's development server, so it should not be treated as a production deployment configuration.
