# Documentation index

BUST-BASE is the product; Grace House International School is the current
deployment tenant.

This index covers the permanent documentation set for developing, operating,
maintaining, and deploying BUST-BASE. When sources disagree: **code > current
docs**; tests are evidence of intended behaviour, interpreted against current
requirements. Do not add one-off
plans, audits, implementation prompts, or investigation reports to this set.

## Project orientation

| Document | Purpose |
|---|---|
| [`../README.md`](../README.md) | Product overview, local quickstart, architecture summary, testing, and docs map. |
| [`../AGENTS.md`](../AGENTS.md) | Contributor and agent rules: tenancy, roles, fees, notifications, UI, testing, and commands. |

## Development and architecture

| Document | Purpose |
|---|---|
| [`CONTEXT.md`](CONTEXT.md) | Domain glossary, notification rules, multi-tenancy assumptions, and the Extra Lessons feature context. |

## Deployment

| Document | Purpose |
|---|---|
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | Production Docker/PostgreSQL runbook: CI/CD, backup/restore, credentials, monitoring. |
| [`LAN_DEPLOYMENT.md`](LAN_DEPLOYMENT.md) | Windows school-LAN deployment with Caddy, Waitress, and SQLite. `DEBUG=True` is LAN-only. |

## User and feature guides

| Document | Purpose |
|---|---|
| [`CSV_IMPORT.md`](CSV_IMPORT.md) | CSV import templates, preview/confirm flow, validation, and subject-session selection. |
| [`ASSIGNMENT_WORKSPACE.md`](ASSIGNMENT_WORKSPACE.md) | Administrator assignment management and the teacher class/subject workspace. |

## Maintenance rule

- Update a document when its feature or deployment behaviour changes.
- If a document no longer describes the product, revise or remove it; do not
  keep a historical archive in the repository.
- Update this index whenever the permanent documentation set changes.
