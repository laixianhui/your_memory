# Docker deployment

Steelhead is a single-instance service. Run **one** container against **one**
SQLite data volume. Do not scale it horizontally and do not run two containers
against the same volume.

The compose file binds the HTTP port to `127.0.0.1` by default. Use Tailscale
Serve (or another authenticated reverse proxy) when remote devices need access.
Never publish port 8787 directly to the public internet.

## Quick start

From the repository root, using Git Bash:

```bash
cp .env.example .env
```

Replace all three token placeholders in `.env`. Generate random values with:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

If port 8787 is already used on the host, change `STEELHEAD_HOST_PORT` in
`.env` (for example to `18787`) and use that port in client URLs. The container
still listens on 8787 internally.

Then build and start:

```bash
docker compose build
docker compose up -d
docker compose ps
docker compose logs -f steelhead
```

The SQLite database, backups and snapshots live in the named volume
`steelhead-data`, mounted at `/data` inside the container.

Git Bash converts arguments such as `/data` into Windows paths before passing
them to `docker exec`. Prefix container-path commands with
`MSYS_NO_PATHCONV=1` as shown below, or run them from PowerShell.

## Migrating existing data

The named volume starts empty. Do not switch clients to the container until the
existing data is copied.

1. Stop the host-side `steelhead-mcp` service and make a backup.
2. Start the container once so the volume and directory layout exist, then stop
   it before replacing the database:

   ```bash
   docker compose up -d
   docker compose stop steelhead
   ```

3. Copy the existing database and backup key into the stopped container:

   ```bash
   docker compose cp ~/Steelhead/data/steelhead.sqlite steelhead:/data/data/steelhead.sqlite
   docker compose cp ~/Steelhead/backup.key steelhead:/data/backup.key  # if it exists
   docker compose start steelhead
   ```

   If the host service was not stopped cleanly, run a SQLite checkpoint or use
   `steelhead backup` plus `backup-restore` instead of copying the live file.

4. Verify before pointing real clients at it:

   ```bash
   MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data doctor
   ```

Review `deploy/docker/config.toml` against the host config before switching;
Docker does not reuse `~/Steelhead/config.toml`.

## Verify the service

The routes require a bearer token, so an unauthenticated request should return
HTTP 401:

```bash
curl -i http://127.0.0.1:8787/mcp
```

Load the tokens into the current shell and check an authenticated route:

```bash
set -a
source .env
set +a

curl -i \
  -H "Authorization: Bearer ${STEELHEAD_CHAT_TOKEN}" \
  http://127.0.0.1:8787/mcp
```

Run a health check inside the container:

```bash
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data doctor
```

## MCP endpoints

| Route | Profile | Token environment variable |
|---|---|---|
| `/mcp` | chat | `STEELHEAD_CHAT_TOKEN` |
| `/mcp/work` | work | `STEELHEAD_WORK_TOKEN` |
| `/mcp/maintenance/chat` | chat maintenance | `STEELHEAD_CHAT_MAINT_TOKEN` |

Each route uses a separate token. A token sent to the wrong route must return
HTTP 403 `PROFILE_MISMATCH`.

Example MCP client configuration (the exact schema depends on the client):

```json
{
  "mcpServers": {
    "steelhead-chat": {
      "url": "http://127.0.0.1:8787/mcp",
      "headers": {
        "Authorization": "Bearer <STEELHEAD_CHAT_TOKEN>"
      }
    },
    "steelhead-work": {
      "url": "http://127.0.0.1:8787/mcp/work",
      "headers": {
        "Authorization": "Bearer <STEELHEAD_WORK_TOKEN>"
      }
    }
  }
}
```

## Tailscale access

1. Add the Tailscale hostname to `allowed_hosts` in
   `deploy/docker/config.toml`, for example:

   ```toml
   allowed_hosts = ["127.0.0.1", "localhost", "myhost.tailnet.ts.net"]
   ```

2. Restart the container:

   ```bash
   docker compose up -d --force-recreate
   ```

3. Expose the loopback listener through Tailscale Serve on the host:

   ```bash
   tailscale serve --bg https / http://127.0.0.1:8787
   # If you changed STEELHEAD_HOST_PORT, use that port instead.
   tailscale serve status
   ```

4. Client URLs become:

   ```text
   https://myhost.tailnet.ts.net/mcp
   https://myhost.tailnet.ts.net/mcp/work
   https://myhost.tailnet.ts.net/mcp/maintenance/chat
   ```

Keep the Docker port binding on `127.0.0.1`. Tailscale Serve should be the only
entry point from other devices.

## Admin console

The admin console is disabled by default. To enable it:

1. Set `[admin].enabled = true` in `deploy/docker/config.toml`.
2. Add a fourth, distinct token to `.env`:

   ```bash
   STEELHEAD_ADMIN_TOKEN=<random-token>
   ```

3. Recreate the container:

   ```bash
   docker compose up -d --force-recreate
   ```

4. Open `http://127.0.0.1:8787/admin/login`.

The admin token must differ from all MCP route tokens. The admin console is for
local human use; do not give its token to a model or MCP client.

## Backups

The container does not run a scheduler. Trigger backups from the host, then
copy them out of the volume:

```bash
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data backup-keygen
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data backup

docker compose cp steelhead:/data/backup.key ./backup.key
docker compose cp steelhead:/data/backups ./backups-export
```

If `[backup.remote]` is enabled, `backup` also uploads the encrypted snapshot to
`your-memory/bk/` and prunes remote objects older than `retain_days`. The OSS
credentials come from `.env`:

```dotenv
STEELHEAD_OSS_ACCESS_KEY_ID=...
STEELHEAD_OSS_ACCESS_KEY_SECRET=...
```

Check connectivity without creating a backup:

```bash
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data backup --check-remote
```

Use `--no-upload` for a local-only backup.

Store `backup.key` separately from the database and the exported backups. Do not
commit it to Git. The OSS bucket stores only encrypted backups; it must never
contain `backup.key`.

To restore, stop the server first and run the CLI in a one-off container:

```bash
docker compose stop steelhead
MSYS_NO_PATHCONV=1 docker compose run --rm --entrypoint steelhead steelhead \
  --home /data backup-restore /data/backups/<file>.enc --yes
docker compose start steelhead
```

A host-side cron job or Windows Task Scheduler task can run the same
`docker compose exec ... backup` command daily.

## Upgrade

```bash
git pull
docker compose build --pull
docker compose up -d
```

The named volume survives rebuilds. Migrations run automatically when the
service opens the database. Back up before upgrading.

## Troubleshooting

```bash
docker compose logs --tail=200 steelhead
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data doctor
MSYS_NO_PATHCONV=1 docker compose exec steelhead steelhead --home /data info
```

If a remote request returns a host-validation error, add the exact hostname
used by the client to `[server].allowed_hosts` and recreate the container.
