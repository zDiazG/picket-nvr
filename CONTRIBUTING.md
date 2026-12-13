# Contributing

## Contents

- [Branches](#branches)
- [Commits](#commits)
- [Checks](#checks)
- [Docs](#docs)
- [Code from other projects](#code-from-other-projects)

## Branches

- `dev` is the integration branch. Branch from it and open pull requests against it.
- `main` holds promoted states. A promotion is its own pull request from `dev`.
- Name branches after the change: `feat/media-continuous`, `fix/helper-copy-out`, `docs/structure`.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/), one logical change each, with the
component as scope when there is one: `feat(web): ...`, `fix(deploy): ...`. The body says why.

## Checks

Run before opening a pull request:

```sh
tools/check
deploy/ci/check   # when deploy/ changed
```

A pull request needs the `delivery/check` status to pass before it merges.

## Docs

Update the doc that describes a behavior in the same pull request that changes it. The guides
describe only what is built; planned work goes in [docs/roadmap.md](docs/roadmap.md).

## Code from other projects

Code adapted from another project needs a record under [provenance/](provenance/) that names the
source, the commit and its license. Do not copy code without one.
