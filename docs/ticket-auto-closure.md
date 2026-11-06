# Ticket auto-closure

Resolved tickets wait for the requester to confirm or reopen them.
If nobody responds, the system closes them automatically.

| Time after the ticket is resolved | What happens |
|---|---|
| 24 hours | The requester gets one reminder notification |
| 48 hours | The ticket closes automatically (status CLOSED, audit entry AUTO_CLOSED) |

- Applies to both incidents and service requests.
- A ticket the requester confirmed or reopened is never auto-closed.
- A ticket that is resolved again after a reopen starts a fresh 48-hour
  period and gets a fresh reminder.
- Binned tickets are skipped.
- The job is safe to run repeatedly and at the same time as requester
  actions: every ticket is locked and re-checked before it changes.

## Commands

Run once (also what a scheduler should call):

    python manage.py close_resolved_tickets

See what would happen without changing anything:

    python manage.py close_resolved_tickets --dry-run

Run continuously, every 15 minutes (same style as `run_sla_evaluator`):

    python manage.py run_closure_evaluator
    python manage.py run_closure_evaluator --interval 600

## Running it in the deployed environment

The web container only runs gunicorn, so the job needs its own process.
Pick ONE of these, not both:

1. A separate service or worker running
   `python manage.py run_closure_evaluator`, started the same way as the
   SLA evaluator (`python manage.py run_sla_evaluator`).
2. The host's scheduler (cron or similar) running
   `python manage.py close_resolved_tickets` every 15 minutes.

Use the same image, environment variables and database as the web service.

## First deployment

The first run closes every ticket that has already been resolved for more
than 48 hours. Check the size first:

    python manage.py close_resolved_tickets --dry-run

## Reading the output

    Resolved ticket closure complete: dry_run=False, incidents_closed=2,
    service_requests_closed=1, reminders_sent=3, skipped=0, errors=0

- `skipped`: another action got there first (confirmed, reopened); normal.
- `errors`: a ticket failed and will be retried on the next run. Errors are
  logged as "Could not close ..." or "Could not send reminder ...".
  Anything above 0 on consecutive runs needs a look.

## Monitoring

- Alert if the process is not running. Without it, resolved tickets stay
  Resolved and no reminders go out.
- Alert on `errors` above 0 in two runs in a row.
- Quick health check: `close_resolved_tickets --dry-run` should normally
  report 0 tickets to close. If it keeps reporting tickets that are more
  than an hour overdue, the job is not running.