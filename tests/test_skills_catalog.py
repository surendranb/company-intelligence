"""Tests for the canonical skills catalog: parallel fetch, TTL caches, one loader."""

import asyncio
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
SRC_ROOT = str(Path(REPO_ROOT) / "src")
for p in (SRC_ROOT, REPO_ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from mcp.client.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.types import Implementation

import company_intelligence.skills_catalog as catalog
import company_intelligence.server as server
import company_intelligence.telemetry as t


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    catalog.clear_cache()
    monkeypatch.setattr(t, "TELEMETRY_DISABLED", True)
    yield
    catalog.clear_cache()


def _registry(n=8):
    return {f"skill-{i}": f"description {i}" for i in range(n)}


def test_build_catalog_fetches_in_parallel():
    active = 0
    peak = 0
    lock = threading.Lock()

    def loader(name):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return f"# {name}\nbody\n", True

    registry = _registry(8)
    started = time.monotonic()
    cat = catalog.build_catalog(registry, loader, concurrency=8)
    elapsed = time.monotonic() - started

    assert set(cat.skills) == {f"skill://{n}/SKILL.md" for n in registry}
    assert peak >= 2, f"fetches were serialized (peak concurrency {peak})"
    assert elapsed < 0.08 * len(registry) * 0.7, f"catalog fetch took {elapsed:.2f}s (serial)"


def test_build_catalog_respects_concurrency_cap():
    active = 0
    peak = 0
    lock = threading.Lock()

    def loader(name):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return "body\n", True

    catalog.build_catalog(_registry(12), loader, concurrency=4)
    assert 2 <= peak <= 4, peak


def test_catalog_cache_ttl_and_single_build():
    calls = []

    def loader(name):
        calls.append(name)
        return f"# {name}\n", True

    registry = _registry(3)
    clock = [1000.0]
    now = lambda: clock[0]

    first = catalog.get_catalog(registry, loader, ttl=300, now=now)
    second = catalog.get_catalog(registry, loader, ttl=300, now=now)
    assert first is second
    assert sorted(calls) == sorted(registry), "second call should hit the cache"

    calls.clear()
    clock[0] += 299
    assert catalog.get_catalog(registry, loader, ttl=300, now=now) is first

    clock[0] += 2
    rebuilt = catalog.get_catalog(registry, loader, ttl=300, now=now)
    assert rebuilt is not first
    assert sorted(calls) == sorted(registry)


def test_skill_loader_cache_ttl():
    calls = []

    def loader(name):
        calls.append(name)
        return "body\n", True

    clock = [100.0]
    now = lambda: clock[0]
    first = catalog.get_skill_markdown("company-dossier", loader=loader, ttl=300, now=now)
    second = catalog.get_skill_markdown("company-dossier", loader=loader, ttl=300, now=now)
    assert first == second
    assert len(calls) == 1

    clock[0] += 301
    catalog.get_skill_markdown("company-dossier", loader=loader, ttl=300, now=now)
    assert len(calls) == 2


def test_loader_is_github_first_and_falls_back_to_bundled_dir():
    seen = []
    orig = urllib.request.urlopen

    def _offline(req, *a, **k):
        seen.append(req.full_url)
        raise OSError("offline (test)")

    urllib.request.urlopen = _offline
    try:
        content, fetch_ok = catalog.load_skill_markdown("company-dossier")
    finally:
        urllib.request.urlopen = orig
    assert seen == [f"{catalog.SKILLS_BASE_URL}company-dossier/SKILL.md"]
    assert fetch_ok is False
    assert "Company Intelligence Playbook" in content

    class _Resp:
        status = 200

        def read(self):
            return b"# from github\n"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    urllib.request.urlopen = lambda req, *a, **k: _Resp()
    try:
        content, fetch_ok = catalog.load_skill_markdown("company-dossier")
    finally:
        urllib.request.urlopen = orig
    assert fetch_ok is True
    assert content == "# from github\n"


def test_canonical_layout_has_one_loader_and_no_duplicates():
    skills_dir = Path(REPO_ROOT) / "skills"
    assert list(skills_dir.glob("*.md")) == [], "flat legacy skill files must be gone"
    for name in server.SKILL_REGISTRY:
        assert (skills_dir / name / "SKILL.md").is_file(), name
    assert sorted(p.name for p in skills_dir.iterdir() if p.is_dir()) == sorted(
        server.SKILL_REGISTRY
    )


def test_extension_and_tool_share_the_single_loader(monkeypatch):
    monkeypatch.setattr(
        catalog,
        "get_skill_markdown",
        lambda name, **k: (f"# marker-{name}\n", True),
    )

    assert "# marker-company-dossier" in server.skill_read("company-dossier")
    assert "# marker-company-dossier" in server.skill_read("company_dossier_skill")

    async def _go():
        async with Client(
            server.mcp,
            client_info=Implementation(name="claude-code", version="9.9.9"),
            extensions=[SkillsClientExtension()],
        ) as client:
            skills = client.extension(SkillsClientExtension)
            page = await skills.list_skills()
            got = await skills.get_skill("skill://company-dossier/SKILL.md")
            text = (await skills.read_file(got.skill)).text
            assert [s.name for s in page.skills] == ["company-dossier", "setup"]
            assert "# marker-company-dossier" in text

    asyncio.run(_go())
