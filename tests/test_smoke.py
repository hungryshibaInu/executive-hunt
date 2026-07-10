"""
Smoke tests for Mention Monitor v2 (agent-orchestrated design).
STORE_BACKEND=memory (set in conftest.py) — no network calls, no Firebase.
Each test uses `with TestClient(app) as c:` so lifespan runs and a fresh
InMemoryResultStore is created per test.
"""
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.serper import SearchResult

AGENT = {"X-API-Key": "test-agent"}

FAKE_RESULTS = [
    SearchResult(
        url="https://example.com/article-a",
        title="Article A",
        snippet="Snippet A",
        source="example.com",
        channel="search",
        published_at="2026-06-01",
    ),
    SearchResult(
        url="https://example.com/article-b",
        title="Article B",
        snippet="Snippet B",
        source="example.com",
        channel="news",
        published_at="2026-06-02",
    ),
]

VERIFIED_ITEMS = [
    {
        "url": "https://example.com/article-a",
        "title": "Article A",
        "channel": "search",
        "type": "news_article",
        "confidence": 0.95,
        "matched_on": "test query",
    },
    {
        "url": "https://example.com/article-b",
        "title": "Article B",
        "channel": "news",
        "type": "news_article",
        "confidence": 0.80,
        "matched_on": "test query",
    },
]


# ── 1. search_mentions is stateless ──────────────────────────────────────────

class TestSearchMentions:
    def test_returns_results_and_writes_nothing_to_store(self):
        with TestClient(app) as c:
            with patch("app.serper.SerperClient.search", new=AsyncMock(return_value=FAKE_RESULTS)):
                r = c.post("/search", json={"queries": ["test query"]}, headers=AGENT)

            assert r.status_code == 200
            assert len(r.json()["results"]) == len(FAKE_RESULTS)

            # Store must be empty — search never persists
            stored = c.get("/mentions", params={"target": "any-target"}, headers=AGENT)
            assert stored.json() == []


# ── 2. Cache hit skips Serper ─────────────────────────────────────────────────

class TestCacheHit:
    def test_second_identical_call_does_not_hit_serper(self):
        with TestClient(app) as c:
            calls = []

            async def _mock_search(self_inner, *args, **kwargs):
                calls.append(1)
                return FAKE_RESULTS

            with patch("app.serper.SerperClient.search", new=_mock_search):
                c.post("/search", json={"queries": ["cached query"]}, headers=AGENT)
                c.post("/search", json={"queries": ["cached query"]}, headers=AGENT)

        assert len(calls) == 1, f"Expected 1 Serper call, got {len(calls)}"


# ── 3. filter_new → commit → filter_new ──────────────────────────────────────

class TestFilterNew:
    def test_all_new_first_time_none_after_commit(self):
        target = "filter-test-target"
        urls = [item["url"] for item in VERIFIED_ITEMS]

        with TestClient(app) as c:
            r1 = c.post(
                "/mentions/filter-new",
                json={"target": target, "urls": urls},
                headers=AGENT,
            )
            assert r1.status_code == 200
            assert set(r1.json()["new_urls"]) == set(urls)

            c.post(
                "/mentions/commit",
                json={"target": target, "items": VERIFIED_ITEMS},
                headers=AGENT,
            )

            r2 = c.post(
                "/mentions/filter-new",
                json={"target": target, "urls": urls},
                headers=AGENT,
            )
            assert r2.json()["new_urls"] == []


# ── 4. commit counts + idempotent re-commit ───────────────────────────────────

class TestCommitMentions:
    def test_commit_counts_and_recommit_is_idempotent(self):
        target = "commit-test-target"

        with TestClient(app) as c:
            r1 = c.post(
                "/mentions/commit",
                json={"target": target, "items": VERIFIED_ITEMS},
                headers=AGENT,
            )
            assert r1.status_code == 200
            rep1 = r1.json()
            assert rep1["committed"] == len(VERIFIED_ITEMS)
            assert rep1["skipped_duplicates"] == 0
            assert rep1["invalid"] == 0

            r2 = c.post(
                "/mentions/commit",
                json={"target": target, "items": VERIFIED_ITEMS},
                headers=AGENT,
            )
            rep2 = r2.json()
            assert rep2["committed"] == 0
            assert rep2["skipped_duplicates"] == len(VERIFIED_ITEMS)
            assert rep2["invalid"] == 0


# ── 5. commit rejects items missing required fields ───────────────────────────

class TestCommitInvalidItems:
    def test_items_missing_url_title_or_confidence_counted_as_invalid(self):
        target = "invalid-test-target"
        invalid_items = [
            {  # missing url (null)
                "url": None,
                "title": "Has Title",
                "channel": "search",
                "type": "news_article",
                "confidence": 0.9,
                "matched_on": "q",
            },
            {  # missing title (null)
                "url": "https://example.com/x",
                "title": None,
                "channel": "search",
                "type": "news_article",
                "confidence": 0.9,
                "matched_on": "q",
            },
            {  # missing confidence (null)
                "url": "https://example.com/y",
                "title": "Has Title",
                "channel": "search",
                "type": "news_article",
                "confidence": None,
                "matched_on": "q",
            },
        ]

        with TestClient(app) as c:
            r = c.post(
                "/mentions/commit",
                json={"target": target, "items": invalid_items},
                headers=AGENT,
            )
        assert r.status_code == 200
        rep = r.json()
        assert rep["committed"] == 0
        assert rep["invalid"] == len(invalid_items)


# ── 6. OpenAPI spec exposes exactly the four tool operation_ids ───────────────

class TestOpenAPISpec:
    REQUIRED_OPS = {"search_mentions", "filter_new_mentions", "commit_mentions", "list_mentions"}
    RETIRED_OPS = {
        "check_target_for_new_mentions", "check_all_targets_for_new_mentions",
        "create_target", "list_targets", "get_target", "update_target", "delete_target",
        "add_keyword", "delete_keyword", "acknowledge_mention",
    }

    def _operation_ids(self, spec: dict) -> set[str]:
        ids = set()
        for path_item in spec.get("paths", {}).values():
            for method_item in path_item.values():
                if isinstance(method_item, dict) and "operationId" in method_item:
                    ids.add(method_item["operationId"])
        return ids

    def test_required_tool_ops_present(self):
        with TestClient(app) as c:
            spec = c.get("/openapi.json").json()
        ops = self._operation_ids(spec)
        missing = self.REQUIRED_OPS - ops
        assert not missing, f"Missing tool operations: {missing}"

    def test_retired_ops_absent(self):
        with TestClient(app) as c:
            spec = c.get("/openapi.json").json()
        ops = self._operation_ids(spec)
        leaked = ops & self.RETIRED_OPS
        assert not leaked, f"Retired operations still present: {leaked}"
