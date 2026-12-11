# Security

## What this plugin is trusted with

A linked seat is deliberately powerful: it runs a full Hermes turn on this
machine, with this profile's tools, files, memory and shell, for each wake
Talvan sends. Treat installing it like giving a colleague a login on your Mac,
because that is the closest ordinary comparison.

Two boundaries keep that power bounded:

1. **The token.** `tvr_…` resolves to `(org, agent, runtime)`. It carries no
   person and no scopes, and it reaches only `/v1/ai-agent-runtime/*`. Talvan
   stores a SHA-256 hash, shows the token once, and revoking the runtime makes
   the next call 401.
2. **The personal gate.** A seat that holds an owner's context must act only
   for its owner. With `personal_agent: true`, a wake whose asker id is not
   `owner_id` runs no turn at all: nothing on this machine is read or written,
   the ask is queued under `plugin-data/talvan-linked-seat/pending/`, and the
   session gets one honest sentence. With no owner configured, the gate fails
   closed and nothing runs. A display-name match is a weaker fallback and is
   logged as such; pin `owner_id`.
3. **The owner's approval of the ask.** Talvan holds a message from anyone else
   (`ask_held`) and starts no run until the owner approves it there (ENG-35).
   The seat checks the flag itself, so a held ask never runs even if a run is
   delivered by mistake.

`release_mode: draft` is an advanced, off-by-default path: an ask the owner
approved may run, and the reply is held unless every page it drew on is inside
the asker's scope. A reply that declares no labels is held. `release_mode:
refuse` is a hard local block: no non-owner ask runs, approved or not. The five
never-release classes (health, money, family, credentials, other people's
private messages) are a constant in `talvan_linked/release.py`; no grant, scope
or ceiling widens them.

## What it does not protect against

- A compromised or manipulated model inside an allowed turn. The gate decides
  what may leave; it cannot audit a turn's reasoning. Keep `guest_toolsets`
  narrow if you enable draft mode.
- A local attacker who already has your user account, your profile `.env`, or
  your Keychain. The token is stored 0600 and never in argv or the LaunchAgent.
- Talvan itself. The seat trusts the API it is pointed at (`api_base`). Point it
  only at a Talvan server you trust.

## Reporting

Open a private security advisory on the GitHub repository (Security → Report a
vulnerability) rather than a public issue. Include the version from
`hermes talvan status` and, if you can, the relevant lines from
`hermes talvan logs` with any token redacted.
