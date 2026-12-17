"""Report schema returned by the LLM.

Claims and comparison cells are sourced facts and must cite source ids.
Insights and recommendations are interpretation. `enforce_grounding()` checks
every citation against the collected sources.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EntityKey = Literal["company", "competitor_1", "competitor_2"]
UNAVAILABLE_TEXT = "Not publicly available / not verified"


class _Loose(BaseModel):
    # Ignore extra keys the model may add.
    model_config = ConfigDict(extra="ignore")


class Source(_Loose):
    id: str = Field(pattern=r"^S\d+$")
    entity: EntityKey
    url: str
    title: str | None = None
    page_type: str | None = None
    fetched_at: str | None = None


class Claim(_Loose):
    text: str
    source_ids: list[str] = Field(default_factory=list)
    verification: Literal["verified", "unverified"] = "verified"


class Insight(_Loose):
    text: str
    supporting_source_ids: list[str] = Field(default_factory=list)


class ComparisonCell(_Loose):
    value: str
    status: Literal["verified", "unavailable", "unverified"] = "verified"
    source_ids: list[str] = Field(default_factory=list)


class ComparisonRow(_Loose):
    dimension: str
    company: ComparisonCell
    competitor_1: ComparisonCell
    competitor_2: ComparisonCell
    takeaway: str | None = None  # interpretation


class Profile(_Loose):
    entity: EntityKey
    name: str
    website: str | None = None
    overview: str  # interpretation: short narrative summary
    key_facts: list[Claim] = Field(default_factory=list)


class StrengthsWeaknesses(_Loose):
    entity: EntityKey
    strengths: list[Insight] = Field(default_factory=list)
    weaknesses: list[Insight] = Field(default_factory=list)


class Recommendation(_Loose):
    priority: int = Field(ge=1)
    title: str
    rationale: str
    actions: list[str] = Field(default_factory=list)
    impact: Literal["high", "medium", "low"] = "medium"
    effort: Literal["high", "medium", "low"] = "medium"
    supporting_source_ids: list[str] = Field(default_factory=list)


class ReportMeta(_Loose):
    generated_at: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    workflow_execution_id: str | None = None


class ReportContent(_Loose):
    executive_summary: str
    company_profile: Profile
    competitor_profiles: list[Profile] = Field(min_length=2, max_length=2)
    comparison_table: list[ComparisonRow] = Field(min_length=1)
    similarities: list[Insight] = Field(default_factory=list)
    key_differentiators: list[Insight] = Field(default_factory=list)
    strengths_weaknesses: list[StrengthsWeaknesses] = Field(default_factory=list)
    market_gaps: list[Insight] = Field(default_factory=list)
    opportunities: list[Insight] = Field(default_factory=list)
    threats: list[Insight] = Field(default_factory=list)
    recommendations: list[Recommendation] = Field(min_length=1)
    sources: list[Source] = Field(min_length=1)
    limitations: list[str] = Field(default_factory=list)
    meta: ReportMeta = Field(default_factory=ReportMeta)


def enforce_grounding(report: ReportContent) -> tuple[ReportContent, list[str]]:
    """Drop unknown citations and mark unsupported facts as unverified.

    Returns the report and notes on what changed (also added to `limitations`)."""
    known = {s.id for s in report.sources}
    notes: list[str] = []
    downgraded = 0
    dropped_refs = 0

    def clean(ids: list[str]) -> list[str]:
        nonlocal dropped_refs
        kept = [i for i in dict.fromkeys(ids) if i in known]
        dropped_refs += len(set(ids)) - len(kept)
        return kept

    for profile in [report.company_profile, *report.competitor_profiles]:
        for claim in profile.key_facts:
            claim.source_ids = clean(claim.source_ids)
            if not claim.source_ids and claim.verification == "verified":
                claim.verification = "unverified"
                downgraded += 1

    for row in report.comparison_table:
        for cell in (row.company, row.competitor_1, row.competitor_2):
            cell.source_ids = clean(cell.source_ids)
            if cell.status == "unavailable":
                cell.value = cell.value or UNAVAILABLE_TEXT
                cell.source_ids = []
            elif cell.status == "verified" and not cell.source_ids:
                cell.status = "unverified"
                downgraded += 1

    insight_lists = [
        report.similarities,
        report.key_differentiators,
        report.market_gaps,
        report.opportunities,
        report.threats,
        *[sw.strengths for sw in report.strengths_weaknesses],
        *[sw.weaknesses for sw in report.strengths_weaknesses],
    ]
    for insights in insight_lists:
        for ins in insights:
            ins.supporting_source_ids = clean(ins.supporting_source_ids)
    for rec in report.recommendations:
        rec.supporting_source_ids = clean(rec.supporting_source_ids)
    report.recommendations.sort(key=lambda r: r.priority)

    if downgraded:
        notes.append(
            f"{downgraded} factual statement(s) had no valid supporting source and are marked 'unverified'."
        )
    if dropped_refs:
        notes.append(f"{dropped_refs} citation(s) to unknown source ids were removed.")
    report.limitations.extend(n for n in notes if n not in report.limitations)
    return report, notes
