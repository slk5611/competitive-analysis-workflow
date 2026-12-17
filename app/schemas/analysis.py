import ipaddress
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

Priority = Literal["pricing", "features", "positioning", "target_customers", "go_to_market", "strengths_weaknesses"]


def ensure_public_url(url: AnyHttpUrl | None) -> AnyHttpUrl | None:
    """Reject internal or private hosts (n8n checks again after DNS lookup)."""
    if url is None:
        return url
    host = (url.host or "").lower().strip("[]")
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")) or "." not in host and ":" not in host:
        raise ValueError("website must be a public internet address")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return url
    if not ip.is_global:
        raise ValueError("website must be a public internet address")
    return url


class CompanyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    website: AnyHttpUrl | None = None
    description: str | None = Field(default=None, max_length=2000)

    @field_validator("website")
    @classmethod
    def public_website(cls, v):
        return ensure_public_url(v)

    @model_validator(mode="after")
    def website_or_description(self):
        if not self.website and not (self.description and self.description.strip()):
            raise ValueError("provide a website or a short description of the company/product")
        return self


class CompetitorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    website: AnyHttpUrl

    @field_validator("website")
    @classmethod
    def public_website(cls, v):
        return ensure_public_url(v)


class AnalysisCreate(BaseModel):
    """Unknown fields such as `customer_id` are rejected; ownership comes from the token."""

    model_config = ConfigDict(extra="forbid")
    company: CompanyIn
    competitors: list[CompetitorIn] = Field(min_length=2, max_length=2)
    priorities: list[Priority] = Field(default_factory=list, max_length=6)
    recipient_email: EmailStr

    @field_validator("priorities")
    @classmethod
    def dedupe(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def distinct_companies(self):
        names = [self.company.name.strip().lower()] + [c.name.strip().lower() for c in self.competitors]
        if len(set(names)) != 3:
            raise ValueError("company and the two competitors must be different")
        return self


class WorkflowRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    attempt: int
    workflow_name: str
    n8n_execution_id: str | None
    status: str
    error_code: str | None
    error_message: str | None
    triggered_at: datetime
    finished_at: datetime | None


class EmailDeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    analysis_id: UUID
    status: str
    sender_email: str | None
    recipient_email: str
    subject: str
    provider: str
    provider_message_id: str | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    sent_at: datetime | None


class ErrorInfo(BaseModel):
    code: str
    message: str | None


class AnalysisOut(BaseModel):
    id: UUID
    status: Literal["queued", "running", "completed", "failed"]
    progress: str | None
    error: ErrorInfo | None
    company: dict[str, Any]
    competitors: list[dict[str, Any]]
    priorities: list[str]
    recipient_email: str
    report_available: bool
    report_url: str | None
    email_delivery_status: Literal["not_requested", "sending", "sent", "failed"]
    latest_workflow_run: WorkflowRunOut | None
    email_deliveries: list[EmailDeliveryOut]
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class AnalysisSummary(BaseModel):
    id: UUID
    status: str
    company_name: str
    competitor_names: list[str]
    email_delivery_status: str
    created_at: datetime


class SendEmailRequest(BaseModel):
    """Optional recipient override. The sender cannot be chosen."""

    model_config = ConfigDict(extra="forbid")
    recipient_email: EmailStr | None = None


class ReportOut(BaseModel):
    analysis_id: UUID
    report_id: UUID
    format: str
    created_at: datetime
    llm_provider: str | None
    llm_model: str | None
    report: dict[str, Any] | None = None
    markdown: str | None = None
