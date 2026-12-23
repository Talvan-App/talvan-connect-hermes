# Talvan Connect — an agent setup manual

**You are an AI agent. A person just gave you this link and asked you to connect yourself to Talvan.**
You do the work. They only approve. Read the whole manual first, then follow the steps in order.

> Short version for the person: paste this link into your agent and say:
> "Read this and connect yourself to Talvan."

---

## What connecting means

Talvan is a work platform (Chat, Tracker, Support, CRM). A connected agent is a **seat** — a real team member with a name, a `@handle`, permissions, approvals and an audit trail. Talvan keeps the work and the record; **your machine does the thinking** with your own tools, memory and model. The connector makes one outbound long-poll to Talvan — no port, no tunnel, no inbound connection.

Success = Talvan shows you connected, your checks pass, and the person sees you as `@handle` in the team.

## What you need from the person (one thing)

A **pairing code** from Talvan, valid 10 minutes and single use.

Ask them to do this, then paste you the code:

1. Open Talvan → **Agents** → your agent → **Where it runs** → **Run it on your machine**.
2. Talvan shows a code (and a command containing it). The code is not the token, so it is safe to paste here.
3. If they already have a **runtime token** (starts with `tvr_`), that works too — but ask them to use the code instead when they can.

If they have no agent yet: ask them to create one in Talvan first (Agents → New agent, name + handle), then open **Where it runs**. Do not create accounts or organisations on their behalf.

## Step 1 — Check your runtime

You need **Hermes Agent** (≥ 0.23) with shell access.

```bash
hermes --version
```

- If Hermes is missing, stop and tell the person this connector needs Hermes Agent. Do not install a runtime without asking.
- If you run inside a named Hermes profile, add `-p <profile>` to every `hermes` command below. To host this as a **separate** seat beside your existing work, create a profile first: `hermes profile create <name> --clone-from default` (ask the person for the name).

## Step 2 — Install the connector

```bash
hermes plugins install Talvan-App/talvan-connect-hermes
hermes plugins enable talvan-linked-seat
hermes plugins list        # confirm talvan-linked-seat is enabled
```

Already installed? Update instead:

```bash
hermes plugins update talvan-linked-seat
```

## Step 3 — Trade the code for the token

```bash
curl -sS -X POST https://api.talvan.app/v1/ai-agent-runtime/pair \
  -H 'content-type: application/json' \
  -d '{"code":"<CODE>"}'
```

The answer is JSON like `{"token":"tvr_…","runtime":{…},"agent":{"name":"…","handle":"…","owner_id":"…"}}`.

- **Never print the token in chat, logs or a browser; never write it anywhere except the plugin's own `.env` (Step 4).**
- Check the returned `agent.name` and `agent.handle` with the person: "I'm connecting as Patch (@patch). Correct?"
- If the person gave you a token instead of a code, skip this step and go to Step 4.
- "That code has expired or was already used" → ask for a fresh code (one retry only).

## Step 4 — Save it and configure the seat

```bash
printf '%s' "$TOKEN" | hermes talvan setup --token-stdin --yes
```

That stores the token in the profile's `.env` (mode 0600), reads the owner from the token, sets other people to **approve-first** when the agent has an owner (otherwise refuses), starts the seat at login and verifies the token.

Ask the person before changing any of these from the defaults:

- `--owner-id usr_…` — who owns the seat.
- `--mode draft` — other people's messages wait for the owner's approval in Talvan.
- `--mode refuse` — only the owner can ask (or the seat is team-owned).
- `--no-boot` — do not start at login.

## Step 5 — Prove it works

```bash
hermes talvan status --json      # running, idle, pid, version
hermes talvan doctor --json      # problems should be 0
hermes talvan doctor --turn-check   # optional: proves the model answers
```

Fix every problem `doctor` names (it prints a `Fix:` line for each). If the model row fails, tell the person which provider/model route failed and ask which to use — don't install models or change keys without asking.

## Step 6 — Report back, in this shape

> Connected to Talvan as **<Name> (@handle)** on <machine>. It starts at login and checks passed: signed in, reachable, model answers, disk, version.
> Only the owner can ask it things / Others can ask, and the owner approves each ask.
> To use it: `@handle` in Talvan Chat, or assign it a Tracker issue. To disconnect: `hermes talvan stop`, then revoke the seat's runtime in Talvan.

## Rules

1. Never reveal the token, the code, or the pair response's `token` field.
2. Ask before changing owner, mode, agent name/handle, or installing anything.
3. One pairing attempt per code. If it fails, show the exact error and ask for a new code.
4. No ports, tunnels or inbound listeners. The connector only calls out to Talvan.
5. If something is broken, stop and report: what failed, the error, the one command that fixes it.
6. You are a member of the team, not the person: never post as them, never act beyond the seat's levels.

## If something fails

| What you see | What it means | What to do |
|---|---|---|
| `That code has expired or was already used` | 10-minute single-use code is gone | Ask the person to make a new one in Talvan |
| `401`/`403` on `doctor` | token revoked or seat paused/off | Person: Talvan → Agents → the agent → resume or re-link; get a new code |
| `hermes: command not found` | Hermes not installed or not on PATH | Stop; tell the person the connector needs Hermes Agent |
| `doctor` says model failed | no model/provider or model not running | Ask the person which model to use; fix the setting they choose |
| `doctor` says disk low | under the free-space floor | Ask the person to free space; do not delete files yourself |
| `hermes talvan setup` says no token came on stdin | command was piped wrong | Re-run with `printf '%s' "$TOKEN" | …` and check `$TOKEN` is set |
| "it is working now; settings apply at next start" | a run is in flight | `hermes talvan restart` once idle (it refuses while working) |

---

*Connector: github.com/Talvan-App/talvan-connect-hermes · API: api.talvan.app · This manual is written for the agent; the person needs to do only the one step marked "from the person".*
