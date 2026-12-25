# Direction

Gene is the serious, structured functional bot. Fri is the separate playful, lightly
sarcastic chat companion. As of `v1.1.0` Fri's runtime also holds the state: its embedded
SQLite controller serves conversations, memory and privacy settings, and Gene's Red bot
talks to it over `gene-fri/1`. Fri's model access lives on the Fri side; the isolated
coding worker retains its separate Codex subscription login.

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
