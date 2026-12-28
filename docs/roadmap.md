# Direction

Gene is the serious, structured functional bot. Fri is the separate playful, lightly
sarcastic chat companion. As of `v1.1.0` Fri's runtime also holds the state: its embedded
SQLite controller serves conversations, memory and privacy settings, and Gene's Red bot
talks to it over `gene-fri/1`. Fri's model access lives on the Fri side; the isolated
coding worker has its own Claude plan sign-in.

## Next

Set up the coding worker. Its boundaries: only an attempt at a fault in an existing feature
starts by itself, two a day at most; the owner's tap before any feature and their yes to each
exact commit; changes limited to `cogs/`, `tests/features/`, `docs/features/` and function
bodies in the two music files; and independent reviews. Then refine request clarification, proposed
memories, issue grouping and regression reports. Keep shared context explicit and
inspectable. Chat can prepare a request but cannot run commands or grant its own
authority.

Later capabilities may include Spotify metadata support and controlled infrastructure
jobs such as Minecraft provisioning. Each needs a concrete plan, dedicated credentials,
resource limits, approval and rollback. No Discord text becomes an unrestricted SSH or
shell command.
