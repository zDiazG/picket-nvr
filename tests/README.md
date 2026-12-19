# Tests and checks

This directory holds the integration suite and this guide. Each component keeps its own unit
tests and check next to its code. Release archives leave every test, check and automation path
out (see [Release archives](#release-archives)).

## Where the tests are

| Scope | Location | Runs |
| --- | --- | --- |
| Hub | `apps/hub/tests/` | pytest, through `apps/hub/ci/check` |
| Web | `apps/web/src/**/*.test.ts(x)`, `apps/web/src/test/` | Vitest, through `apps/web/ci/check` |
| Browser QA | `apps/web/qa/` | outside the component check |
| Storage | `services/storage/tests/` | unittest, through `services/storage/ci/check` |
| Vision | `services/vision/tests/` | unittest, through `services/vision/ci/check` |
| Contracts | `contracts/tests/`, `contracts/fixtures/` | unittest and the contract checker, through `contracts/ci/check` |
| Deploy tool | `deploy/tests/` | unittest, through `deploy/ci/check` |
| Maintainer tools | `tools/tests/`, `tools/drills/tests/`, `tools/release/tests/` | unittest, through `tools/check` |
| Storage and hub together | `tests/integration/` | unittest, through `tests/integration/ci/check` |

## Running the checks

Each component has an executable `ci/check` that installs what it needs and runs its suite.
Run them from a clone of the repository.

```sh
tools/check                       # every component's ci/check, the maintainer suites, the archive check
deploy/ci/check                   # the deploy tool alone
tools/ci/release-archive-check    # what a release archive contains (see below)
```

`tools/check` checks the committed HEAD for the archive step; commit before running it.

Requirements: Python 3.11+, Node.js 22+ with npm, FFmpeg with ffprobe and openssl for the
storage, vision and integration suites, and shellcheck for the deploy check.

A pull request needs the `delivery/check` status to pass before it merges.

### Memory cap

Some suites start FFmpeg and recorders. On a systemd host, run a check under a memory limit so a
leak stops the check instead of the desktop session:

```sh
systemd-run --user --wait --pipe -p MemoryMax=4G sh services/storage/ci/check
```

Any other memory limit (a container, `ulimit -v`) works the same way.

## Release archives

A release archive is `git archive` of a commit. The `export-ignore` rules in
[`.gitattributes`](../.gitattributes) remove the paths below from it. Nothing at build, install or
runtime reads them.

| Paths | Why they are development-only |
| --- | --- |
| `tests/`, every `tests/` directory | test suites |
| `ci/`, every `ci/` directory | component checks, and the browser sweep that runs against the mock hub |
| `apps/web/qa/` | browser QA |
| `*.test.ts`, `*.test.tsx`, `apps/web/src/test/` | Vitest files. The build type-checks the files under `src` that exist and imports none of them |
| `apps/web/scripts/` | mock media for mock mode, and client generation from the contract |
| `tools/check`, `tools/ci/` | the check runner and this archive check |
| `tools/release/` | the release bundler, a maintainer tool |
| `tools/brand/` | the icon generator; its output stays under `apps/web/public/brand/` |
| `tools/drills/soak.py` | a soak drill that runs the integration suite |
| `apps/hub/requirements-dev.lock`, `contracts/requirements-check.txt` | locks of the check environments; the runtime locks stay |
| `contracts/tools/check_contracts.py` | the contract checker |

Kept on purpose: `contracts/fixtures/` (the conformance data a contract implementer uses),
`contracts/schemas/` and `contracts/openapi/` (the released contract), `apps/web/mock/` (the build
imports `mock/plugin.ts` from `vite.config.ts`), `apps/web/eslint.config.js` (the build type-checks
it), and `tools/drills/` apart from `soak.py` (operator drills).

`tools/ci/release-archive-check` checks an archive of a commit (`HEAD` by default):

1. no archived path matches an `export-ignore` rule, and no `tests`, `ci` or `qa` directory and no
   test-named file is archived;
2. the runtime paths are present: the deploy tool, its helper, the packages, the lock files, the
   web entry point and the contract;
3. the storage example descriptor parses with `release_source` at the archive's `services/storage`,
   the layout the deploy tool copies from (`src/<package>`);
4. with `--web`, `npm ci` and `npm run build` succeed on the archive's `apps/web`. This needs
   network access and takes minutes.

Nothing is installed, and no host is touched. The archive is extracted into a temporary directory
that is removed at the end.

## Adding a test

Put it in the component's `tests/` directory and use the component's existing style. A test must
exercise the real success and failure paths with assertions that would fail on a regression.
Mock only what is outside the component. Keep fixtures that only tests read inside a `tests/`
directory, so the archive leaves them out.
