# FacykeOS connectors: let your AI agents use your other tools, safely

*One page for customers. Technical setup is in [CONNECTORS.md](CONNECTORS.md).*

## What it is

Your FacykeOS agents can read from, and with your approval act in, the tools you already use: a shared folder, your mailbox, Slack, your CRM. Nothing has to be rebuilt. FacykeOS connects to the existing connectors that software vendors publish, using an open standard called MCP (Model Context Protocol).

## What it looks like in practice

- **You ask an agent a question:** "What did the Acme team say about the contract this week?"
- **The agent looks it up** in the tool you allowed (for example Slack) and answers, naming where the information came from.
- **If the agent wants to change something** ("Update the contact's phone number"), it does **not** do it. It sends a request to the **Approvals** page. A person on your team sees exactly what would be done, and clicks Approve or Deny.

## Why it is safe

| Worry | What FacykeOS does |
|---|---|
| "Will it be switched on without me knowing?" | No. Connectors are **off** until an administrator turns them on. |
| "Can it use any tool it finds?" | No. Only the specific tools your administrator lists, and nothing else the program offers. |
| "Can one client's agents see another client's data?" | No. Each connection is tied to named clients. Any other client's agent is refused. |
| "Can an agent change things on its own?" | No. Reading is automatic. **Changing** anything needs a person's approval, every time, for exactly the action shown. |
| "What if the approver is shown one thing and another runs?" | The action that runs is the one that was shown. If it differs, nothing runs. It also runs once, so a double click cannot repeat it. |
| "What if someone forgets to answer a request?" | It expires after 24 hours by default. A client can only have a limited number waiting, so a looping agent cannot flood the queue. |
| "Does the connected tool get my passwords?" | No. It only receives the specific settings you give it, never FacykeOS's own keys. |
| "Can text inside an email or a document take control of the agent?" | Results are labelled as outside data and length-limited, which lowers the risk. It cannot remove it, which is the reason a change always waits for a person. |
| "Is there a record?" | Yes. Each request, approval, refusal and result is in the audit log. |

## What you need to know

- **It is an option, not a default.** FacykeOS works without it.
- **You decide which connectors to trust.** FacykeOS cannot judge whether a third-party connector is safe. Use connectors from vendors you trust and keep the list of allowed tools short.
- **A person has to look.** By default nobody is told when a request is waiting, so someone should check the Approvals page. An optional email notice can tell the owner (it never contains the action's details, and approving always happens inside FacykeOS).
- **Today it supports connectors that run on your own machine or server.** Remote cloud connectors are not supported yet.

## Getting started

Ask your FacykeOS administrator to follow [CONNECTORS.md](CONNECTORS.md): install the connector, list the tools you trust, name the clients that may use it, and switch it on. We recommend starting with one read-only connector on a test client.

*Questions: info@facyke.com*
