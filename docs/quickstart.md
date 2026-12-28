# Quickstart: run Gene on your machine

> **`v1.1.0` production** runs Fri's embedded controller (in the
> [Fri repository](https://github.com/HumanMint/fri)), not the one in this checkout.
> `scripts/dev.py` runs the legacy **standalone controller** (`src/gene/`) locally, for
> controller and contract development. `scripts/dev.py red` runs Gene's Red bot against either
> that standalone controller or a local Fri's embedded controller (see
> [step 3](#3-add-genes-red-bot-optional)).

This runs Gene's standalone controller locally, for development. Gene's own Red bot is an optional
add-on, and music is an advanced one. Everything stays in this checkout: configuration in the
git-ignored `.env.local`, data under `.state/`. Installing on a server is a separate
guide: [host installation](setup.md).

## What you need

| To | You need |
| --- | --- |
| Run the controller | `git` and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv fetches Python 3.11 if you don't have it. No Discord account or tokens. |
| Run Gene's Red bot (optional) | A Discord server you own for testing, and a Discord bot application for Gene. |
| Play music (optional) | A Red-compatible Lavalink node. See [music](#music-advanced). |

## 1. Set up and check

```sh
git clone https://github.com/HumanMint/gene.git
cd gene
uv sync --frozen
uv run python scripts/dev.py init
```

`init` copies [`.env.example`](../.env.example) to `.env.local` (mode 600) and lists the four
service tokens it needs, one per service that talks to the controller. It never changes a
file that already exists. Give each token its own value: run this once per token and paste
what it prints after that token's `=` in `.env.local`:

```sh
uv run python scripts/dev.py token
```

The script never writes a token into a file itself, so `.env.local` stays the one place they
live. It's git-ignored in this repository; keep it that way. The comments in the file explain
each value. Then:

```sh
uv run python scripts/dev.py check
```

`check` validates the file and starts the controller in-process on a throwaway database,
without opening a port or touching the network. It never prints a value:

```
Checking /path/to/gene/.env.local. Nothing leaves this machine and no value is printed.
  ok     service tokens: four distinct, 32+ characters
  ok     controller dry run: /health ok, gene-fri/1 with 36 capabilities (10 required), /status ok
  ok     database: /path/to/gene/.state/gene.sqlite3
  todo   Red (optional): needs DISCORD_TOKEN, GENE_GUILD_ID, GENE_OWNER_ID, the red extra (uv sync --frozen --extra red)
check: the controller is ready. Start it with `uv run python scripts/dev.py controller`.
```

## 2. Run the controller

```sh
uv run python scripts/dev.py controller
```

It listens on `http://127.0.0.1:8787` only (`--port` changes the port). From another
terminal:

```sh
curl http://127.0.0.1:8787/health
# {"ok":true,"service":"gene-controller"}
```

Every other route needs a service token. The database is `.state/gene.sqlite3`; stop the
controller and delete `.state/` to start from scratch. The controller reads `.env.local`
when it starts, so restart it after editing the file. Don't expose it beyond your
machine: it holds conversations and memory.

## 3. Add Gene's Red bot (optional)

Gene's own bot runs Red with this repository's cogs: the `/gene menu` panel, Red's
commands and meme highlights. It also runs the Gene commands Fri queues for members.

1. Install Red: `uv sync --frozen --extra red`.
2. In the [Discord Developer Portal](https://discord.com/developers/applications),
   create a new application for Gene (not Fri's). Under **Bot**, reset and copy the
   token, and turn on **Message Content Intent**. Leave Server Members and Presence off.
3. Invite it to your test server, with your application ID in place of the
   placeholder:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot%20applications.commands&permissions=36785472
   ```

4. Put the bot token in `.env.local` as `DISCORD_TOKEN`. Turn on **Developer Mode** in Discord
   (User Settings > Advanced) to copy the two IDs it also needs:

   | Key | Where to find it |
   | --- | --- |
   | `GENE_GUILD_ID` | right-click the server icon > **Copy Server ID** |
   | `GENE_OWNER_ID` | right-click your own name > **Copy User ID** (you're the owner) |

   Restart the controller after filling them in. Set `GENE_PRESENCE=online` if you want
   to see the bot online; it's invisible by default.
5. With the controller running, start Red in another terminal:

   ```sh
   uv run python scripts/dev.py red
   ```

To run Red against a local Fri's embedded controller instead, skip the standalone
controller and set `GENE_CONTROLLER_URL` to that controller's address (for example
`http://127.0.0.1:8787`) and `GENE_RUNTIME_TOKEN` to the token Fri's controller accepts
from Red, both in `.env.local`. `dev.py red` reads them like any other value.

Red keeps its instance under `.state/red/`, not in your home directory. It answers only
in `GENE_GUILD_ID`. Try `/gene menu` or `!help` (`GENE_PREFIX` sets the prefix).

## Music (advanced)

Playback needs a Red-compatible Lavalink node (`GENE_AUDIO_HOST`, `GENE_AUDIO_PORT`,
`GENE_AUDIO_PASSWORD`). The repository builds one in `ops/Dockerfile.audio`; the
resolver, the cache and an optional backup download relay are covered in the
[operator runbook](operations.md). There's no scripted local path yet. Without those
settings Red runs without its audio cog.

## Tests and lint

The full suite needs the Red extra and runs without credentials or network access:

```sh
uv sync --frozen --extra red
uv run --no-sync pytest -q
uv run --no-sync ruff check .
```

## Troubleshooting

- **`Four distinct service tokens of at least 32 characters are required`**: run
  `uv run python scripts/dev.py token` for each empty or repeated token and paste the values in.
- **Port 8787 is busy**: `dev.py controller --port 8788`.
- **Starting over**: stop everything and delete `.state/`. For new tokens, run `token` again
  for each and paste them in.
