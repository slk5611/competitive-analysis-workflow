from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class CallbackError(BaseModel):
    code: str = "WORKFLOW_ERROR"
    message: str = "The workflow reported an error"
    node: str | None = None


class N8nCallback(BaseModel):
    """Signed callback body sent by n8n."""

    model_config = ConfigDict(extra="ignore")
    analysis_id: UUID
    run_id: UUID
    event: Literal["running", "progress", "completed", "failed"]
    execution_id: str | None = None
    progress: str | None = None
    error: CallbackError | None = None
    report: dict[str, Any] | None = None
    llm: dict[str, Any] | None = None
