"""Executive reporting engine (`teammembench report`) emitting Markdown, static HTML, and JSON."""

from .builder import (
    TRACK_SUBCATEGORIES,
    build_comparison_report,
    render_html_report,
    render_markdown_report,
    write_report_bundle,
)

__all__ = [
    "TRACK_SUBCATEGORIES",
    "build_comparison_report",
    "render_html_report",
    "render_markdown_report",
    "write_report_bundle",
]
