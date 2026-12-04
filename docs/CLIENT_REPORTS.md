# Scheduled client reports

A short, plain summary of the work done for a client, drafted on a schedule and **waiting for your approval** before anything is emailed.

## Switches

| Setting | Default | Meaning |
|---|---|---|
| `CLIENT_REPORTS` (in `.env`) | `false` | `true` shows **Observability > Client Reports** and runs an hourly check that drafts reports. Off, nothing is reachable. |
| Per client (in the tab) | off | An admin switches a client on, picks weekly or monthly, a day, an hour and the address the report goes to. |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` | your mail account | Needed to send. Without them an approved report is marked failed and nothing is sent. |

## What happens

1. On the client's day, from the chosen hour (this computer's time zone), FacykeOS builds a draft of the **last complete period** (the seven days
   before today, or the previous calendar month) from that client's own records and puts it on the **Approvals** page.
2. You read exactly what the client would receive (recipient, subject, text) and press **Send it once**, or **Deny**.
3. Approving sends it once. Denying, ignoring it (it expires after `APPROVALS_TTL_H` hours, default 24) or an unset mail account means **nothing is sent**.

Each period is drafted automatically **once**. If you denied it or it expired, press **Draft the last period now** in the tab to make a new one.

## What a report contains, and does not

- **Contains:** how many tasks each agent finished, the titles of saved deliverables (the newest 10 and a count), how often each scheduled routine ran,
  and a line saying how many tasks did not finish.
- **Does not contain:** anything about money (what the model calls cost is your cost, not the client's), error messages, agent prompts, memory,
  or anything from another client. Every query is limited to that one client.
- **No model call.** The text is built from counts and titles, so it costs nothing, cannot make anything up and reads the same every time.
- **Nothing to report means no draft.** A client with no finished work in the period is not mailed an empty report.

## Safety

The approval gate gives the usual guarantees: what you approve is what is sent (the recipient, subject and text are stored and hashed and checked
again before sending), it can be sent once, it expires if unanswered, and every step is in the audit log (the log records that a report was
queued or sent, never the address or the text). A broken hourly job only logs and tries again the next hour.

## API

`GET /api/v1/client-reports/settings` · `PUT /api/v1/client-reports/settings/<client>` (admin) · `GET /api/v1/client-reports/<client>/preview` ·
`POST /api/v1/client-reports/<client>/generate` (admin) · `GET /api/v1/client-reports?namespace=`. Reading is for admin and operator.

## Tables

`client_report_settings` and `client_reports` (migration 038). Dropping both removes the feature.
