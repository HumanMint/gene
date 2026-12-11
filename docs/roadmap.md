# Direction

Gene is the serious, structured functional bot. Fri is the separate playful, lightly
sarcastic chat companion. As of `v1.1.0` Fri's runtime also holds the state: its embedded
SQLite controller serves conversations, memory and privacy settings, and Gene's Red bot
talks to it over `gene-fri/1`. Fri's model access lives on the Fri side; the isolated
coding worker retains its separate Codex subscription login.

## Shipped in `v1.1.0`

- **Gene on Red:** the `/gene menu` panel, Red's commands, Lavalink music with the
  download relay and bounded cache, meme highlights, and Track Stuck diagnostics.
- **Fri core:** a live conversational agent with native LLM tool calling, local FTS5
  archive search and dynamic scheduled tasks, backed by Fri's embedded controller.
- **Natural-phrasing Red controls:** Fri runs Gene's commands without a phrasing regex in
  `runtime_controls.py`, while Red keeps its member, role, voice, DJ, cooldown, allowlist
  and anti-injection checks.
- **Reversible cutover:** the W5 embedded cutover and its rollback in
  `ops/maintainer/batch-release.sh`, with the legacy standalone controller kept for
  `v1.0.9` rollback.
- **Operations:** a hardened `[03:30, 07:30)` America/Los_Angeles maintenance window, a
  daily batch cap, and guarded image retention.

## Next

Re-activate the masked self-maintenance worker and deployer on top of the embedded
architecture. The boundaries stay as they are: owner approval of each request and exact
commit, feature jobs limited to `cogs/`, `tests/features/` and `docs/features/`,
independent reviews, and rollback protection. Then refine request clarification, proposed
memories, issue grouping and regression reports. Keep shared context explicit and
inspectable. Chat can prepare a request but cannot run commands or grant its own
authority.

Later capabilities may include Spotify metadata support and controlled infrastructure
jobs such as Minecraft provisioning. Each needs a concrete plan, dedicated credentials,
resource limits, approval and rollback. No Discord text becomes an unrestricted SSH or
shell command.
