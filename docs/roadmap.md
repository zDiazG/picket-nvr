# Roadmap

## Contents

- [Component status](#component-status)
- [Before the first release](#before-the-first-release)
- [Planned](#planned)

What is built, how far each component is validated, and what is planned. Planned items are not
behavior; the guides describe only what is built.

## Component status

| Component | State |
| --- | --- |
| Contracts | Hub and storage documents at 0.9.0, vision at 0.3.0. 0.9.0 is not released. |
| Storage | Implemented and tested. Runs on a real host with one physical camera. |
| Hub | First usable build. Part of the contract answers `501`. Talks to one storage node. |
| Web | Built and served by the hub. Some pages are checked only against a mock hub. |
| Deploy tool | Storage, vision and hub roles, each with backup, restore, upgrade and rollback. Storage and hub have been installed on real hosts. The vision role runs on a real host for fallback recording; its upload to a storage node still needs a check there. |
| Vision | Capture, upload, spool and local fallback are implemented and tested. Motion detection writes activity windows, which no page shows yet. Object detection is not built. Not part of the hub and storage integration test. |

## Before the first release

- Meet the coverage target in a new 72-hour window after investigating recording interruptions.
- Restore real footage from an archive made by the running storage node. A drill using copied segments has passed.
- Verify timeline playback through the proxy, including seeks and playback across segment boundaries.
- A release bundle to install from, and a quick start that uses it.

The findings of the [2026-11 security review](reviews/security-review-2026-11.md) are resolved;
the review lists the resolutions and the code areas that still need a review.

## Planned

In the order they are expected:

1. Notifications with the page closed (Web Push), on phones, and through ntfy. Browser
   notifications while a page is open are built.
2. Motion and object detection in the vision node, events and review items, and scheduled
   capture.
3. Interface languages beyond English and Brazilian Portuguese. Both are built, and the choice
   is stored on the account.
4. Logs and metrics, node settings, groups, TOTP, the setup checklist, and node enrolment
   through the hub API.

The hub answers `501` for the routes of items not built yet.
