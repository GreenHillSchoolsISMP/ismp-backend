#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate
python manage.py seed_initial_configuration
python manage.py seed_service_catalogue
python manage.py seed_app_content
python manage.py cleanup_legacy_catalogue --apply