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

## Deploying and scheduling

Production uses PostgreSQL. Local development uses SQLite, so do not
schedule the job on a laptop.

**Each environment needs its own schedule.** Render and the droplet use
separate PostgreSQL databases, so scheduling the job on one does nothing for
the other. Set it up, and run the steps below, on both.

### Every deployment that includes this feature, in this order

1. Deploy the code.
2. Run the migrations: `python manage.py migrate`
   (migration 0060 adds `closed_at`, `closure_reminder_sent_at` and the
   Closed status for service requests). On Render, check that the build or
   pre-deploy step runs it. On the droplet, run it by hand.
3. See how many old resolved tickets would close on the first run:
   `python manage.py close_resolved_tickets --dry-run`
   The first real run closes every ticket that has already been resolved
   for more than 48 hours.
4. Turn on the schedule.

Repeat all four steps on each environment, and check each one separately.

Without step 2 the job fails with "no such column", logs the error and
changes nothing.

### Render

Use the same repository, branch and environment variables as the web
service (including the database URL), then pick ONE:

- **Cron Job**: command `python manage.py close_resolved_tickets`,
  schedule `*/15 * * * *`.
- **Background Worker**: start command
  `python manage.py run_closure_evaluator`. Choose this if the SLA
  evaluator already runs as a worker.

Output appears in the service's Logs tab.

### Droplet

Add a cron entry for the user that runs the app (`crontab -e`):

    */15 * * * * cd /path/to/ismp-backend && /path/to/venv/bin/python manage.py close_resolved_tickets >> /var/log/ticket-closure.log 2>&1

If the app runs in Docker, use the same schedule with
`docker compose exec -T ismp-backend python manage.py close_resolved_tickets`
as the command. To keep a long-running process instead, run
`python manage.py run_closure_evaluator` as a systemd or compose service,
the same way `run_sla_evaluator` is run.

Output goes to `/var/log/ticket-closure.log`.

## Reading the output

    Resolved ticket closure complete: dry_run=False, incidents_closed=2,
    service_requests_closed=1, reminders_sent=3, skipped=0, errors=0

- `skipped`: another action got there first (confirmed, reopened); normal.
- `errors`: a ticket failed and will be retried on the next run. Errors are
  logged as "Could not close ..." or "Could not send reminder ...".
  Anything above 0 on consecutive runs needs a look.

With `--dry-run` the counts mean "would close" and "would remind".

## Monitoring

- Alert if the schedule or process is not running, on each environment.
  Without it, resolved tickets stay Resolved and no reminders go out.
- Alert on `errors` above 0 in two runs in a row.
- Quick health check: `close_resolved_tickets --dry-run` should normally
  report 0 tickets to close. If it keeps reporting tickets that are more
  than an hour overdue, the job is not running.