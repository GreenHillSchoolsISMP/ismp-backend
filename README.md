# ISMP Backend

Django REST Framework API foundation for the Greenhill Schools Incident and Service Management Platform (ISMP). The current API contains a health endpoint for frontend connectivity checks. Product endpoints, authentication, and incident workflows are still to be implemented.

## Stack

- Python 3.13
- Django 5.2
- Django REST Framework
- PostgreSQL 17 for Docker development and GitHub Actions
- SQLite by default for a quick local setup without database environment variables
- Docker Compose for the API and PostgreSQL development services

## Requirements

- Python 3.13
- pip
- Docker with Docker Compose, if you want to run PostgreSQL and the API in containers

## Run locally

Create and activate a virtual environment, install dependencies, apply Django migrations, and start the development server:

```sh
python -m venv .venv
# macOS/Linux
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

The API is available at `http://localhost:8000`. The health endpoint is `http://localhost:8000/api/v1/health/` and returns:

```json
{
  "status": "ok"
}
```

Without `DB_HOST`, Django uses a local SQLite database at `db.sqlite3`. To run against PostgreSQL without Compose, set `DB_HOST` and the `DB_NAME`, `DB_USER`, `DB_PASSWORD`, and `DB_PORT` variables before starting Django. The presence of `DB_HOST` selects PostgreSQL in the Django settings.

## Run with Docker Compose

From this repository, start PostgreSQL and the API with:

```sh
docker compose up --build
```

Compose waits for PostgreSQL to pass its health check, applies migrations, and starts Django's development server. Visit `http://localhost:8000/api/v1/health/`. The database uses a named Docker volume so its data persists when containers stop.

Stop the services with `Ctrl+C`, then run `docker compose down`. The credentials and Django key in the Compose file are for local development only; replace them with secure environment values for any deployed environment.

## Configuration

The Django settings read these environment variables:

| Variable | Purpose | Default / behavior |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | Django signing key | Development-only placeholder; set a private value for deployment |
| `DJANGO_DEBUG` | Enables Django debug mode when set to `1` | `0` |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed host names | `localhost,127.0.0.1` |
| `CORS_ALLOWED_ORIGINS` | Comma-separated browser origins allowed to call the API | `http://localhost:5173,http://localhost:8080` |
| `DB_HOST` | PostgreSQL host; setting it selects PostgreSQL | Unset means SQLite |
| `DB_NAME` | PostgreSQL database name | `ismp` |
| `DB_USER` | PostgreSQL user | `ismp` |
| `DB_PASSWORD` | PostgreSQL password | Empty unless configured |
| `DB_PORT` | PostgreSQL port | `5432` |

Set `CORS_ALLOWED_ORIGINS` to include the exact frontend origin used in development or deployment. Do not commit production secrets or credentials.

## Tests and checks

```sh
python manage.py check
python manage.py test
```

`python manage.py check` runs Django's system checks for common configuration and model issues. `python manage.py test` discovers and runs the Django test suite using Django's test runner and an isolated test database.

The current test is in `api/tests.py`. It uses Django REST Framework's `APITestCase` client to send a real in-process `GET` request to `/api/v1/health/`, then checks that the response is HTTP 200, contains the JSON object `{"status": "ok"}`, and has the JSON content type. It exercises Django routing, the API view, and response rendering without starting a separate web server.

When run locally with the default settings, tests use Django's temporary SQLite test database. GitHub Actions starts a PostgreSQL 17 service and sets the database environment variables before running both `manage.py check` and `manage.py test`, so CI verifies the configured PostgreSQL path as well.

Add tests with each API feature, including success, validation, permission, and error cases as those behaviors are implemented. The current health test does not verify authentication, authorization, or product workflows.

## Project layout

```text
api/
  views.py            Health endpoint view
  urls.py             API route definitions
  tests.py            API endpoint tests
server/
  settings.py         Django, CORS, and database configuration
  urls.py             Project route configuration
  wsgi.py             WSGI entry point
  asgi.py             ASGI entry point
manage.py             Django management commands
requirements.txt      Pinned Python dependencies
Dockerfile            Backend container image
docker-compose.yml    Local PostgreSQL and API services
```

## GitHub Actions

The `Backend CI` workflow runs on pushes to `dev` or `main` and on pull requests targeting either branch. It installs Python 3.13 dependencies, scans for unresolved merge-conflict markers, runs Django's system checks and test suite against PostgreSQL 17, and builds the Docker image. The workflow verifies the image can build; it does not publish or deploy it.

## Branch workflow

Create feature branches from `dev` and open pull requests into `dev`. Promote reviewed changes from `dev` to `main` through a pull request. Check the relevant Actions run before merging; required checks are not enforced for these private repositories under the current organization plan.

## Production readiness

The Dockerfile currently starts Django's development server with `runserver`; it is intended for development and CI image checks, not production traffic. Before deployment, use a production WSGI or ASGI server, provide a unique secret key, set `DJANGO_DEBUG=0`, restrict allowed hosts and CORS origins, configure HTTPS and static files, and use a production PostgreSQL database with backups. Authentication, authorization, logging, and the approved ISMP business features also need to be added before the API is production-ready.
