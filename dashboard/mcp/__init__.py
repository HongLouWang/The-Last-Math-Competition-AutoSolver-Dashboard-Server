"""Stateless Streamable HTTP MCP server embedded in TLMC AutoSolver Dashboard Server."""

from __future__ import annotations

from dashboard.mcp.views import mcp_endpoint

__all__ = ["mcp_endpoint"]
