# Ticket audit log

Every change to an incident or service request is recorded as an immutable
audit entry. Administrators can read the log through a read-only API.

## What is recorded

Each entry stores: the ticket number, the action type, the changed field,
the value before and after, an optional reason, who acted (id, name and
role, copied at the time so the record survives later profile changes) and
the timestamp. System actions, such as SLA escalations and auto-close, have
no actor.

| Event | Action type |
|---|---|
| Ticket created | `TICKET_CREATED` (and `STATUS_HISTORY_STARTED`) |
| Status change, including resolve, close and reopen | `STATUS_CHANGED` |
| Priority or urgency change | `PRIORITY_CHANGED` |
| Self-assign, accept, reassign, auto-assign, return to queue | `SELF_ASSIGNED`, `ACCEPTED`, `REASSIGNED`, `AUTO_ASSIGNED`, `RETURNED_TO_QUEUE` |
| Transfer to another department or campus | `TRANSFERRED` |
| Field edited in the Django admin | `FIELD_EDITED` |
| Requisition raised, approved or rejected | `REQUISITION_RAISED`, `REQUISITION_APPROVED`, `REQUISITION_REJECTED` |
| SLA escalation recorded or acknowledged | `SLA_ESCALATED`, `SLA_ESCALATION_ACKNOWLEDGED` |
| Moved to the bin or restored | `TICKET_DELETED`, `TICKET_RESTORED` |
| Public message sent to the requester | `PUBLIC_MESSAGE_SENT` |
| Auto-closed, or confirmed or reopened by the requester | `AUTO_CLOSED` and the requester actions |

The complete list of action types actually in use is returned by
`GET /api/v1/audit-log/actions/`.

Entries of tickets in the bin are included on purpose, so deleting a ticket
cannot hide its history. Each row has a `ticket_deleted` flag.

### `GET /api/v1/audit-log/actors/`

The people who appear in the log, for an actor filter dropdown. One row per
person with `id`, `name` and `role`, taken from their most recent entry, so
deactivated users still appear. System events have no actor and are not
listed. Use `id` as the `actor` filter value on the list endpoint.

## API (Administrators only)

All endpoints are read-only. Other roles get 403.

### `GET /api/v1/audit-log/`

Newest first, 20 per page (`page`, `page_size` up to 100).

| Parameter | Meaning |
|---|---|
| `ticket` | Exact ticket number |
| `action` | One or more action types, comma separated |
| `actor` | User id of the actor |
| `date_from`, `date_to` | `YYYY-MM-DD`, inclusive, in the school time zone (Africa/Kampala) |
| `search` | Matches ticket number, action, actor name, field, old and new values and reason |

An invalid value returns 400 with a message per field.

### `GET /api/v1/audit-log/<id>/`

One entry, with the ticket title and current status added.

### `GET /api/v1/audit-log/actions/`

The action types present in the log, for a filter dropdown.

## Immutability

Entries can only be created, never changed or deleted:

1. **Application:** saving an existing entry, `delete()`, and queryset
   `update()`, `delete()` and `bulk_update()` all raise
   `ImmutableAuditEntryError`.
2. **Database (PostgreSQL):** a trigger rejects every UPDATE and DELETE on
   `ismp_ticketauditentry`, including raw SQL. It is installed by migration
   `0066`; on SQLite the migration does nothing.
3. **Users:** the actor link is `PROTECT`, so a user with audit history
   cannot be hard-deleted. Deactivate the account instead.

The trigger does not block `TRUNCATE`, because Django uses it to reset
tables between tests. In production, the application's database role should
not be granted `TRUNCATE` or `ALTER` on this table.

## Adding a new audited event

Call `ismp.audit.record_audit(kind, ticket, actor, action, field=...,
old_value=..., new_value=..., reason=...)` inside the same
`transaction.atomic()` block as the change. Actions are plain text, so a new
action type needs no migration. Add a constant to `TicketAuditEntry` and a
test.