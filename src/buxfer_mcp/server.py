"""
Simple Buxfer MCP Server - Manage your Buxfer transactions and accounts

The tools are in tools/, one module per kind of Buxfer data; this module starts the server.
"""
import sys

from . import credentials, tools, write_policy
from .app import logger, mcp
from .formatting import place
from .version import __version__

# Importing tools registers every tool with mcp.
__all__ = ["main", "mcp", "tools"]


# === SERVER STARTUP ===
def main():
    """Run the server on stdio (Claude Desktop starts it this way)."""
    logger.info(f"Starting Buxfer MCP server {__version__}...")
    
    problem = write_policy.settings_problem()
    if problem:
        logger.error(problem)  # every tool call answers with it too (app.Server)
    
    credentials.migrate_token_from_env()
    if not credentials.get_token():
        logger.info("No Buxfer API token - every tool needs the website session (reads have no fallback)")
    if not credentials.get_session():
        logger.info("No Buxfer website session - reads fall back to the public API; writes need sign_in")
    
    try:
        mcp.run(transport='stdio')
    except Exception as e:
        logger.error(f"Server error: {place(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()
