"""
Test configuration for Mention Monitor v2 (agent-orchestrated design).
Sets STORE_BACKEND=memory before any app modules are imported — Firebase SDK is never touched.
"""
import os

os.environ["STORE_BACKEND"] = "memory"
os.environ.setdefault("AGENT_API_KEY", "test-agent")
os.environ.setdefault("SERPER_API_KEY", "fake")
os.environ.setdefault("CACHE_ENABLED", "true")
os.environ.setdefault("CACHE_TTL_SECONDS", "3600")
