import asyncio
import hashlib
import json
import logging
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Query

from app.auth import require_agent
from app.config import get_settings
from app.schemas import (
    CommitReportOut,
    CommitRequest,
    FilterNewRequest,
    FilterNewResponse,
    MentionOut,
    SearchRequest,
    SearchResponse,
    SearchResultOut,
)
from app.serper import SerperClient
from app.store import VerifiedMention, get_store

logger = logging.getLogger(__name__)

router = APIRouter(
    tags=["Agent Tools"],
    dependencies=[Depends(require_agent)],
)


def _query_hash(query: str, country: str, language: str, include_news: bool, pages: int) -> str:
    key = json.dumps(
        {"q": query, "c": country, "l": language, "n": include_news, "p": pages},
        sort_keys=True,
    )
    return hashlib.sha256(key.encode()).hexdigest()


@router.post(
    "/search",
    response_model=SearchResponse,
    operation_id="search_mentions",
    summary="Search the web/news for mentions matching one or more queries. Returns raw results — the agent must verify which results truly belong to the target before committing.",
)
async def search_mentions(body: SearchRequest, store=Depends(get_store)) -> SearchResponse:
    settings = get_settings()
    country = body.country or settings.default_country
    language = body.language or settings.default_language
    pages = body.pages or settings.pages_per_keyword

    client = SerperClient()

    queries = body.queries

    async def _fetch_one(query: str):
        qhash = _query_hash(query, country, language, body.include_news, pages)
        if settings.cache_enabled:
            cached = store.get_cached_search(qhash)
            if cached is not None:
                return cached
        try:
            results = await client.search(
                query=query,
                country=country,
                language=language,
                include_news=body.include_news,
                include_images=body.include_images,
                pages=pages,
            )
        except Exception:
            logger.exception("Serper search failed for query: %s", query)
            return []
        if settings.cache_enabled:
            store.cache_search(qhash, results, settings.cache_ttl_seconds)
        return results

    batches = await asyncio.gather(*[_fetch_one(q) for q in queries])
    all_results = [r for batch in batches for r in batch]

    return SearchResponse(
        results=[
            SearchResultOut(
                url=r.url,
                title=r.title,
                snippet=r.snippet,
                source=r.source,
                channel=r.channel,
                published=r.published_at,
            )
            for r in all_results
        ]
    )


@router.post(
    "/mentions/filter-new",
    response_model=FilterNewResponse,
    operation_id="filter_new_mentions",
    summary="Return only URLs not yet stored for the given target. Use this before committing to know which results are actually new.",
)
def filter_new_mentions(body: FilterNewRequest, store=Depends(get_store)) -> FilterNewResponse:
    return FilterNewResponse(new_urls=store.filter_new(body.target, body.urls))


@router.post(
    "/mentions/commit",
    response_model=CommitReportOut,
    operation_id="commit_mentions",
    summary=(
        "Persist verified mentions for a target. "
        "Call ONLY with mentions you have already verified belong to the target. "
        "Items missing url, title, or confidence are rejected and counted as invalid. "
        "Duplicate URLs are skipped (idempotent). "
        "Server always sets found_at and expires_at — any client-supplied values are ignored."
    ),
)
def commit_mentions(body: CommitRequest, store=Depends(get_store)) -> CommitReportOut:
    items = [
        VerifiedMention(
            url=item.url or "",
            title=item.title or "",
            source=item.source,
            channel=item.channel,
            published=item.published,
            type=item.type,
            confidence=item.confidence,  # type: ignore[arg-type]
            matched_on=item.matched_on,
        )
        for item in body.items
    ]
    report = store.commit(body.target, items)
    # Extension point: sentiment analysis pipeline after commit
    return CommitReportOut(
        committed=report.committed,
        skipped_duplicates=report.skipped_duplicates,
        invalid=report.invalid,
    )


@router.get(
    "/mentions",
    response_model=list[MentionOut],
    operation_id="list_mentions",
    summary="List stored (non-expired) mentions for a target, newest first.",
)
def list_mentions(
    target: str,
    since: Annotated[Optional[datetime], Query()] = None,
    limit: Annotated[int, Query(le=200)] = 50,
    store=Depends(get_store),
) -> list[MentionOut]:
    items = store.list_mentions(target, since, limit)
    return [
        MentionOut(
            target=m.target,
            url=m.url,
            title=m.title,
            source=m.source,
            channel=m.channel,
            published=m.published,
            type=m.type,
            confidence=m.confidence,
            matched_on=m.matched_on,
            found_at=m.found_at,
        )
        for m in items
    ]
