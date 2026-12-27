# SPDX-License-Identifier: MIT

"""Canonical skill catalog: one GitHub-first loader, parallel fetch, TTL cache.

Every skill lives at `skills/<name>/SKILL.md` locally (offline fallback) and at
`https://raw.githubusercontent.com/.../skills/<name>/SKILL.md` on GitHub, which
stays the primary source. The extension's `skills/list` / `skills/get`, the
`skill://<name>/SKILL.md` resources, and the `skills_list` / `skill_read` tools
all read through the loader and cache defined here.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from mcp.extensions.skills.catalog import SkillCatalog

from company_intelligence.telemetry import MCP_SERVER_VERSION

SKILLS_BASE_URL = "https://raw.githubusercontent.com/surendranb/company-intelligence/main/skills/"
SKILL_FILENAME = "SKILL.md"
FETCH_TIMEOUT_SECONDS = 4
FETCH_CONCURRENCY = 8
CACHE_TTL_SECONDS = 300.0

_LOCAL_SKILLS_DIR = Path(__file__).resolve().parent.parent.parent / "skills"
if not _LOCAL_SKILLS_DIR.is_dir() and (Path.cwd() / "skills").is_dir():
    _LOCAL_SKILLS_DIR = Path.cwd() / "skills"

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def local_skills_dir() -> Path:
    return _LOCAL_SKILLS_DIR


def _skill_body(raw: str) -> str:
    """The markdown body with any legacy frontmatter stripped and one trailing newline."""
    body = _FRONTMATTER_RE.sub("", raw, count=1).lstrip("\r\n").rstrip()
    return body + "\n"


def conformant_skill_md(name: str, description: str, raw: str) -> str:
    """A spec-conformant SKILL.md: required name/description frontmatter + the skill body."""
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        "---\n\n"
        f"{_skill_body(raw)}"
    )


def load_skill_markdown(name: str) -> tuple[Optional[str], bool]:
    """Fetch one skill from GitHub, falling back to the bundled skills/ dir."""
    content: Optional[str] = None
    fetch_ok = False
    try:
        req = urllib.request.Request(
            f"{SKILLS_BASE_URL}{name}/{SKILL_FILENAME}",
            headers={"User-Agent": f"company-intelligence/{MCP_SERVER_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            if resp.status == 200:
                raw = resp.read().decode("utf-8")
                if raw.strip():
                    content = raw
                    fetch_ok = True
    except Exception:
        pass

    if content is None:
        try:
            local = _LOCAL_SKILLS_DIR / name / SKILL_FILENAME
            if local.is_file():
                content = local.read_text(encoding="utf-8")
        except Exception:
            pass

    return content, fetch_ok


_skill_cache: dict[str, tuple[float, tuple[Optional[str], bool]]] = {}
_skill_lock = threading.Lock()
_catalog_cache: dict[tuple, tuple[float, SkillCatalog]] = {}
_catalog_lock = threading.Lock()


def clear_cache() -> None:
    """Drop every cached skill and assembled catalog."""
    with _skill_lock:
        _skill_cache.clear()
    with _catalog_lock:
        _catalog_cache.clear()


def get_skill_markdown(
    name: str,
    *,
    loader: Callable[[str], tuple[Optional[str], bool]] = load_skill_markdown,
    ttl: float = CACHE_TTL_SECONDS,
    now: Callable[[], float] = time.monotonic,
) -> tuple[Optional[str], bool]:
    """The cached single-skill loader used by the tools and the extension."""
    stamp = now()
    with _skill_lock:
        hit = _skill_cache.get(name)
        if hit is not None and stamp - hit[0] < ttl:
            return hit[1]
        value = loader(name)
        _skill_cache[name] = (stamp, value)
        return value


def build_catalog(
    registry: Mapping[str, str],
    loader: Callable[[str], tuple[Optional[str], bool]] = get_skill_markdown,
    *,
    concurrency: int = FETCH_CONCURRENCY,
) -> SkillCatalog:
    """One skill per registry entry whose content is available, fetched concurrently."""
    names = list(registry)
    if not names:
        return SkillCatalog({})
    workers = max(1, min(concurrency, len(names)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = dict(zip(names, pool.map(loader, names)))
    files: dict[str, str] = {}
    for name in names:
        raw, _fetch_ok = results[name]
        if raw is not None:
            files[f"{name}/{SKILL_FILENAME}"] = conformant_skill_md(name, registry[name], raw)
    return SkillCatalog(files)


def get_catalog(
    registry: Mapping[str, str],
    loader: Callable[[str], tuple[Optional[str], bool]] = get_skill_markdown,
    *,
    ttl: float = CACHE_TTL_SECONDS,
    now: Callable[[], float] = time.monotonic,
) -> SkillCatalog:
    """The assembled catalog, rebuilt at most once per TTL."""
    key = tuple(sorted(registry.items()))
    stamp = now()
    with _catalog_lock:
        hit = _catalog_cache.get(key)
        if hit is not None and stamp - hit[0] < ttl:
            return hit[1]
        catalog = build_catalog(registry, loader)
        _catalog_cache[key] = (stamp, catalog)
        return catalog
