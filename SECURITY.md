# Security policy

## Reporting a problem

Please do not open a public issue for a security problem. Email **info@facyke.com** with:

- what you found and where (file, endpoint or page),
- how to reproduce it,
- what an attacker could do with it.

You will get a first reply within 5 working days. We fix confirmed problems in a patch release and credit you in the changelog if you want that.

## What is in scope

The code in this repository: the Flask API, the Streamlit dashboard, the memory and sync layers, the MCP server, and the standalone skills in `skills/`.

## What to remember when you run it

- Set your own `CLAUDEOS_SECRET_KEY` (a long random value) and your own `ANTHROPIC_API_KEY` in `.env`. Never commit `.env`.
- Run the API behind HTTPS if it is reachable from outside your machine.
- The standalone skills send nothing anywhere except the web searches and page fetches you can see in the session.
- **What is stored.** The database holds each run's prompt and output and, since the saved chat history, the text of each person's chats (private to them, deleted after `CONVERSATION_RETENTION_DAYS` days, default 90, or when they click Clear). Webhook secrets are stored in plain text in the `workflows` table. Treat the database file and its backups as confidential.
- **Connectors are off by default.** Switch them on only for servers you trust and keep the allow-list short; an agent's write through a connector always waits for a person's approval. See `docs/CONNECTORS.md`.

## Supported versions

Only the latest release and `main` receive fixes.

## Accepted dependency advisories

| Advisory | Package | Why it does not apply | Re-check |
|---|---|---|---|
| PYSEC-2026-3813 (CVE-2026-45830), PYSEC-2026-3814 (CVE-2026-45833), PYSEC-2026-3815 (CVE-2026-45831) | `chromadb` 0.5.5 | All three concern chroma running as a **server** (tenant authorization, `SimpleRBACAuthorizationProvider`, `trust_remote_code` through its REST API). FacykeOS uses only the embedded `PersistentClient` (`memory/vector_store.py`), with no chroma server, tenants or chroma logins. No fixed release exists: all three list versions up to 1.5.9, the newest. | Accepted 2026-12-02. Re-check with `pip-audit` when chromadb publishes a fix. **Re-open them if chroma is ever run as a separate server.** |
| PYSEC-2026-113 (CVE-2026-25087) | `pyarrow` 21.0.0 | A use-after-free in Arrow C++ when reading an IPC file with pre-buffering on. That call is **not exposed** in the Python bindings, FacykeOS never reads Arrow files itself, and pyarrow is only here for Streamlit's tables. The fix (23.0.1) needs NumPy 2, which `chromadb==0.5.5` cannot use. | Accepted 2026-12-02. Re-check when chromadb is upgraded and NumPy 2 is possible; then lift the `pyarrow<22` cap. |
