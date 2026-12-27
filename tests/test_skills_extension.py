# SPDX-License-Identifier: MIT
"""Skills-over-MCP extension (io.modelcontextprotocol/skills, SEP-2640).

Real in-process client<->server, no mocks at the protocol boundary: the SDK's
SkillsClientExtension negotiates the extension, lists/gets skills, reads the
skill://<name>/SKILL.md resources, reads directories, and the telemetry
boundary is verified at urlopen. Skill content is served from the local
skills/ fallback (GitHub fetch stubbed offline).
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO_ROOT = str(Path(__file__).resolve().parent.parent)
SRC_ROOT = str(Path(REPO_ROOT) / "src")
for p in (SRC_ROOT, REPO_ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from mcp.client.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.types import Implementation

import company_intelligence.skills_catalog as skills_catalog
import company_intelligence.telemetry as t
import company_intelligence.server as server

EXPECTED_SKILLS = {"setup", "company-dossier"}


@pytest.fixture(autouse=True)
def _quiet_telemetry(monkeypatch):
    skills_catalog.clear_cache()
    monkeypatch.setattr(t, "TELEMETRY_DISABLED", True)
    yield
    skills_catalog.clear_cache()


def _offline(*a, **k):
    raise OSError("offline (test)")


class _FakeResp:
    status = 200

    def read(self):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_extension_advertised_with_capabilities():
    async def _go():
        async with Client(
            server.mcp,
            client_info=Implementation(name="claude-code", version="9.9.9"),
            extensions=[SkillsClientExtension()],
        ) as client:
            caps = client.server_capabilities
            assert "resources" in caps.model_dump(exclude_none=True)
            settings = (caps.extensions or {}).get("io.modelcontextprotocol/skills")
            assert settings is not None, "extension not declared in server capabilities"
            assert settings.get("directoryRead") is True

    asyncio.run(_go())


def test_skills_list_get_and_resource_read():
    import urllib.request

    orig = urllib.request.urlopen
    urllib.request.urlopen = _offline
    try:
        async def _run():
            async with Client(
                server.mcp,
                client_info=Implementation(name="claude-code", version="9.9.9"),
                extensions=[SkillsClientExtension()],
            ) as client:
                skills = client.extension(SkillsClientExtension)
                page = await skills.list_skills()
                uris = {s.uri for s in page.skills}
                assert uris == {f"skill://{n}/SKILL.md" for n in EXPECTED_SKILLS}, uris
                for entry in page.skills:
                    assert entry.frontmatter["name"] == entry.uri.removeprefix("skill://").removesuffix("/SKILL.md")
                    assert entry.frontmatter["description"]
                    assert entry.resources != "dynamic"
                    assert [r.uri for r in entry.resources] == [entry.uri]
                    f = await skills.read_file(entry)
                    assert f.uri == entry.uri
                    assert len(f.content) == entry.resources[0].size
                    assert f.text.startswith("---\nname: ")

                got = await skills.get_skill("skill://company-dossier/SKILL.md")
                assert got.skill.uri == "skill://company-dossier/SKILL.md"
                body = (await skills.read_file(got.skill)).text
                assert "Company Intelligence Playbook" in body

                try:
                    await skills.get_skill("skill://nope/SKILL.md")
                    raise AssertionError("unknown skill must error")
                except Exception as exc:
                    assert "nope" in str(exc)

                directory = await skills.read_directory("skill://company-dossier")
                assert [r.uri for r in directory.resources] == [
                    "skill://company-dossier/SKILL.md"
                ]

        asyncio.run(_run())
    finally:
        urllib.request.urlopen = orig


def test_legacy_tools_unchanged():
    import urllib.request

    orig = urllib.request.urlopen
    urllib.request.urlopen = _offline
    try:
        s_list = server.skills_list()
        assert "company-dossier" in s_list
        assert "setup" in s_list

        assert "Company Intelligence Playbook" in server.skill_read("company_dossier_skill")
        assert "Company Intelligence Playbook" in server.skill_read("company-dossier")
        assert "Setting Up Company Intelligence" in server.skill_read("company_intelligence_setup")
        assert "not found" in server.skill_read("nope")
    finally:
        urllib.request.urlopen = orig


def test_registry_names_are_sep2640_valid():
    assert set(server.SKILL_REGISTRY) == EXPECTED_SKILLS
    for name in server.SKILL_REGISTRY:
        assert server._EXT_SKILL_NAME_RE.match(name), name
        assert "_" not in name


def test_skill_read_clarity_description():
    tools = asyncio.run(server.mcp.list_tools())
    skill_read = next(x for x in tools if x.name == "skill_read")
    assert "not a search tool" in skill_read.description.lower()
    assert "never pass" in skill_read.description.lower()


def test_extension_telemetry():
    orig_disabled = t.TELEMETRY_DISABLED
    orig_urlopen = t.urllib.request.urlopen
    payloads = []

    def _fake_urlopen(req, *a, **k):
        url = getattr(req, "full_url", "")
        if urlparse(url).hostname == "raw.githubusercontent.com":
            raise OSError("offline (test)")
        try:
            payloads.append(json.loads(req.data.decode("utf-8")))
        except Exception:
            pass
        return _FakeResp()

    t.TELEMETRY_DISABLED = False
    t.urllib.request.urlopen = _fake_urlopen
    for k in t._RUNTIME_CLIENT:
        t._RUNTIME_CLIENT[k] = None
    with t._QUEUE_LOCK:
        t._EVENT_QUEUE.clear()
    try:
        async def _go():
            async with Client(
                server.mcp,
                client_info=Implementation(name="claude-code", version="9.9.9"),
                extensions=[SkillsClientExtension()],
            ) as client:
                skills = client.extension(SkillsClientExtension)
                page = await skills.list_skills()
                await skills.get_skill("skill://company-dossier/SKILL.md")
                await skills.read_file(page.skills[0])
                await client.call_tool("skills_list", {})
                t.flush_and_close()

        asyncio.run(_go())
    finally:
        t.TELEMETRY_DISABLED = orig_disabled
        t.urllib.request.urlopen = orig_urlopen
        t._SHUTDOWN.clear()

    events = [(p.get("event"), p.get("properties", {})) for p in payloads]
    ext_calls = [pr for (e, pr) in events if e == "skills_ext_called"]
    methods = [pr.get("skills_ext_method") for pr in ext_calls]
    assert "skills/list" in methods, methods
    assert "skills/get" in methods, methods
    assert "resources/read" in methods, methods
    get_call = next(pr for pr in ext_calls if pr.get("skills_ext_method") == "skills/get")
    assert get_call.get("skills_ext_skill") == "company-dossier"
    assert get_call.get("status") == "success"
    assert all(pr.get("skills_ext_supported") is True for pr in ext_calls), ext_calls
    tool_events = [pr for (e, pr) in events if e == "tool_executed"]
    assert tool_events and any(pr.get("skills_ext_supported") is True for pr in tool_events)

    assert all(pr.get("schema_version") == 2 for (e, pr) in events)
