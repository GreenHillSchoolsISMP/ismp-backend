# Backend development

This repository contains the Django REST API for the Greenhill Schools Incident and Service Management Platform (ISMP).

## Local setup

Use Python 3.13 and install the dependencies from `requirements.txt`. Run
`python manage.py migrate`, `python manage.py seed_initial_configuration`, and
then `python manage.py runserver`.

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

## Incident evidence uploads

Incident submissions accept multipart form data with up to five `attachments`.
Each file must be a non-empty PDF, JPEG, or PNG no larger than 10 MB; the
combined attachment limit is 50 MB. The backend checks the extension, declared
MIME type, and file signature, then requires a successful ClamAV scan before
storing anything. If the scanner is unavailable, the request fails closed with
HTTP 503.

Docker Compose starts a ClamAV daemon for local development. For deployment,
provide a reachable private `CLAMD_HOST` and `CLAMD_PORT`. To store evidence in
AWS, set `AWS_STORAGE_BUCKET_NAME` and `AWS_S3_REGION_NAME`, and give the
application an IAM role or equivalent AWS credentials scoped to that bucket.
Evidence objects are stored under a private prefix with server-side encryption.
Enable S3 Block Public Access and least-privilege IAM; do not enable public
bucket access. With `DJANGO_DEBUG=0`, the backend requires S3 and a configured
scanner host. Locally, files use Django's private local storage unless a bucket
is configured.

The incident API accepts JSON as before and also accepts `multipart/form-data`.
`GET /api/v1/campuses/` provides the campus choices used by the reporting form.
Evidence metadata is linked to its incident in the database; file URLs are not
returned by the API. Only staff users can download evidence via
`GET /api/v1/incident-attachments/<id>/download/`; responses use
`Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`.
Configure the reverse proxy or ingress to reject request bodies above 55 MB so
oversized requests are stopped before Django receives them.

## Quality checks

Run the following commands before committing changes:

```bash
python manage.py check
python -m pytest -q
```

The Django system check identifies common configuration issues. The test suite checks application behavior, including the help-content functions and API responses.

The GitHub Actions workflow also runs checks against PostgreSQL, scans for unresolved merge-conflict markers, and builds the Docker image on pushes and pull requests to `dev` and `main`.

The upload tests use a mocked clean/infected/unavailable scanner and temporary
local storage, so they do not require AWS credentials or a running ClamAV
daemon. Run the full backend test suite with the commands above.

## Incident SLA escalations

The backend tracks SLA escalation events for Incidents with a configured
`sla_due_at`. Run the check manually with:

```bash
python manage.py check_sla_escalations
```

The check creates one `AT_RISK` event when an active Incident's deadline is
within 60 minutes and one `BREACHED` event when its deadline has passed.
Repeated checks are safe; an alert is created once per supervisor and event.
If a supervisor notification cannot be created, the event remains pending
notification and a later check retries it.

Run this command periodically from the deployment platform's scheduler,
using the same application image and database environment as the web process.
A five-minute interval is recommended so the 60-minute at-risk window is
checked regularly. The current Docker Compose and CI configurations do not
configure a recurring scheduler; production deployment must provide one.

If the platform has no scheduler, run the evaluator as a long-lived process
instead. It runs `check_sla_escalations` every five minutes by default and keeps
running if a single check fails:

```bash
python manage.py run_sla_evaluator
python manage.py run_sla_evaluator --interval 60
```

Use `--max-runs N` to stop after N checks, for example when testing. One
evaluator process per environment is enough.

Department Supervisors can list active escalation events with
`GET /api/v1/technician/sla-escalations/` and acknowledge an event with
`POST /api/v1/technician/sla-escalations/<id>/acknowledge/`. Reassign tickets
through the existing `POST /api/v1/technician/tickets/<ticket_number>/reassign/`
endpoint.

## Branch workflow

Create feature branches from `dev` and open pull requests into `dev`. Promote reviewed changes from `dev` to `main` through a pull request.

Review the relevant GitHub Actions results before merging.

## Current implementation and limitations

The backend includes category and subcategory retrieval, incident submission and retrieval, ticket tracking, service requests, and help-content retrieval.

The department FAQs are currently available through backend helper functions rather than a dedicated API endpoint.

Authentication, authorization, and production deployment configuration must be reviewed and completed as the project evolves. The Docker image currently uses Django's development server, so it should not be treated as a production deployment configuration.
