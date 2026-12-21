# Agent instructions

Read [the maintenance guide](docs/AGENTS.md) before changing this repository.

- Never reboot or shut down the host server or router, including as an acceptance test, recovery step, or installation prerequisite.
- Documentation work must not restart services, alter networking, disconnect devices, or issue physical-device commands.
- Preserve TLS verification, authentication, access control, existing data, and rollback capability. Do not exploit or work around device security protections.
- Work in a separate source checkout, not a live deployment directory. Preserve other people's changes and repository protections.
- This repository is public. Never copy private repository history, runtime configuration, credentials, certificates, real event payloads, personal identifiers, or databases into it.
- For documentation changes, validate changed links and the diff only. Do not run application code, network setup scripts, or hardware tests just to check Markdown.
- Report what was observed, changed, committed, and published separately. Documentation checks do not prove a live deployment or end-to-end hardware operation.

These instructions replace any older suggestion to reboot the server or router for validation.
