# Backend development

This repository contains the Django REST API for the Greenhill ISMP.

## Local setup

Use Python 3.13. Install the requirements from requirements.txt and run python manage.py migrate followed by python manage.py runserver. Without database environment variables, the app uses a local SQLite database for quick tests.

For local PostgreSQL and Docker development, run docker compose up --build. The API will be available at http://localhost:8000/api/v1/health/.

## Quality checks

Run python manage.py check and python manage.py test. The GitHub Actions workflow runs both against PostgreSQL, scans for merge markers, and builds the Docker image on pushes and pull requests to dev and main.

## Branch flow

Create feature branches from dev and open pull requests into dev. Promote reviewed changes from dev to main through a pull request. GitHub currently cannot enforce required checks on these private repositories under the organization plan, so review the Actions results before merging.

The included health endpoint is only a starter integration point. Authentication, authorization, incident workflows, and production deployment settings are not implemented yet.