# SPDX-License-Identifier: MIT

"""Skills over MCP extension (`io.modelcontextprotocol/skills`, SEP-2640).

Advertises the extension through the MCP SDK's `Skills` provider, serving
`skills/list`, `skills/get`, `resources/directory/read`, and the
`skill://<skill-name>/SKILL.md` resources. Content comes from the canonical
GitHub-first skill loader in `skills_catalog` (shared with `skills_list` /
`skill_read`), cached with a TTL and fetched concurrently, so skills stay
updatable on GitHub without a release and repeated requests are instant.
Clients without the extension fall back to the `skill://` resources and tools.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping

from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills

from company_intelligence import skills_catalog
from company_intelligence.skills_catalog import build_catalog, conformant_skill_md

__all__ = [
    "build_catalog",
    "build_skills_extension",
    "conformant_skill_md",
]


def build_skills_extension(
    registry: Mapping[str, str],
    loader: Callable[[str], tuple[str | None, bool]],
) -> Skills:
    """The Skills extension provider backed by the cached, concurrent catalog."""

    async def _get_catalog(_ctx) -> SkillCatalog:
        return await asyncio.to_thread(skills_catalog.get_catalog, registry, loader)

    return Skills(get_catalog=_get_catalog)
