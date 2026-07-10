"""
ResultStore — swappable persistence layer.

Backends selected by STORE_BACKEND env var:
  "firestore"  — Firebase Firestore (production default)
  "memory"     — in-process dict (tests, local dev without GCP)
"""
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from typing import Optional, Protocol, Union
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from app.serper import SearchResult

# ── URL utilities ─────────────────────────────────────────────────────────────

_TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "ref", "source", "mc_cid", "mc_eid", "_ga",
})


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    qs = {k: v for k, v in parse_qs(parsed.query).items() if k.lower() not in _TRACKING_PARAMS}
    clean = parsed._replace(fragment="", query=urlencode({k: v[0] for k, v in qs.items()}))
    return urlunparse(clean)


def _doc_id(target: str, url: str) -> str:
    return hashlib.sha256(f"{target}|{url}".encode()).hexdigest()


# ── Domain types ──────────────────────────────────────────────────────────────

@dataclass
class VerifiedMention:
    url: str
    title: str
    channel: str
    type: str
    confidence: float
    matched_on: str
    source: Optional[str] = None
    published: Optional[str] = None


@dataclass
class CommitReport:
    committed: int
    skipped_duplicates: int
    invalid: int


@dataclass
class StoredMention:
    target: str
    url: str
    title: str
    channel: str
    type: str
    confidence: float
    matched_on: str
    found_at: datetime
    source: Optional[str] = None
    published: Optional[str] = None


# ── Protocol ──────────────────────────────────────────────────────────────────

class ResultStore(Protocol):
    def filter_new(self, target: str, urls: list[str]) -> list[str]: ...
    def commit(self, target: str, items: list[VerifiedMention]) -> CommitReport: ...
    def get_cached_search(self, query_hash: str) -> Optional[list[SearchResult]]: ...
    def cache_search(self, query_hash: str, results: list[SearchResult], ttl_seconds: int) -> None: ...
    def list_mentions(self, target: str, since: Optional[datetime], limit: int) -> list[StoredMention]: ...


# ── In-memory adapter (tests / local dev) ─────────────────────────────────────

@dataclass
class _CacheEntry:
    results: list[SearchResult]
    expires_at: float


class InMemoryResultStore:
    def __init__(self) -> None:
        self._mentions: dict[str, dict] = {}
        self._cache: dict[str, _CacheEntry] = {}

    def filter_new(self, target: str, urls: list[str]) -> list[str]:
        return [u for u in urls if _doc_id(target, _normalize_url(u)) not in self._mentions]

    def commit(self, target: str, items: list[VerifiedMention]) -> CommitReport:
        from app.config import get_settings
        ttl = get_settings().result_ttl_seconds
        now = datetime.now(timezone.utc)
        committed = skipped = invalid = 0

        for item in items:
            if not item.url or not item.title or item.confidence is None:
                invalid += 1
                continue
            url = _normalize_url(item.url)
            doc_id = _doc_id(target, url)
            if doc_id in self._mentions:
                skipped += 1
            else:
                self._mentions[doc_id] = {
                    "target": target,
                    "url": url,
                    "title": item.title,
                    "source": item.source,
                    "channel": item.channel,
                    "published": item.published,
                    "type": item.type,
                    "confidence": item.confidence,
                    "matched_on": item.matched_on,
                    "found_at": now,
                    "expires_at": now.timestamp() + ttl,
                }
                committed += 1

        return CommitReport(committed=committed, skipped_duplicates=skipped, invalid=invalid)

    def get_cached_search(self, query_hash: str) -> Optional[list[SearchResult]]:
        entry = self._cache.get(query_hash)
        if entry is None or time.time() > entry.expires_at:
            return None
        return entry.results

    def cache_search(self, query_hash: str, results: list[SearchResult], ttl_seconds: int) -> None:
        self._cache[query_hash] = _CacheEntry(results=results, expires_at=time.time() + ttl_seconds)

    def list_mentions(self, target: str, since: Optional[datetime], limit: int) -> list[StoredMention]:
        now = time.time()
        items = []
        for doc in self._mentions.values():
            if doc["target"] != target:
                continue
            if doc.get("expires_at", float("inf")) <= now:
                continue
            found_at: datetime = doc["found_at"]
            if since and found_at < since:
                continue
            items.append(StoredMention(
                target=doc["target"],
                url=doc["url"],
                title=doc["title"],
                channel=doc["channel"],
                type=doc["type"],
                confidence=doc["confidence"],
                matched_on=doc["matched_on"],
                found_at=found_at,
                source=doc.get("source"),
                published=doc.get("published"),
            ))
        items.sort(key=lambda m: m.found_at, reverse=True)
        return items[:limit]


# ── Firestore adapter (production) ────────────────────────────────────────────

class FirestoreResultStore:
    """
    Uses Firebase Admin SDK. Credentials via GOOGLE_APPLICATION_CREDENTIALS env var.

    Collection layout:
      mentions/{sha256(target|url)}   — verified mentions; TTL field: expires_at
      search_cache/{query_hash}       — cached Serper results; TTL field: expires_at

    IMPORTANT: Enable a Firestore TTL policy on the `expires_at` field in the GCP
    console so expired documents are automatically purged (code sets the field;
    Firestore does the deletion).
    """

    def __init__(self) -> None:
        # All Firebase imports are lazy so tests with STORE_BACKEND=memory never touch the SDK
        from firebase_admin import firestore
        db = firestore.client()
        self._mentions = db.collection("mentions")
        self._cache_col = db.collection("search_cache")

    def filter_new(self, target: str, urls: list[str]) -> list[str]:
        result = []
        for url in urls:
            doc_id = _doc_id(target, _normalize_url(url))
            if not self._mentions.document(doc_id).get().exists:
                result.append(url)
        return result

    def commit(self, target: str, items: list[VerifiedMention]) -> CommitReport:
        from firebase_admin import firestore as fs
        from app.config import get_settings
        ttl = get_settings().result_ttl_seconds
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl)
        committed = skipped = invalid = 0

        for item in items:
            if not item.url or not item.title or item.confidence is None:
                invalid += 1
                continue
            url = _normalize_url(item.url)
            doc_id = _doc_id(target, url)
            ref = self._mentions.document(doc_id)
            if ref.get().exists:
                skipped += 1
            else:
                ref.set({
                    "target": target,
                    "url": url,
                    "title": item.title,
                    "source": item.source,
                    "channel": item.channel,
                    "published": item.published,
                    "type": item.type,
                    "confidence": item.confidence,
                    "matched_on": item.matched_on,
                    "found_at": fs.SERVER_TIMESTAMP,
                    "expires_at": expires_at,
                }, merge=True)
                committed += 1

        return CommitReport(committed=committed, skipped_duplicates=skipped, invalid=invalid)

    def get_cached_search(self, query_hash: str) -> Optional[list[SearchResult]]:
        doc = self._cache_col.document(query_hash).get()
        if not doc.exists:
            return None
        data = doc.to_dict()
        expires_at = data.get("expires_at")
        if expires_at and expires_at < datetime.now(timezone.utc):
            return None
        return [
            SearchResult(
                url=r["url"],
                title=r["title"],
                snippet=r.get("snippet"),
                source=r.get("source"),
                channel=r["channel"],
                published_at=r.get("published_at"),
            )
            for r in data.get("results", [])
        ]

    def cache_search(self, query_hash: str, results: list[SearchResult], ttl_seconds: int) -> None:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
        self._cache_col.document(query_hash).set({
            "results": [
                {"url": r.url, "title": r.title, "snippet": r.snippet,
                 "source": r.source, "channel": r.channel, "published_at": r.published_at}
                for r in results
            ],
            "expires_at": expires_at,
        })

    def list_mentions(self, target: str, since: Optional[datetime], limit: int) -> list[StoredMention]:
        docs = self._mentions.where("target", "==", target).order_by("found_at", direction="DESCENDING").stream()
        result = []
        for doc in docs:
            data = doc.to_dict()
            found_at = data.get("found_at") or datetime.now(timezone.utc)
            if since and found_at < since:
                break  # descending order — all subsequent docs are older
            result.append(StoredMention(
                target=data["target"],
                url=data["url"],
                title=data["title"],
                channel=data["channel"],
                type=data["type"],
                confidence=data["confidence"],
                matched_on=data["matched_on"],
                found_at=found_at,
                source=data.get("source"),
                published=data.get("published"),
            ))
            if len(result) >= limit:
                break
        return result


# ── Factory ───────────────────────────────────────────────────────────────────

_store_instance: Optional[Union[InMemoryResultStore, FirestoreResultStore]] = None


def init_store(backend: str) -> None:
    global _store_instance
    if backend == "firestore":
        import firebase_admin
        from firebase_admin import credentials as fb_credentials
        if not firebase_admin._apps:
            from app.config import get_settings
            cred_path = get_settings().google_application_credentials
            if cred_path:
                cred = fb_credentials.Certificate(cred_path)
                firebase_admin.initialize_app(cred)
            else:
                firebase_admin.initialize_app()  # fall back to ADC on GCP
        _store_instance = FirestoreResultStore()
    else:
        _store_instance = InMemoryResultStore()


def get_store() -> Union[InMemoryResultStore, FirestoreResultStore]:
    if _store_instance is None:
        raise RuntimeError("Store not initialized — call init_store() in app lifespan")
    return _store_instance
