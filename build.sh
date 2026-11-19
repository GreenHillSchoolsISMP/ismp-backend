#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate
python manage.py seed_initial_configuration
python manage.py seed_service_catalogue
python manage.py seed_app_content
python manage.py seed_department_faqs
python manage.py seed_escalation_matrix
# Create the demo login accounts, only when a roster is set on this service.
if [ -n "${ISMP_DEMO_ROSTER:-}" ]; then
  python manage.py seed_demo_users
fi
