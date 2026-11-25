"""Entry point: `python -m mao_mcp` (stdio MCP server)."""

import logging
import sys

from mao_mcp.config import ConfigError, Settings
from mao_mcp.server import build_server


def main() -> None:
    # stdout is the MCP channel; logs go to stderr.
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    try:
        settings = Settings.from_env()
    except ConfigError as e:
        print(f"mao_mcp: {e}", file=sys.stderr)
        sys.exit(2)
    server, core = build_server(settings)
    try:
        server.run()  # stdio
    finally:
        core.close()


if __name__ == "__main__":
    main()
