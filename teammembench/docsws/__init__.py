"""Simulated docs workspace (TeamMemBench v2, setup S3 and the document-collaboration track)."""

from teammembench.docsws.core import Conflict, DocsError, Forbidden, NotFound, Workspace
from teammembench.docsws.tools import DOCS_TOOL_NAMES, DOCS_TOOLS, dispatch

__all__ = ["Conflict", "DocsError", "Forbidden", "NotFound", "Workspace", "DOCS_TOOLS", "DOCS_TOOL_NAMES", "dispatch"]
