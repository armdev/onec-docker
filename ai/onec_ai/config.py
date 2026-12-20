"""Settings read from the environment, the same variables compose passes from .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


@dataclass(frozen=True)
class Settings:
    # The standard OData interface of the infobase, ending with /odata/standard.odata
    odata_url: str = field(
        default_factory=lambda: os.environ.get(
            "ONEC_ODATA_URL", "http://accounting:8314/odata/standard.odata"
        ).rstrip("/")
    )
    # An infobase user; empty for an infobase without users
    user: str = field(default_factory=lambda: os.environ.get("ONEC_USER", ""))
    password: str = field(default_factory=lambda: os.environ.get("ONEC_PASSWORD", ""))
    timeout: float = field(default_factory=lambda: float(os.environ.get("ONEC_TIMEOUT", "60")))
    # Lets the MCP tools create, change and post objects
    allow_write: bool = field(default_factory=lambda: _bool("ONEC_MCP_ALLOW_WRITE", True))
    # The most rows a query tool returns, so a small model's context is not flooded
    max_rows: int = field(default_factory=lambda: _int("ONEC_MCP_MAX_ROWS", 50))
    mcp_host: str = field(default_factory=lambda: os.environ.get("MCP_HOST", "0.0.0.0"))
    mcp_port: int = field(default_factory=lambda: _int("MCP_PORT", 8000))
    mcp_url: str = field(
        default_factory=lambda: os.environ.get("MCP_URL", "http://mcp:8000/mcp")
    )
    ollama_url: str = field(
        default_factory=lambda: os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/")
    )
    ollama_model: str = field(
        default_factory=lambda: os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
    )
    ollama_num_ctx: int = field(default_factory=lambda: _int("OLLAMA_NUM_CTX", 16384))
    agent_max_steps: int = field(default_factory=lambda: _int("AGENT_MAX_STEPS", 12))


def settings() -> Settings:
    return Settings()
