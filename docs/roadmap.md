# Roadmap

What is built, how far each component is validated, and what is planned. Planned items are not
behavior; the guides describe only what is built.

## Component status

| Component | State |
| --- | --- |
| Contracts | Hub and storage documents at 0.9.0, vision at 0.3.0. 0.9.0 is not released. |
| Storage | Implemented and tested. Runs on a real host with one physical camera. |
| Hub | First usable build. Part of the contract answers `501`. Talks to one storage node. |
| Web | Built and served by the hub. Some pages are checked only against a mock hub. |
| Deploy tool | Storage, vision and hub roles. Vision and hub are tested on a fake host only. Their upgrade and rollback refuse until they have a backup command. |
| Vision | Capture, upload, spool and local fallback are implemented and tested. Detection is not built. Not part of the hub and storage integration test. |

## Before the first release

- A 72-hour coverage run and a restore drill on real footage.
- A backup command for the vision and hub roles, so that their upgrade and rollback work on a
  host that already has state.
- A release bundle to install from, and a quick start that uses it.

The findings of the [2026-11 security review](reviews/security-review-2026-11.md) are resolved;
the review lists how each one was closed.

## Planned

In the order they are expected:

1. Notifications with the page closed (Web Push), on phones, and through ntfy. Browser
   notifications while a page is open are built.
2. Motion and object detection in the vision node, events and review items, and scheduled
   capture.
3. Interface languages beyond English and Brazilian Portuguese coverage of every screen, with
   the language stored on the account.
4. Logs and metrics, node settings, range exports (including 24/7 recording), groups, TOTP, the
   setup checklist, and node enrolment through the hub API.

The hub answers `501` for the routes of items not built yet.
