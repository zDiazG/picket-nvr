"""Run the hub: python -m watchpost_hub --config hub.toml"""

from __future__ import annotations

import argparse
import logging
import sys

import uvicorn

from .app import create_app
from .config import ConfigError, load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="watchpost_hub", description=__doc__)
    parser.add_argument("--config", required=True, help="path of hub.toml")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        config = load(args.config)
    except ConfigError as exc:
        print(f"watchpost_hub: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(config), host=config.listen_host, port=config.listen_port,
                proxy_headers=False, server_header=False, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
