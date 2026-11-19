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
  # A mistake in the roster must never stop the whole deploy.
  python manage.py seed_demo_users || echo "WARNING: the demo accounts were not created; check ISMP_DEMO_ROSTER."
fi

# Report tickets that the people who work them cannot see, and repair the safe
# case. This only reports, so it must never stop the deploy.
python manage.py check_ticket_routing --fix || echo "WARNING: the ticket routing check did not run."

# Show whether this server can send email (never the password). Report only.
python manage.py check_email_setup || echo "WARNING: the email setup check did not run."
