# Contributing

## Contents

- [Branches](#branches)
- [Commits](#commits)
- [Tests and checks](#tests-and-checks)
- [Docs](#docs)
- [Code from other projects](#code-from-other-projects)

## Branches

- `dev` is the integration branch. Branch from it and open pull requests against it.
- `main` holds promoted states. A promotion is its own pull request from `dev`.
- Name branches after the change: `feat/media-continuous`, `fix/helper-copy-out`, `docs/structure`.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/), one logical change each, with the
component as scope when there is one: `feat(web): ...`, `fix(deploy): ...`. The body says why.

## Tests and checks

Tests live in the repository; release archives leave them out. Run the tests and checks for the
paths you changed before you open a pull request. [tests/README.md](tests/README.md) lists the
suites, the commands and how to run them under a memory cap.

## Docs

Update the doc that describes a behavior in the same pull request that changes it. The guides
describe only what is built; planned work goes in [docs/roadmap.md](docs/roadmap.md).

## Code from other projects

Do not copy code from other projects. Contributions are your own work, or code whose license
allows inclusion under AGPL-3.0-or-later, stated in the pull request.
