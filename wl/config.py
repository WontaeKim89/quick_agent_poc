"""Layered settings: config/base.yaml <- config/{env}.yaml <- <domain>/agent.yaml <- ${ENV} vars.

Every module reads its own section from one `Settings` object. Sections stay plain dicts on
purpose: adapters own their parameters, so adding an adapter never touches this file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent.parent
_VAR = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")


class Settings(BaseModel):
    model_config = ConfigDict(extra="allow")

    env: str
    domain_dir: Path
    app: dict[str, Any] = Field(default_factory=dict)
    loop: dict[str, Any] = Field(default_factory=lambda: {"pattern": "react"})
    llm: dict[str, Any]
    embedding: dict[str, Any] = Field(default_factory=dict)
    decision: dict[str, Any] = Field(default_factory=dict)
    tools: dict[str, Any] = Field(default_factory=dict)
    knowledge: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)
    prompts: dict[str, Any] = Field(default_factory=dict)
    streaming: dict[str, Any] = Field(default_factory=dict)
    guardrails: dict[str, Any] = Field(default_factory=dict)
    hitl: dict[str, Any] = Field(default_factory=dict)
    agents: list[dict[str, Any]] = Field(default_factory=list)
    observability: dict[str, Any] = Field(default_factory=dict)
    api: dict[str, Any] = Field(default_factory=dict)
    ui: dict[str, Any] = Field(default_factory=dict)


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _load_yaml(path: Path, missing: list[str]) -> dict:
    """${VAR} / ${VAR:-default} are substituted in the text before parsing (compose-style)."""
    if not path.exists():
        return {}

    def sub(m: re.Match) -> str:
        name, default = m.group(1), m.group(2)
        val = os.getenv(name) or default
        if val is None:
            missing.append(name)
            return ""
        return val

    return yaml.safe_load(_VAR.sub(sub, path.read_text(encoding="utf-8"))) or {}


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader for local runs; deployed envs inject real env vars (Key Vault refs)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def load_config(env: str | None = None, agent: str | Path | None = None) -> Settings:
    load_dotenv()
    env = env or os.getenv("APP_ENV", "dev")
    agent = agent or os.getenv("AGENT")
    if not agent:
        raise RuntimeError("set AGENT=domains/<name> (which domain folder to run)")
    agent = Path(agent)
    domain_dir = agent if agent.is_absolute() else ROOT / agent
    if domain_dir.is_file():
        domain_dir = domain_dir.parent

    raw: dict = {}
    missing: list[str] = []
    for layer in (
        ROOT / "config/base.yaml",
        ROOT / f"config/{env}.yaml",
        domain_dir / "agent.yaml",
    ):
        raw = _merge(raw, _load_yaml(layer, missing))
    required = set(raw.pop("required_env", []) or [])
    # Fail before serving traffic, but only for values this setup really uses.
    if hard := sorted(required & set(missing)):
        raise RuntimeError(f"missing required env vars: {', '.join(hard)}")
    return Settings(env=env, domain_dir=domain_dir, **raw)
