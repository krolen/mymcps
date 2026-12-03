from pydantic import BaseModel, Field, AliasChoices
from typing import Optional, List, Any


class CrawlResult(BaseModel):
    url: str
    content: str
    success: bool
    error: Optional[str] = None
    status_code: int | None = Field(
        default=None, description="HTTP status from browser navigation, after redirects when available."
    )
    final_url: str | None = Field(
        default=None, description="URL where the browser landed, when available. The url field is the requested URL."
    )


class CrawlResponse(BaseModel):
    results: List[CrawlResult]


class RequestStatus(BaseModel):
    id: str
    url: str
    status: str = "active"
    start_time: float | str | None = None
    duration: Optional[float] = Field(default=None, validation_alias=AliasChoices("duration", "elapsed"))
    config_sig: Optional[str] = None


class BrowserStatus(BaseModel):
    sig: str
    type: str
    age_seconds: int
    last_used_seconds: int
    memory_mb: int
    hits: int
    killable: bool

class BrowserSummary(BaseModel):
    total_count: int
    total_memory_mb: int
    reuse_rate_percent: float

class MonitorResponse(BaseModel):
    browsers: List[BrowserStatus]
    summary: BrowserSummary
