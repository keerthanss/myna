"""Start the hosted server: ``python -m server``."""

from __future__ import annotations

import argparse
import sys

from .app import serve, serve_lan
from .config import load_config


def build_parser(default_host: str, default_port: int) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m server",
        description="Run the hosted Myna server (FastAPI on uvicorn).",
    )
    parser.add_argument(
        "--host",
        default=default_host,
        help=f"interface to bind (default: {default_host})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"port to listen on (default: {default_port})",
    )
    parser.add_argument(
        "--lan",
        action="store_true",
        help="also serve HTTPS on all interfaces, for phones on the network",
    )
    parser.add_argument(
        "--lan-port",
        type=int,
        default=8443,
        help="HTTPS port for --lan (default: 8443)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    config = load_config()
    args = build_parser(config.host, config.port).parse_args(argv)
    if not 0 < args.port < 65536:
        print("server: --port must be between 1 and 65535", file=sys.stderr)
        return 2
    if not 0 < args.lan_port < 65536:
        print("server: --lan-port must be between 1 and 65535", file=sys.stderr)
        return 2
    if args.lan:
        serve_lan(config.with_bind(args.host, args.port), args.lan_port)
    else:
        serve(config.with_bind(args.host, args.port))
    return 0


if __name__ == "__main__":
    sys.exit(main())
