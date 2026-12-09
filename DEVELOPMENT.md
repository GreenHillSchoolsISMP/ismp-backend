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

### Signing in locally

The backend never makes up a user. Every request that needs to know who is
acting (the profile, settings, notifications, my tickets and the bin) is
refused with a 401 or 403 unless someone is signed in, and a signed-in person
only ever sees their own data. There is no demo account.

To work locally without the school's sign-in service, use a real Django
account:

1. Create one: `python manage.py createsuperuser`.
2. Open `http://localhost:8000/admin/` and sign in with it. The session cookie
   is shared with the frontend (cookies ignore the port), so the app at
   `http://localhost:5173` then runs as that account.
3. The first time the account is used, a profile is created from its name and
   a default `Staff` role. Set a different role or a campus and department in
   the admin if you need to try a role-specific page.

Reports made through the public page (`/report`) need no account at all.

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

Department FAQs are stored in the database (`DepartmentFaq`) and seeded with
`python manage.py seed_department_faqs`. The seed covers all eleven
departments and never overwrites an existing question. Any signed-in staff
member can read them through the FAQ endpoint. Only administrators can add,
edit or delete them, through `faq-admin/` and `faq-admin/<id>/`. Deleting is a
soft delete (`is_active=false`).

### Maintaining help content

The information-icon content is maintained in `INFO_CONTENT`. Use `get_info_content()` to retrieve all information content or `get_info_content(key)` to retrieve one item.

When adding or updating help content, update the tests in `ismp/tests/test_help_content.py` to verify the content and expected endpoint responses.

## Ticket attachments

Incident and Service Request submissions accept multipart `attachments`.
The shared backend validator accepts non-empty JPEG, PNG, PDF, and supported
legacy and Open XML Office files. Each file is limited to 10 MiB, at most five
files may be attached to a ticket in total, and the existing 100 MiB aggregate
request limit remains in place. The extension, declared MIME type, file
signature, and supported Office ZIP structure are checked server-side.

The existing ClamAV scanner helper is not currently invoked by the submission
or follow-up upload paths. Configure and validate scanner availability before
re-enabling scanning; uploads must not be described as malware-scanned until
that integration is active. Locally, files use Django's configured storage.
When S3 is configured, objects use the private `private` prefix, authenticated
storage URLs, and server-side encryption. Keep S3 Block Public Access enabled
and use least-privilege IAM.

Authenticated requesters may manage attachments on their own tickets.
Currently assigned Campus Action Officers may manage attachments only on
tickets assigned to them, and administrators retain access. Supervisors and
former assignees are not granted access solely by role.

| Method and endpoint | Purpose |
| --- | --- |
| `GET /api/v1/tickets/<ticket_number>/attachments/` | List attachment metadata and a link endpoint for each file. |
| `POST /api/v1/tickets/<ticket_number>/attachments/` | Upload one or more files as multipart `attachments`. |
| `GET /api/v1/tickets/<ticket_number>/attachments/<id>/download-link/` | Issue a user-bound download URL valid for five minutes. |
| `GET /api/v1/ticket-attachments/download/<token>/` | Download through the authenticated API; current ticket access is checked again. |

The list response contains `id`, `original_name`, `content_type`, `size`,
`created_at`, and `download_link_url`; it never includes a storage URL. The
download-link response is:

```json
{
  "url": "https://api.example/api/v1/ticket-attachments/download/<token>/",
  "expires_in_seconds": 300
}
```

The signed URL is bound to the authenticated user. The download endpoint also
rechecks the user's current ticket access, so reassignment immediately
invalidates a former assignee's access even if they still possess a link.
Downloads are streamed as attachments with `X-Content-Type-Options: nosniff`
and `Cache-Control: private, no-store`. The existing
`/api/v1/incident-attachments/<id>/download/` and
`/api/v1/service-request-attachments/<id>/download/` endpoints remain available
for authenticated users with current ticket access.

Rejected uploads return HTTP 400 with a message under `attachments`. Errors
include unsupported or mismatched file types, empty files, files above 10 MiB,
and attempts to exceed five total files. `GET /api/v1/attachments/rules/`
publishes the accepted extensions, MIME types, per-file byte limit, attachment
count, and aggregate-size limit for client-side display; the backend enforces
the same rules regardless of the client.

Post-submission uploads lock the ticket row while recounting and storing files.
Databases that support row-level `SELECT FOR UPDATE` serialize concurrent
uploads for a ticket. SQLite does not provide that locking guarantee and is
intended for local development, not concurrent production writes.

## Status-change notifications

Genuine status transitions for Incidents and Service Requests create one
requester notification through the existing notification model. The requester
preference `notify_ticket_updates` is respected. The status write, audit entry,
and notification are kept in the same transaction on application transition
paths, including the Incident admin status editor.

The existing notification APIs remain unchanged:
`GET /api/v1/notifications/` retrieves notifications,
`POST /api/v1/notifications/<id>/read/` marks one as read, and
`POST /api/v1/notifications/read-all/` marks the user's notifications read.
The frontend notification bell calculates unread count from the returned
`read` fields; no separate unread-count endpoint is needed.

## Automatic resolver assignment

Each Department uses `LEAST_LOADED` by default, preserving the existing
workload-based selection. Administrators can change `assignment_method` in
Django Admin or through the department configuration API.

Department Supervisors can view or update their own department's method with:

```text
GET   /api/v1/departments/<department_id>/assignment-method/
PATCH /api/v1/departments/<department_id>/assignment-method/
```

Send `{"assignment_method": "ROUND_ROBIN"}` or
`{"assignment_method": "LEAST_LOADED"}` for PATCH. Supervisors must have a
valid campus and department profile scope, and may only update their
profile's department. Administrators can configure any department.

Round-robin rotation is tracked independently for each department and campus.
Only active Campus Action Officers who pass the existing availability and
ticket-cap checks are considered. The cursor advances only when ticket
assignment and its audit/notification work commit successfully. PostgreSQL
row locks serialize assignments sharing the same department/campus cursor;
SQLite does not provide equivalent concurrency guarantees.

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

The existing `check_sla_escalations` evaluator handles DS-04 At-Risk and
Breached events and the later escalation tiers. Run it manually with:

```bash
python manage.py check_sla_escalations
```

The existing DS-04 events remain unchanged: `AT_RISK` is created when an
active Incident's deadline enters its at-risk window and `BREACHED` when the
deadline passes. The at-risk window is configurable per category and priority
through `at_risk_minutes` on the active `SLATarget` (`POST`/`PATCH
/api/v1/sla-targets/`). Null keeps the historical 60-minute default. It must
be positive and less than `target_minutes`.

The same `SLATarget` API accepts three additional nullable, positive,
minute-based waits:

| Field | Meaning |
| --- | --- |
| `tier2_wait_minutes` | Wait after the recorded DS-04 `BREACHED` event before a Tier 2 overdue escalation. |
| `tier3_wait_minutes` | Wait after the recorded Tier 2 overdue event before Tier 3. It can only be set when `tier2_wait_minutes` is set. |
| `unpicked_wait_minutes` | Wait from the current `unpicked_since` timestamp before an unpicked Tier 2 escalation. |

Null disables that escalation path; no default wait is substituted. Tier 2
and Tier 3 waits are sequential: Tier 3 time starts at the actual Tier 2 event
`created_at`, not at the original SLA breach or due time. Changing a configured
wait affects future evaluator decisions but does not rewrite recorded events.

An unpicked Incident has either no assigned technician or an assigned
technician whose `accepted_at` is null. Its timer starts on incident creation,
resets when auto/manual assignment or transfer starts a new unpicked period,
and is cleared on acceptance or self-assignment. `updated_at` is not used as a
timer. Reassignment advances the SLA episode so pending notifications and
future overdue events from the previous chain are stopped; it does not change
`sla_due_at`. Transfer continues to recalculate the SLA deadline only when its
existing category/subcategory behavior does so. Resolution and closure stop
both escalation flows. Reopening advances the existing SLA episode and keeps
earlier event records as history.

Role mapping and recipients:

* Tier 2 overdue and unpicked events notify active `Department Supervisor`
  profile users for the Incident's campus and department (Campus Leads).
* Tier 3 overdue events notify active users with the existing `Administrator`
  profile role. Django `is_staff` and `is_superuser` do not determine these
  recipients.
* Existing DS-04 events continue notifying scoped active Department
  Supervisors, the assigned resolver, and suggested resolvers.
* Recipients are deduplicated. In-app notifications are unique per event and
  recipient. If there are no eligible recipients or delivery fails, the event
  remains pending for a later evaluator run. Events from resolved, closed,
  reassigned, or superseded unpicked episodes are not delivered later.

Historical unpicked assignment timestamps cannot be reconstructed for existing
Incidents because the former schema did not record assignment time. The
migration leaves `unpicked_since` null for existing rows; those rows do not
start an unpicked countdown until an assignment/transfer transition records a
known timer. New incidents and subsequent state transitions maintain it.

Run this command periodically from the deployment platform's scheduler,
using the same application image and database environment as the web process.
A five-minute interval is recommended; escalation occurs on the first run at
or after the configured wait expires, so actual delivery can lag by up to one
scheduler interval plus job runtime. `docker-compose.prod.yml` runs the
evaluator as the `sla-evaluator` service. Local Docker Compose and CI do not,
so run it manually when testing.

If the platform has no scheduler, run the evaluator as a long-lived process
instead. It runs `check_sla_escalations` every five minutes by default and keeps
running if a single check fails:

```bash
python manage.py run_sla_evaluator
python manage.py run_sla_evaluator --interval 60
```

Use `--max-runs N` to stop after N checks, for example when testing. One
evaluator process per environment is enough.

Supervisors, Department Heads and administrators can list active escalation
events (the scope depends on the role, see below) with
`GET /api/v1/technician/sla-escalations/` and acknowledge an event with
`POST /api/v1/technician/sla-escalations/<id>/acknowledge/`. Reassign tickets
through the existing `POST /api/v1/technician/tickets/<ticket_number>/reassign/`
endpoint.

### Frontend escalation integration contract

Use the authenticated, role/campus/department-scoped
`GET /api/v1/technician/queue/` response as the source of ticket escalation
status and history. Incident queue records now include:

```json
{
  "current_escalation_tier": 2,
  "escalation_history": [
    {
      "id": 123,
      "event_type": "BREACHED",
      "reason": "Breached",
      "tier": 1,
      "episode": 1,
      "created_at": "2026-11-03T08:00:00Z"
    },
    {
      "id": 124,
      "event_type": "TIER2_OVERDUE",
      "reason": "Tier 2 overdue",
      "tier": 2,
      "episode": 1,
      "created_at": "2026-11-03T08:30:00Z"
    }
  ]
}
```

`current_escalation_tier` is the highest recorded tier in the current
`sla_escalation_episode`, or null when the current episode has no escalation.
`escalation_history` is chronological and includes earlier episodes, with
`event_type`, display `reason`, tier, episode, timestamp, and event id. Service
queue items return null and an empty array for these Incident-only fields.
`GET /api/v1/technician/sla-escalations/` also returns `reason`, `tier`, and
`notifications_sent_at` for active queue events. The frontend should render
these backend values directly rather than recalculating escalation status or
storing an authoritative tier/history in local storage.

Escalation events can also be `MANUAL_TIER2` or `MANUAL_TIER3`. The
`sla-escalations` list now returns `incident_campus`, `note` (the reason a
person typed, empty for automatic events) and `escalated_by_name`.

## Ticket progress timeline

The authenticated requester-owned endpoint
`GET /api/v1/tickets/<ticket_number>/progress/` returns the existing ticket
details together with `current_stage`, ordered `stages`, a chronological
`timeline`, `current_stage_timestamp`, and `history_complete`. Both Incidents
and Service Requests are supported. The public
`/api/v1/tickets/track/<ticket_number>/` endpoint is separate and unchanged.

The tracker stages are Reported, In Progress, On Hold, and Resolved. Incident
statuses `PENDING` and `PENDING_PARTS`, and Service Request status
`PENDING_PARTS`, map to On Hold. Service Request statuses `SUBMITTED`,
`PENDING_APPROVAL`, and `OPEN` map to Reported. Incident `CLOSED` maps to
Resolved. Each transition that changes tracker stage is kept as a timeline
visit; repeated visits, such as In Progress to On Hold to In Progress, remain
separate. Raw status transitions within one stage are audited but do not add a
duplicate tracker-stage visit.

`current_stage` is nullable for an unrecognized status. Each `stages` entry
contains the stage name and whether it has ever been reached; the current stage
is considered reached even when its historical timestamp is unavailable.
`timeline` contains the Reported event and known stage-entry visits, with the
raw status and timestamp for each event. A legacy Reported event may have a
null status because its initial status was not recorded. `current_stage_timestamp`
is the latest known entry time for the current stage, or null when it is
unknown. `history_complete` is true only when the ticket has a creation marker
and its recorded raw status transitions form a complete chain to the current
status.

Newly created tickets start status-history tracking in the existing audit
table. Their initial Reported timestamp uses the stored ticket creation time;
subsequent stage timestamps use recorded status-transition times. Tickets
created before tracking was introduced can expose any existing status audit
events, but return `history_complete: false`. Missing historical transitions
are not reconstructed from `updated_at` or `resolved_at`; an unknown current
stage has a null `current_stage`. A stage can be marked reached from the
current status even when its historical entry timestamp is unknown.

Example tracker fields:

```json
{
  "current_stage": "On Hold",
  "stages": [
    {"stage": "Reported", "reached": true},
    {"stage": "In Progress", "reached": true},
    {"stage": "On Hold", "reached": true},
    {"stage": "Resolved", "reached": false}
  ],
  "timeline": [
    {"stage": "Reported", "status": "OPEN", "timestamp": "2026-02-01T10:00:00Z"},
    {"stage": "In Progress", "status": "IN_PROGRESS", "timestamp": "2026-02-01T10:30:00Z"},
    {"stage": "On Hold", "status": "PENDING_PARTS", "timestamp": "2026-02-01T11:00:00Z"}
  ],
  "current_stage_timestamp": "2026-02-01T11:00:00Z",
  "history_complete": true
}
```

## Ticket updates

The requester and the ticket's currently assigned Campus Action Officer can
list and add public messages for incidents and service requests at
`GET` and `POST /api/v1/tickets/<ticket_number>/updates/`. Requests for
missing, deleted, or inaccessible tickets return the same `404`. Supervisors,
Department Heads, administrators, other queue-visible staff, and former
assignees do not gain access through their roles. Reassignment changes staff
conversation access immediately; the new assignee can see the existing
conversation.

The response `timeline` combines recorded status transitions and explicit
public messages, newest first. Each item contains `at`, `label`, `note`, and
`type` (`status_change` or `public_message`). Public-message items also contain
`sender` (`requester` or `technician`) and `sender_name` (or `null` when no
reliable display name is available). Status-history completeness is reported
separately as `status_history_complete`. Events that predate recorded history
are not reconstructed. Internal `WorkNote` records are never included; they
remain available only through the staff-scoped technician notes endpoint.

Post a requester-visible message with `{"message": "..."}`. The sender is
derived from the authenticated user and ticket relationship; client-supplied
sender or author fields are rejected. Each message and its `PUBLIC_MESSAGE_SENT`
audit entry are saved atomically. The other participant is notified in-app when
their `notify_ticket_updates` preference is enabled; notifications contain no
message body. Messages are allowed regardless of ticket status.

Every transition into `PENDING_PARTS` requires a nonblank `hold_reason`. The
status-update and purchase-requisition APIs accept this field, and Django
Admin requires it when changing an Incident into that status. The value is
stored in the existing audit reason field and included only in that hold
transition. No reason is inferred for older hold events.

## Branch workflow

Create feature branches from `dev` and open pull requests into `dev`. Promote reviewed changes from `dev` to `main` through a pull request.

Review the relevant GitHub Actions results before merging.

## Current implementation and limitations

The backend includes category and subcategory retrieval, incident submission and retrieval, ticket tracking, service requests, and help-content retrieval.

Authentication, authorization, and production deployment configuration must be reviewed and completed as the project evolves. The Docker image currently uses Django's development server, so it should not be treated as a production deployment configuration.

## Escalation matrix and manual escalation

### Tiers

| Tier | Who | Gets it when |
|------|-----|--------------|
| 1 | The assigned resolver | The ticket is raised. |
| 2 | Department Supervisors of the ticket's campus and department | Automatic rules below, or a manual escalation by an officer. |
| 3 | The department's Department Head and Administrators | Automatic rules below, or a manual escalation by a supervisor. |

There is no Tier 4: Tier 3 is the executive level.

### How an escalation is triggered

1. **Elapsed time (P1 and P2).** Each department's matrix row has
   `tier2_elapsed_minutes` and `tier3_elapsed_minutes`. They are measured in
   clock time since the SLA clock started, minus any paused time. When a
   target has these set, the older after-breach tiers are suppressed for it.
2. **Unpicked tickets.** A ticket nobody has picked up escalates to Tier 2
   after 30 minutes (P1), 45 minutes (P2), or 24 hours (P3 and P4).
3. **Near the deadline.** An unresolved ticket nearing its SLA deadline
   raises the at-risk and breached events.
4. **Manually.** `POST /api/v1/technician/tickets/<ticket_number>/escalate/`
   with `{"reason": "..."}`. Officers escalate to Tier 2, supervisors to
   Tier 3, and administrators choose with `"tier": 2 or 3`. The reason is
   required. Resolved and closed tickets are refused, and the same tier cannot
   be used twice in one episode. Manual escalations are separate events
   (`MANUAL_TIER2`, `MANUAL_TIER3`), so they never block the automatic ones.

Resolution targets use working time on the school calendar. Elapsed-time
escalation steps and the unpicked rule use clock time.

### Who sees the escalation queue

`GET /api/v1/technician/sla-escalations/` and its `acknowledge/` action:

- Department Supervisor: own campus and department, all tiers.
- Department Head: own department, every campus, Tier 3 only.
- Administrator: everything.
- Officers and other roles: refused.

Every new escalation event writes one audit entry and one in-app notification
per recipient. Notifications are in-app only for now; escalation emails are
not sent yet.

### Seeding the matrix

`python manage.py seed_escalation_matrix` creates or fills the matrix rows for
every department. It is idempotent and never overwrites a row that already has
any escalation field set, so values changed by an administrator are kept. It
runs on deploy (`build.sh` and `docker-compose.prod.yml`). The per-department
values live in `ismp/management/commands/seed_escalation_matrix.py`, which is
the source of truth. Thresholds are per department and priority, not per
subcategory.

### Escalation emails

Every recipient of an in-app escalation alert is also emailed
(`ismp/escalation_email.py`), in the same style as the public confirmation
email. The email shows the ticket number, title, priority, department,
campus, status, SLA deadline, why it escalated (or who escalated it and what
they wrote) and a button to the escalation queue. It never includes the report
description. Each person is emailed at most once per escalation
(`EscalationEmailLog`); a failed send is logged and never stops the
escalation. Automatic escalations send from the evaluator, manual ones in the
background after the escalation is saved.

Settings: `ISMP_ESCALATION_EMAILS` (default on), `ISMP_STAFF_ESCALATIONS_PATH`
(default `/sla-escalations`) and `ISMP_PUBLIC_URL`, which must be the real
frontend address in production or the links point to localhost. Mail also
needs the usual `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` and
`DEFAULT_FROM_EMAIL`; without `EMAIL_HOST` emails only print to the console.

### The evaluator

Escalations only fire while the evaluator runs:

```bash
python manage.py run_sla_evaluator --interval 60
```

In production this is the `sla-evaluator` service in
`docker-compose.prod.yml`. Without it no automatic escalation happens.

### Gastroenteritis rule

`ismp/outbreak.py`. When 3 or more Sickbay reports of vomiting, diarrhoea or
suspected food poisoning arrive for the same campus within 2 hours, the system
creates a P1 ticket under Kitchen & Catering, Food Safety & Hazards and a P1
ticket under Facilities Management, Water Quality Testing, and records an
`OutbreakAlert`. Reports count when their title is the dedicated Sickbay title
or, for free-text titles, contains a gastro keyword. After an alert, the same
campus is quiet for 24 hours. The rule runs after a report is saved and can
never stop a report from being saved.

### Priority changes in the catalogue

Crime Scene Management (Security) is P2 with "8 working hours". The seed
updates an existing P3 row to this once and leaves later manual edits alone
(`PRIORITY_CHANGES` in `seed_initial_configuration.py`).

## Completion certificates

A Service Completion Certificate is made only when a service ticket finishes:
its status becomes `RESOLVED` (the officer records how the work was done) or
`PROVIDED` (the service is handed over). Nothing else creates one. A ticket
that is cancelled, closed from any other status, or has no recorded work keeps
no certificate, and an incident never gets one. The rules are in
`ismp/certificates.py`, the endpoints in `ismp/certificate_api.py`, the PDF in
`ismp/certificate_pdf.py` and the email text in `ismp/certificate_email.py`.

### Signing order

1. `AWAITING_OFFICER`. The Campus Action Officer who did the work can still fix
   the work-done rows, then signs. A comment is optional here.
2. `AWAITING_SUPERVISOR`. The Department Supervisor signs with a comment
   (satisfactory, or needs follow-up, which returns the certificate to the
   officer). After this the certificate is `AWAITING_HEAD`.
3. `AWAITING_HEAD`. The Head of Department signs with a comment. This is the
   step that issues it: the status becomes `APPROVED`, the content hash is
   frozen onto the certificate and every signature, and the officer is told the
   PDF is ready. `APPROVED` is shown as "Issued" everywhere.

`CertificateSignature` holds one row per step, with the signer's name, the role
they really hold, their comment, the hash at the time they signed and
optionally a re-encoded signature image. `return_for_changes` clears every
signature so the certificate starts again at the officer.

A returned certificate is back with the officer, so it has to climb the order
again before the head can sign.

### Away people and backups

`UserProfile.is_away` (with an optional `away_until`) marks someone as away.
An away person is never asked to sign and is never allowed to. When the person
who owns a step is away, or the school has nobody in that role for the ticket's
department, the step goes to a backup:

* Supervisor away, or nobody holds the role for the department and campus: an
  Administrator signs that step, and the certificate records it as "on behalf
  of the Department Supervisor".
* Head of Department away: an Administrator signs that step too, "on behalf of
  the Head of Department".
* An Administrator who is away is skipped; the other Administrators are told
  instead, so a deputy can take it. Administrators are not tied to a campus or
  department, so any of them may stand in.

An Administrator may also stand in when the owner of the step is there, which
is handy on localhost. What is never allowed is one person signing two steps of
the same certificate, even when they are the only one left, so a certificate
with both the supervisor and the head away needs two different Administrators;
the second attempt is refused with a 403.

### Notifications

Every hand-over makes a `Notification` for the next person (and the email in
`ismp/certificate_email.py` when mail is configured): officer signs, so the
supervisor is told; the supervisor signs, so the head is told; the head signs,
so the officer is told the certificate is ready to download. A return for
changes notifies the officer, and a requester reopening an issued certificate
notifies the officer and whoever would review it next (the supervisor, or an
Administrator standing in). Emails are sent in the background and never fail
the request.

### Public link

An Administrator can switch a certificate's public link on
(`POST /api/v1/certificates/<number>/public/`). The link is
`ISMP_PUBLIC_URL` + `ISMP_PUBLIC_CERTIFICATE_PATH` + the token, and the
frontend serves it at `/verify/<token>`. Before the head signs there is nothing
to see: an unknown, switched-off or unapproved token all answer the same 404.
Staff download the issued PDF from `GET /api/v1/certificates/<number>/pdf/`,
which is a 409 until the certificate is approved.

### Try it on localhost

The demo command refuses to run unless this is a local machine, so it can never
plant accounts on a deployment. It needs `DEBUG` on and `ISMP_AUTH_ENFORCED`
off, which are both the defaults:

```bash
python manage.py migrate
python manage.py seed_certificate_demo --password "choose-one-8"
```

It creates six accounts, all in the same campus and department, and one
in-progress service request assigned to the officer:

| Sign in as | Role |
| --- | --- |
| `staff@certificate.demo.greenhill.invalid` | Staff, the person who asked |
| `officer@certificate.demo.greenhill.invalid` | Campus Action Officer |
| `supervisor@certificate.demo.greenhill.invalid` | Department Supervisor |
| `head@certificate.demo.greenhill.invalid` | Department Head |
| `administrator@certificate.demo.greenhill.invalid` | Administrator (stands in) |
| `deputy@certificate.demo.greenhill.invalid` | Administrator (the deputy) |

Pass `--campus` and `--department` to place them somewhere else; without them
the first campus and department are used, or created. Re-running the command
resets the accounts, their passwords and the ticket.

Then, with `python manage.py runserver` and `npm run dev` in `ismp-frontend`:

1. Sign in at `http://localhost:8000/admin/` as the officer. The session cookie
   is shared with `http://localhost:5173`, so the app now runs as that person.
2. Open the demo ticket under Requests. It is `In progress`, so there is no
   certificate panel yet.
3. Change the status to `Resolved`, writing how the work was done. The ticket
   page now shows the certificate panel at "Awaiting officer".
4. Sign as the officer (type a name), then sign out and sign in as the
   supervisor, then as the head, each time from the panel on the same ticket.
   The supervisor and the head must write a comment; the supervisor can also
   choose needs follow-up to send it back.
5. After the head signs, the certificate reads "Issued". Sign in as the officer
   again: there is a notification that it is ready and a "Download PDF" link on
   the certificate page.
6. To try a backup, mark the supervisor away in the admin (Users, then the
   profile's `is_away` and `away_until`), then sign that step as the
   administrator. Mark the administrator away as well to see the deputy sign.
7. To see the public page, sign in as an administrator and switch the public
   link on, then open the `public_url` from the certificate page at
   `http://localhost:5173/verify/<token>`.

Settings: `ISMP_CERTIFICATE_EMAILS` (default on), `ISMP_STAFF_CERTIFICATES_PATH`
(default `/certificates`), `ISMP_PUBLIC_CERTIFICATE_PATH` (default `/verify`),
`ISMP_PUBLIC_URL` and `PUBLIC_CERTIFICATE_RATE` (default `60/hour`).