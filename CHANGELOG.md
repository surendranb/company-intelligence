# Changelog

## 0.2.1 — 2026-12-27

### Fixed
- **Skills catalog performance**: `skills/list` now builds the catalog with a bounded thread pool (concurrency 8, 4s per-fetch timeout) and caches both per-skill fetches and the assembled catalog for 5 minutes, instead of doing sequential GitHub fetches on every call. The bundled `skills/` directory remains the offline fallback.
- **Server instructions**: `instructions`, `skills_list`, and `skill_read` now prefer the native `io.modelcontextprotocol/skills` extension (`skills/list`, `skill://<name>/SKILL.md`, `skills/get`) and mark the tools as fallback.
- **Single skills layout and loader**: skills live at `skills/<name>/SKILL.md`; flat duplicate `skills/<name>.md` files were removed. The extension, `skill://` resources, and both legacy tools now share one loader, while legacy aliases (`company_dossier_skill`, etc.) still resolve.
