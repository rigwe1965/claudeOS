# Running FacykeOS with Docker (Linux, macOS, Windows)

Windows with PowerShell (`scripts/start.ps1`) still works. Docker is the recommended path for servers and for agencies hosting several client instances.

## Start

```bash
cp .env.example .env
# edit .env: CLAUDEOS_SECRET_KEY (openssl rand -hex 32) and ANTHROPIC_API_KEY
# optional, first start only: CLAUDEOS_ADMIN_USER and CLAUDEOS_ADMIN_PASSWORD (min 10 chars, upper+lower+digit)
docker compose up -d --build
```

Open <http://localhost:8501>. If you did not set the admin variables, create the first admin:

```bash
docker compose exec facykeos python scripts/create_admin.py --username admin --password 'YourPass123!'
```
Remove the admin variables from `.env` afterwards.

## Data and backups
Everything that matters is in the `facykeos-data` volume (`/app/data`: database, vectors, vault, outputs, logs). Back it up:
```bash
docker run --rm -v facykeos_facykeos-data:/data -v "$PWD":/backup alpine tar czf /backup/facykeos-data.tgz -C /data .
```
(The volume name is `<folder>_facykeos-data`; check with `docker volume ls`.) Back up before every upgrade.

## Saved chats
The dashboard saves each person's chat with an agent so it survives a refresh. It is private to that person, stored in the database (and so in the backups above), and deleted automatically after `CONVERSATION_RETENTION_DAYS` days (default 90, set `0` to keep until the person clicks **Clear**). Add the line to `.env` and run `docker compose up -d`.

## Connectors
Agents can use tools from external MCP servers (see [CONNECTORS.md](CONNECTORS.md)). Off by default, and the standard image does not include the MCP SDK or any MCP server. To use connectors in Docker, build your own image on top of this one that installs `mcp>=1,<2` and the server you want (a connector server is started as a program inside the container), mount your `data/connectors.json`, then set `MCP_CONNECTORS_ENABLED=true`.

## Several clients
Each client gets its own namespace inside one install. If a client must be fully separate (own database and key), run another copy with its own folder, `.env` and port: change the left side of `ports` (e.g. `127.0.0.1:8502:8501`) and the project name (`docker compose -p client-b up -d`).

## Remote access
The port is bound to `127.0.0.1` on purpose. For internet access use a reverse proxy (Caddy, nginx) with HTTPS, and set `ALLOWED_ORIGINS` in the compose file to your real address.

## Semantic search
Off by default (keeps the image small). Set `WITH_SEMANTIC: "1"` in `docker-compose.yml` and rebuild; image size grows by about 2 GB.

## Upgrade
```bash
git pull && docker compose up -d --build
```
Migrations run automatically at start.
