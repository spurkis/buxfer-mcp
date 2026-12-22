#!/usr/bin/env python3
"""Start the Buxfer MCP server on stdio.

The code is in src/buxfer_mcp/. This file stays at the repo root so Claude
Desktop configs that run buxfer_server.py by path keep working without
installing the package.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from buxfer_mcp.server import main  # noqa: E402

if __name__ == "__main__":
    main()
