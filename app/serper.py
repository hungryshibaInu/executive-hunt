import asyncio
from dataclasses import dataclass
from typing import Literal, Optional
from urllib.parse import urlparse

import httpx

from app.config import get_settings

SERPER_BASE = "https://google.serper.dev"


@dataclass
class SearchResult:
    url: str
    title: str
    snippet: Optional[str]
    source: Optional[str]
    channel: Literal["search", "news", "image"]
    published_at: Optional[str]


class SerperClient:
    def __init__(self) -> None:
        self._settings = get_settings()

    async def _post(self, endpoint: str, body: dict) -> dict:
        headers = {
            "X-API-KEY": self._settings.serper_api_key,
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                f"{SERPER_BASE}/{endpoint}", headers=headers, json=body
            )
            response.raise_for_status()
            return response.json()

    def _build_body(self, query: str, country: str, language: str, page: int = 1) -> dict:
        body: dict = {
            "q": query,
            "gl": country,
            "hl": language,
            "num": 10,
            "page": page,
        }
        if self._settings.recency_filter:
            body["tbs"] = self._settings.recency_filter
        return body

    @staticmethod
    def _domain(url: str) -> Optional[str]:
        try:
            return urlparse(url).netloc.removeprefix("www.") or None
        except Exception:
            return None

    def _parse_organic(self, data: dict) -> list[SearchResult]:
        results = []
        for item in data.get("organic", []):
            url = item.get("link", "")
            if not url:
                continue
            results.append(SearchResult(
                url=url,
                title=item.get("title", ""),
                snippet=item.get("snippet"),
                source=item.get("source") or self._domain(url),
                channel="search",
                published_at=item.get("date"),
            ))
        return results

    def _parse_news(self, data: dict) -> list[SearchResult]:
        results = []
        for item in data.get("news", []):
            url = item.get("link", "")
            if not url:
                continue
            results.append(SearchResult(
                url=url,
                title=item.get("title", ""),
                snippet=item.get("snippet"),
                source=item.get("source") or self._domain(url),
                channel="news",
                published_at=item.get("date"),
            ))
        return results

    def _parse_images(self, data: dict) -> list[SearchResult]:
        results = []
        for item in data.get("images", []):
            url = item.get("link", "")
            if not url:
                continue
            results.append(SearchResult(
                url=url,
                title=item.get("title", ""),
                snippet=item.get("imageUrl"),
                source=item.get("source") or item.get("domain") or self._domain(url),
                channel="image",
                published_at=None,
            ))
        return results

    async def search(
        self,
        query: str,
        country: str,
        language: str,
        include_news: bool = True,
        include_images: bool = True,
        pages: Optional[int] = None,
    ) -> list[SearchResult]:
        s = self._settings
        n_pages = pages if pages is not None else s.pages_per_keyword

        # Build all coroutines: one per page (all tab) + optional image call
        page_coros = [
            self._post("search", self._build_body(query, country, language, page))
            for page in range(1, n_pages + 1)
        ]
        img_coro = (
            self._post("images", self._build_body(query, country, language))
            if include_images
            else None
        )

        if img_coro:
            all_responses = await asyncio.gather(*page_coros, img_coro, return_exceptions=True)
            search_responses = all_responses[:-1]
            img_response = all_responses[-1]
        else:
            search_responses = await asyncio.gather(*page_coros, return_exceptions=True)
            img_response = None

        results: list[SearchResult] = []
        for data in search_responses:
            if isinstance(data, BaseException):
                continue
            results.extend(self._parse_organic(data))
            if include_news:
                results.extend(self._parse_news(data))

        if img_response and not isinstance(img_response, BaseException):
            results.extend(self._parse_images(img_response))

        return results
