"""Tests start with every tool on. The service itself defaults to ``core``."""

import os

os.environ.setdefault("MEASURE_MCP_TOOL_GROUPS", "all")
