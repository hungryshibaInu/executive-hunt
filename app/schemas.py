from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict


class OrmBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ── Search ────────────────────────────────────────────────────────────────────

class SearchRequest(BaseModel):
    queries: list[str]
    country: Optional[str] = None
    language: Optional[str] = None
    include_news: bool = True
    include_images: bool = True
    pages: Optional[int] = None


class SearchResultOut(BaseModel):
    url: str
    title: str
    snippet: Optional[str] = None
    source: Optional[str] = None
    channel: str
    published: Optional[str] = None


class SearchResponse(BaseModel):
    results: list[SearchResultOut]


# ── Filter-new ────────────────────────────────────────────────────────────────

class FilterNewRequest(BaseModel):
    target: str
    urls: list[str]


class FilterNewResponse(BaseModel):
    new_urls: list[str]


# ── Commit ────────────────────────────────────────────────────────────────────

class VerifiedMentionIn(BaseModel):
    url: Optional[str] = None
    title: Optional[str] = None
    source: Optional[str] = None
    channel: str = "search"
    published: Optional[str] = None
    type: str = "unknown"
    confidence: Optional[float] = None
    matched_on: str = ""


class CommitRequest(BaseModel):
    target: str
    items: list[VerifiedMentionIn]


class CommitReportOut(BaseModel):
    committed: int
    skipped_duplicates: int
    invalid: int


# ── Mentions ──────────────────────────────────────────────────────────────────

class MentionOut(BaseModel):
    target: str
    url: str
    title: str
    source: Optional[str] = None
    channel: str
    published: Optional[str] = None
    type: str
    confidence: float
    matched_on: str
    found_at: datetime
