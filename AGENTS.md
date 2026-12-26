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

## Shared development and backups

- Maintainer work uses the designated SSH24 server as root. Read the account-level
  AGENTS.md and /devel/AGENTS.md for the SSH endpoint and global instructions.
  Keep the private address out of this public repository. Windows and WSL are
  SSH clients only. Keep sources, Git, worktrees, builds, tests and temporary
  development files under /devel on that server. Old paths in guides are historical.
- Use /opt only for deployed artifacts and live operation. Check the mount and
  physical path before any backup, dump or rollback archive. Use only
  /srv/backups/karingbee-local/ on the same server. Stop if unavailable.
- Build and test on SSH24, never through GitHub Actions. Stage only verified
  changes by name, update README for behavior changes, commit and push via
  the usual review process, then verify the remote SHA.

## UI stability

Unintended changes of position, size, focus or scroll position are regressions.
Keep containers and neighbors fixed during internal interactions. Use shared
protected components with separate drag handles, no drag from form contents,
working cancel, back and accessible primary actions. Contain scroll and fling
at both ends. Reserve space for changing content, loading and errors. Preserve
stable keys, focus and list state. Do not size lazy viewports from visible rows.
After a window, keyboard, orientation or font change the layout must settle.
For interactive geometry changes measure the real component in its scrolling
parent and modal, including both edges, repeated flings, state transitions,
small screens and large fonts. Include the regression in the release gate.
Do not mask jumps with looser tolerances, baseline changes or disabled gestures.
Report only scenarios and devices actually checked.
