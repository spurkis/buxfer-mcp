"""The MCP server object, its logger and the tool annotations shared by every tool module."""
import logging
import os
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import Icon, ToolAnnotations

from .version import __version__

# Configure logging to stderr
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    stream=sys.stderr
)
logger = logging.getLogger("buxfer-server")

# Initialize MCP server - NO PROMPT PARAMETER!
def server_icons():
    """The server's icon (assets/), as data URIs: an SVG, and a PNG for apps that don't draw SVG."""
    import base64
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "assets")
    icons = []
    for name, mime, sizes in (("icon.svg", "image/svg+xml", ["any"]), ("icon.png", "image/png", ["128x128"])):
        try:
            with open(os.path.join(here, name), "rb") as f:
                data = base64.b64encode(f.read()).decode()
        except OSError:
            continue
        icons.append(Icon(src=f"data:{mime};base64,{data}", mime_type=mime, sizes=sizes))
    return icons or None

mcp = MCPServer(
    "buxfer",
    icons=server_icons(),
    title="Buxfer",
    description="Read and update your Buxfer accounts, transactions, tags, budgets, rules and repeats.",
    website_url="https://github.com/spurkis/buxfer-mcp",
    version=__version__,
)

# Reads never change Buxfer, so apps can run them without asking.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

# Signs in: changes only the local keyring, never Buxfer data.
SIGN_IN = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
