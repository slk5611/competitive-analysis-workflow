"""Render the report JSON to Markdown and HTML with Jinja2 templates."""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.models import Analysis
from app.schemas.report import ReportContent

_env = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent.parent / "templates"),
    autoescape=select_autoescape(enabled_extensions=("html",), default_for_string=False),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _context(analysis: Analysis, report: ReportContent) -> dict:
    sources = {s.id: s for s in report.sources}
    names = {
        "company": report.company_profile.name or analysis.company_name,
        "competitor_1": report.competitor_profiles[0].name,
        "competitor_2": report.competitor_profiles[1].name,
    }
    sw_by_entity = {sw.entity: sw for sw in report.strengths_weaknesses}
    return {
        "analysis": analysis,
        "r": report,
        "sources": sources,
        "names": names,
        "entities": ["company", "competitor_1", "competitor_2"],
        "sw_by_entity": sw_by_entity,
        "sources_by_entity": {
            key: [s for s in report.sources if s.entity == key] for key in ("company", "competitor_1", "competitor_2")
        },
    }


def _md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


_env.filters["mdcell"] = _md_cell


def render_markdown(analysis: Analysis, report: ReportContent) -> str:
    return _env.get_template("report.md.j2").render(**_context(analysis, report))


def render_html(analysis: Analysis, report: ReportContent) -> str:
    return _env.get_template("report.html").render(**_context(analysis, report))
