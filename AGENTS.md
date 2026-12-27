# AGENTS.md

This repository provides a portable, agent-agnostic skill (`SKILL.md`) for managing 3D assets from `nvidia/simready-assets`.

## Guidelines for Coding Agents (Codex, Antigravity, Claude Code, etc.)

- Treat `SKILL.md` as the primary workflow specification.
- Keep all scripts portable (standard Python 3.10+, no hardcoded user paths or vendor-specific APIs).
- Preserve `CC-BY-4.0` attribution in generated `.glb` headers, `ATTRIBUTIONS.md`, and `LICENSES/CC-BY-4.0.txt`.
- Do not commit downloaded asset caches (`simready_cache/`), generated scenes (`out_*/`), or temporary binaries.
