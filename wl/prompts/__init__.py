"""Prompt management. Port: render(name, **vars) -> str.

Lookup order: <domain>/prompts/<name>.j2 then wl/prompts/<name>.j2 (neutral defaults).
Domain packs override persona, glossary and banned phrases without touching code.
"""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined


class Prompts:
    def __init__(self, domain_dir: Path, extra_vars: dict | None = None):
        dirs = [str(domain_dir / "prompts"), str(Path(__file__).parent)]
        self.env = Environment(
            loader=FileSystemLoader(dirs), undefined=StrictUndefined, keep_trailing_newline=False
        )
        self.vars = extra_vars or {}

    def render(self, name: str, **vars) -> str:
        return self.env.get_template(f"{name}.j2").render(**self.vars, **vars).strip()
