# ISMP Backend

Django REST Framework API for the Greenhill Schools Incident and Service Management Platform (ISMP). It provides incident reporting, evidence uploads, category and campus lookups, ticket tracking, service requests, and help content. The Docker Compose configuration is for local development only.

## Stack

- Python 3.13
- Django 6.1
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
python manage.py seed_initial_configuration
python manage.py runserver
```

The API is available at `http://localhost:8000`. Compose applies migrations and seeds the initial categories, subcategories, and campuses. The health endpoint is `http://localhost:8000/api/v1/health/` and returns:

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

Compose waits for PostgreSQL, applies migrations, seeds the initial incident
categories and campuses, and starts the API alongside ClamAV. Visit
`http://localhost:8000/api/v1/health/`. The database uses a named Docker volume
so its data persists when containers stop.

Stop the services with `Ctrl+C`, then run `docker compose down`. The credentials and Django key in the Compose file are for local development only; replace them with secure environment values for any deployed environment.

## Configuration

The Django settings read these environment variables:

| Variable | Purpose | Default / behavior |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | Django signing key | Development-only placeholder; set a private value for deployment |
| `DJANGO_DEBUG` | Enables Django debug mode when set to `1` | `0` |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed host names | `localhost,127.0.0.1` |
| `CORS_ALLOWED_ORIGINS` | Comma-separated browser origins allowed to call the API | `http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174,https://ismp-frontend-1.onrender.com` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated origins trusted for CSRF checks | Same five local and frontend origins as `CORS_ALLOWED_ORIGINS` |
| `DB_HOST` | PostgreSQL host; setting it selects PostgreSQL | Unset means SQLite |
| `DB_NAME` | PostgreSQL database name | `ismp` |
| `DB_USER` | PostgreSQL user | `ismp` |
| `DB_PASSWORD` | PostgreSQL password | Empty unless configured |
| `DB_PORT` | PostgreSQL port | `5432` |
| `CLAMD_HOST` | Private ClamAV daemon host | `127.0.0.1` locally |
| `CLAMD_PORT` | ClamAV daemon port | `3310` |
| `CLAMD_TIMEOUT` | Scan socket timeout in seconds | `60` |
| `AWS_STORAGE_BUCKET_NAME` | Private S3 bucket for evidence | Unset uses local storage only with debug enabled |
| `AWS_S3_REGION_NAME` | Region for the evidence bucket | Required when S3 storage is enabled |

Set `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS` to the exact origins used in each environment. These lists default to the four local Vite origins and `https://ismp-frontend-1.onrender.com`; setting either environment variable replaces that list. CORS never allows all origins. Do not commit production secrets or credentials.

## Tests and checks

```sh
python manage.py check
python manage.py test
```

`python manage.py check` runs Django's system checks for common configuration and model issues. `python manage.py test` discovers and runs the Django test suite using Django's test runner and an isolated test database.

The tests live in `ismp/tests/` and use Django's temporary SQLite database by default. Upload tests mock ClamAV and use temporary local storage; they cover file signatures, limits, incident linkage, scanner failures, and staff-only downloads. GitHub Actions also runs the test suite against PostgreSQL.

## Project layout

```text
ismp/
  filevalidation.py   Evidence type, signature, and size validation
  malware_scanning.py ClamAV network scanner integration
  models.py           Incident and attachment records
  serializers.py      API validation and evidence persistence
  views.py             API endpoints
  tests/               Backend behavior tests
greenhill/settings.py  Django, storage, CORS, and database configuration
manage.py              Django management commands
requirements.txt       Pinned Python dependencies
Dockerfile             Backend container image
docker-compose.yml     Local PostgreSQL, ClamAV, and API services
```

## GitHub Actions

The `Backend CI` workflow runs on pushes to `dev` or `main` and on pull requests targeting either branch. It installs Python 3.13 dependencies, scans for unresolved merge-conflict markers, runs Django's system checks and test suite against PostgreSQL 17, and builds the Docker image. The workflow verifies the image can build; it does not publish or deploy it.

## Branch workflow

Create feature branches from `dev` and open pull requests into `dev`. Promote reviewed changes from `dev` to `main` through a pull request. Check the relevant Actions run before merging; required checks are not enforced for these private repositories under the current organization plan.

## Production readiness

The Dockerfile currently starts Django's development server with `runserver`; it is intended for development and CI image checks, not production traffic. Before deployment, use a production WSGI or ASGI server, provide a unique secret key, set `DJANGO_DEBUG=0`, restrict allowed hosts and CORS origins, configure HTTPS and static files, and use a production PostgreSQL database with backups. Configure the S3 bucket with Block Public Access, least-privilege IAM permissions, encryption, and a private network path to ClamAV. Incident submission is public by design; add rate limiting and abuse controls before exposing it broadly. Account authentication and the wider production authorization model also remain future work.
