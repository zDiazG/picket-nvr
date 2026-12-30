# Third-party notices

Picket is licensed under AGPL-3.0-or-later. This inventory covers the Hub runtime lock, the
production npm dependency graph used by the Web build, the pinned go2rtc executable, and FFmpeg
as an external program. Package versions and license identifiers below come from installed wheel
metadata, npm package metadata, and the pinned artifact manifest.

## Hub Python runtime

Versions are pinned in [`apps/hub/requirements.lock`](apps/hub/requirements.lock). License
identifiers come from the wheel `METADATA` and included license files.

| Package | License |
| --- | --- |
| annotated-doc | MIT |
| annotated-types | MIT |
| anyio | MIT |
| argon2-cffi | MIT |
| argon2-cffi-bindings | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| click | BSD-3-Clause |
| fastapi | MIT |
| h11 | MIT |
| httpcore | BSD-3-Clause |
| httpx | BSD-3-Clause |
| idna | BSD-3-Clause |
| opentelemetry-api | Apache-2.0 |
| pycparser | BSD-3-Clause |
| pydantic | MIT |
| pydantic-core | MIT |
| starlette | BSD-3-Clause |
| typing-inspection | MIT |
| typing-extensions | PSF-2.0 |
| uvicorn | BSD-3-Clause |

## Web packages included in the production build

The list covers the production dependency graph in `apps/web/package-lock.json`; development-only
packages are not shipped in the browser build. License identifiers come from each installed
package's `package.json` metadata.

| Package | License |
| --- | --- |
| cookie | MIT |
| hls.js | Apache-2.0 |
| react | MIT |
| react-dom | MIT |
| react-router | MIT |
| react-router-dom | MIT |
| scheduler | MIT |
| set-cookie-parser | MIT |
| smol-toml | BSD-3-Clause |

## External programs

| Program | Version or source | License | Distribution |
| --- | --- | --- | --- |
| go2rtc | 1.9.15, pinned in [`manifest/artifacts.toml`](manifest/artifacts.toml) | MIT | The deploy tool downloads the amd64 executable and verifies its SHA-256. |
| FFmpeg and ffprobe | Supplied by the host distribution | Distribution package metadata and build options vary | Picket invokes these as external programs; it does not bundle them. Check the installed package's copyright notice and `ffmpeg -L` output. The Debian 13 package used for the install check reported GPL-2.0-or-later and `--enable-gpl`. |

## Compatibility review

The inventoried identifiers are permissive licenses, except for `certifi` under MPL-2.0. The
MPL-2.0 package is distributed unmodified; its file-level terms and notice requirements remain
in force. Its compatibility in the combined AGPL-3.0-or-later distribution has not been confirmed
as a legal conclusion. FFmpeg's license depends on the host package build and is not determined
by this source tree; the Debian 13 package observed above is separate from Picket's source and
release archive. Review those notices for each redistributed binary or package set.
