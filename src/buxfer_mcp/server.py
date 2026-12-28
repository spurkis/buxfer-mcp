"""Starts the Buxfer MCP server. The tools are in tools/, one module per kind of Buxfer data."""
import os
import sys

from . import credentials, tools, write_policy
from .app import logger, mcp
from .formatting import place
from .version import __version__

# Importing tools registers every tool with mcp.
__all__ = ["main", "mcp", "tools"]


def main():
    """Run the server on stdio (Claude Desktop starts it this way)."""
    logger.info(f"Buxfer MCP {__version__} starting")

    problem = write_policy.settings_problem()
    if problem:
        logger.error(problem)  # every tool call answers with it too (app.Server)

    if os.environ.get(credentials.OLD_TOKEN_ENV):
        logger.warning(f"{credentials.OLD_TOKEN_ENV} is set, but the server no longer uses an API token: "
                       "remove it from the app's config")
    if not credentials.get_session():
        logger.info("Not signed in to Buxfer's website: every tool needs sign_in first")

    try:
        mcp.run(transport="stdio")
    except Exception as e:
        logger.error(f"The server stopped: {place(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()
