# Persistent Assistant

A small supervisor keeps one Hennery conversation, a durable inbox, short
continuity notes and worker-operation receipts. A separate local stdio MCP
exposes a restricted view of a separately consented external Hennery grant.
Workers execute in their own hats, hosts and authenticated model accounts.
This uses the public external MCP contract and never opens Hennery databases.

`GET /assistant` redirects to the current conversation in the existing Hennery
UI. The listener binds loopback only; an existing authenticated deployment can
proxy just this GET/HEAD route. Until setup is complete it returns 503. Do not
proxy the inbox endpoints or health endpoint through that public route.

Build with `nix build` in this directory. Test the Assistant and OAuth transport
with `nix develop -c python3 -m unittest -v`.

## Setup

1. Prepare a dedicated unprivileged service account on the execution host with
   Hennery and the Assistant package available to it.
2. Pair a new host as that user, create a dedicated assistant hat and set the
   host's default hat to it. Sign in to a personal model account as that user.
3. Keep configuration, credentials and state in private directories owned by
   that user. Install `AGENTS.template.md` as the workspace's `AGENTS.md`.
4. In Hennery's local MCP settings, for **only this host and assistant hat**,
   add command `/absolute/package/bin/hennery-assistant` and arguments
   `--config`, `/absolute/private/config.json`, `mcp`. No secrets in arguments.
   Hennery strips inherited global model MCP settings, so a global Codex entry
   alone will not deliver this server.
5. Forward localhost port 8978 over SSH and run `auth`. Approve a **new** grant
   selecting the intended hats and host/root pairs, metadata, transcripts,
   session control and existing-session access. Include the assistant identity
   for supervisor control. Read the displayed consent, capacity and expiry.
6. Run `configure` to resolve unique consented hat/host names and pin the grant,
   then `enable --mcp-configured`. Both run preflight before enabling work.

All commands take `--config /absolute/private/config.json` before the subcommand.
Example configuration (replace all identities and paths):

```json
{
  "enabled": false,
  "origin": "https://hennery.example",
  "endpoint": "https://hennery.example/mcp/external/hennery",
  "host_name": "assistant-host",
  "hat_name": "Assistant",
  "cwd": "/home/assistant/Projects/assistant",
  "agent": "codex",
  "agent_config": {"mode": "agent"},
  "worker_agent_config": {},
  "title": "Assistant",
  "state_dir": "/home/assistant/.local/state/hennery-assistant",
  "credentials_file": "/home/assistant/.config/hennery-assistant/oauth.json",
  "inbox_credentials_file": "/home/assistant/.config/hennery-assistant/inbox.json",
  "listen_host": "127.0.0.1",
  "listen_port": 9088,
  "worker_templates": [
    {"host_id": "host-selected-by-operator", "hat_name": "Personal",
      "roots": ["/home/operator/Projects"], "agents": ["codex", "claude"]}
  ],
  "workers": []
}
```

Generate a random `{"token":"..."}` in `inbox_credentials_file` before
listening; file mode 0600. The optional `authorization_instructions` and
`client_name` customize the OAuth setup text. No existing grant is borrowed.

Run `serve` under a dedicated lingering user systemd service with a private
umask and restart on failure. `status` reports local health; `preflight` checks
remote authority and runtime inventory without creating a conversation.
`say TEXT --request-key KEY` appends an idempotent inbox message. An authenticated
local POST to `/messages` with `request_key` and `text` uses the same inbox;
`/message-status` accepts `request_key`. The bearer token is independent of OAuth.
The Hennery UI remains the normal conversation interface.

When using a phone, VPN or remote terminal with no browser-side SSH tunnel,
keep `auth`/setup running and open its authorization link on your other device.
After consent, its final `http://localhost:8978/callback?...` page may fail to
connect. Copy that full final URL. In a second interactive SSH session on the
assistant machine, run `callback` and paste it at the hidden prompt. Do this
promptly before the one-time authorization code expires. The command relays
only to the same machine's fixed loopback listener; it does not follow
redirects, use a proxy or print the code. State, issuer and PKCE checks still
happen in the original waiting `auth` process. Return there for the token
exchange result. The final callback URL is a short-lived secret: paste it in
that terminal rather than chat or shell arguments. `callback --port PORT`
must match a custom `auth --port PORT`.

`disable` stops new supervisor work without cancelling or deleting sessions.
`rotate --reason TEXT` explicitly rotates an idle conversation and retains its
history, brief and commitments. It refuses to hide an outstanding inbox
delivery or active turn. Use it only after confirming current work has settled.
The read-only `assistant_history` tool can retrieve only those preserved
Assistant transcripts; it checks their current host, hat and workspace again.
Park/resume the Assistant in Hennery to deliver changed local MCP settings.

## Recovery and boundaries

The supervisor persists exact commands before admission and uses immutable
request keys when an HTTP result is lost. Workers have a separate key namespace;
the model cannot inspect or control supervisor operations through the bridge.
Closed conversations require explicit maintenance instead of silent replacement.
Completion and cancellation receipts remain distinguishable in the inbox.

Only configured worker roots and hats are exposed, with per-worker runtime
allowlists. Every target session is checked again; replay after an uncertain
admission revalidates the current policy. Hennery independently enforces the
actual host realpath, hat, grant and source policy. Ordinary session questions
can be answered; permission approvals and admin tools are not exposed.
Optional `worker_agent_config` provides operator-selected per-runtime defaults
for omitted `session_create.config` fields, e.g. `{"claude":{"mode":"bypassPermissions"},
"codex":{"mode":"agent-full-access"}}` after explicit operator authorization.
The defaults are visible in `assistant_context` and the create tool description;
explicit config fields override them. The resolved command is durable before
admission; changed defaults never rewrite an existing command/receipt. Select
modes from catalog `config_options`. Its internal warning baseline is not an
allowlist and is omitted from the local model-facing projection. Runtime mode
selection does not authorize unrelated external actions or answer a worker's
pending permission request.
This is an orchestration policy, not an OS sandbox against a compromised agent
running as the same user. The broad grant stays in this dedicated identity.

Start one worker per independent outcome. The local `session_create` requires
`work_phase` (`analysis`, `implementation` or `publication`). Prompts and
closure require the original local create request key as `worker_request_key`.
The bridge checks that its completed create receipt names the same session and
adds the fixed phase instructions to each prompt. The model still reads the
operator's request to decide which actions it authorizes. After verifying the
outcome, close the idle worker and confirm its close receipt.

Existing worker sessions remain readable under the existing policy. A legacy
worker without a scoped create receipt can be continued or closed directly in
Hennery. A legacy operation already admitted by Hennery retains its receipt.
The supervisor requires a scoped intent before retrying a create, prompt or
close operation that has no Hennery receipt.

Optional `watches` contain a unique `name`, Hennery session-list `filters` and
`checkpoint_report: true` for scheduled-preparation reports. Polling observes
completed source changes and deduplicates messages; a valid quiet report does
not wake the assistant. Truncated or incomplete reports cause an inspect-source
event. Events do not themselves authorize external actions. Delivery wakes the
existing conversation; no separate mobile push channel is installed here.
An unavailable worker or watch is reported in local health while queued
Assistant input can still be delivered. It never silently relaunches that job.

To collapse new worker receipts and watch updates in Hennery, configure a
separate static external client for these events. Issue it using the operator
API (`POST /api/external-clients` with fresh step-up) with `inbox_worker: true`,
control of existing sessions, and a grant for only the Assistant hat, host and
exact workspace. Check the returned client record for the marker before using
its ID. Store its bearer separately as `{"token":"…"}` in a mode-0600 file.

```json
{
  "automation_inbox": {
    "grant_id": "id-from-the-issued-client-record",
    "credentials_file": "/home/assistant/.config/hennery-assistant/automation.json"
  }
}
```

Run `preflight` after adding this optional configuration. User and startup
messages use the primary OAuth grant. A command already persisted for delivery
keeps its original grant for retries and receipt checks. If delivery fails, the
Assistant retains the report and its receipt as `automation_blocked` and
continues operator input. The supervisor reports the blocked count and retries
when the original grant is configured, the inbox is otherwise idle and a
minute has passed. Pending and blocked automation share a 100-message limit.
Operator input and startup have their own 100-message limit. Settle pending
deliveries before replacing a grant.

For an existing Caddy listener, the optional `hennery-assistant-alias` helper
adds only a GET/HEAD route, strips cookies and authorization before the alias
upstream, and preserves the collector proxy. It defaults to port 9088. Pass
`--alias-port` if you set a different `listen_port` for the Assistant. It validates as the Caddy user
and refuses to overwrite drift from the declared configuration. `--apply`
uses Caddy's reload API without restarting either Caddy or the collector. Keep
the helper's output private and arrange boot-time execution in the deployment's
service manager. A later Caddy reconfiguration needs the alias reapplied or
included in that configuration; the helper does not take over Caddy management.

OAuth refresh uncertainty fails closed and requires a fresh consent. Recovery
never copies credentials from another account. Reconfigure while disabled; then
park/resume any attached Assistant to refresh its stdio MCP process. Receipt
retention is bounded (2,000 worker intents); reaching capacity requires explicit
maintenance rather than silently deleting idempotency evidence.
