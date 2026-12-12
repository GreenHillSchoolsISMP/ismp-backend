# Turning on placement-based authorization

The new authorization engine ships **off**. `ISMP_PLACEMENTS_ENABLED` defaults
to `False`, and while it is off every permission class returns `True` and every
caller reads `UserProfile.role`, `UserProfile.campus` and `UserProfile.department`
exactly as it did before. That is not a courtesy: it is the rollback.

Nothing in this document should be run because the code is finished. Run it when
the data is ready and somebody has agreed to watch the screens.

## What the flag changes

| With `ISMP_PLACEMENTS_ENABLED = False` | With `ISMP_PLACEMENTS_ENABLED = True` |
| --- | --- |
| `UserProfile.role` decides what a person may do | `RoleGrant` decides eligibility, `RolePlacement` decides where |
| `UserProfile.campus` / `.department` decide the queue | The live `UserContext` decides the queue |
| One role per person, one place | Several roles, several places, one active choice |
| `/api/v1/auth/context/` is inert | `GET`/`POST`/`DELETE` drive the role switcher |
| Audit entries record `actor_role` only | Audit entries also record the role code, scope and place |
| Escalation, certificate and transfer ladders read profiles | The ladders ask `role_holders_q`, i.e. who holds the role *now* |

Both worlds are implemented in the same modules, so flipping the flag is the
only difference — there is no second branch of code left to rot.

## Order of operations

1. **Apply the schema.** `python manage.py migrate ismp` brings the database to
   `0103_backfill_placements`, which is additive.
2. **Read the migration's report.** `0103` prints how many grants and placements
   it wrote and, more importantly, a *needs a person's decision* list: officers
   with no campus, officers whose campus/department pair is not recorded as an
   offering, roles with no department. Those accounts will have **no** placement
   and, once the flag is on, will see "your account is not set up yet".
3. **Fill the gaps on purpose.** Either through
   `POST /api/v1/admin/placements/` and `POST /api/v1/admin/offerings/`, or with
   `python manage.py set_profile_placement` for a single account. Never widen a
   scope to make a warning disappear: a department-wide placement for somebody
   who had one campus hands them every campus in the system.
4. **Check one account in a browser.** `GET /api/v1/auth/context/` should list
   the options that account really has, and `POST` should return a handle.
5. **Turn the flag on in a non-production environment first**, then run
   `python manage.py run_context_sweeper --once` and look at the log.
6. **Turn it on in production** by setting `ISMP_PLACEMENTS_ENABLED=True` in the
   environment. No code change, no deploy.

## The report you can run again

The migration prints its list once, on the day it runs. That is not enough: a
placement added from the admin screen, an account created last week, or a
campus/department pair recorded as an offering afterwards all change the answer.
So the same list is a command:

```
python manage.py placement_report              # full report
python manage.py placement_report --summary-only
python manage.py placement_report --strict     # exit 1 while gaps remain
```

It separates "no role grant" from "no placement", and among placements it names
the reason a scope could not be chosen: an Administrator needs the organisation,
a Department Head needs a department, a campus role needs a campus *and* a
recorded offering for that campus/department pair. It reads and never writes --
a placement chosen by a script is exactly the guess the engine refuses to make.
Running it with `--strict` in CI is how the gap list stops growing unnoticed.

## The header

`POST /api/v1/auth/context/` returns a `handle`. The browser sends it back in
`X-ISMP-Context` on every operational call (the header name comes from
`ISMP_CONTEXT_HEADER` if a deployment needs a different one). A handle is
issued exactly once and is never returned by `GET`.

* No context at all → `409` `context_required`
* No placement for the role → `409` `no_placement`
* Handle does not match the live row → `409` `context_superseded`

All three are 409s on purpose. They are not 401 (the person is signed in) and
not 403 (nobody has said they may not); the client shows a "choose what you are
working as", "your account is not set up", or "reload, you switched elsewhere"
screen respectively.

## What to watch for the first week

* `no_placement` responses grouped by account — the real to-do list.
* Tickets whose `department` or `campus` is empty. They are invisible to every
  campus-scoped placement by design (decision 19), so a gap here looks like a
  missing ticket, not an error.
* Auditors reading `TicketAuditEntry`: an Administrator acting with
  Head-equivalent capability is recorded as an Administrator, with its own
  `actor_scope`. That is deliberate and should not be "corrected".

## Rolling back

Set `ISMP_PLACEMENTS_ENABLED=False` and restart. The legacy columns were never
deleted, so the old answers resume immediately. Contexts already created stay in
the table, revoked or not, and are ignored while the flag is off.

The schema itself can be removed in a later release, after a full cycle has run
with the flag on. Until then `0102` and `0103` stay reversible: `0103` deletes
exactly the rows it created (matched on `source="MIGRATION"`).
