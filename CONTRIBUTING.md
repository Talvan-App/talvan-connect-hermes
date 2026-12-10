# Contributing

This repository is the **only** copy of the plugin. The running seat on a machine
installs it into `~/.hermes/plugins/talvan-linked-seat`; Talvan's monorepo used to
carry a copy and that fork is the reason ENG-79 exists. Do not edit an installed
copy, and do not add a second in-tree copy anywhere. Changes land here, then
reach a machine through `hermes plugins update`.

## Setup

- Python 3.11+ (Hermes's own interpreter; CI runs 3.11 and 3.13)
- `python -m pip install pytest ruff`
- `make check` runs lint and the suite; `make validate` runs
  `hermes plugins validate .` and needs the Hermes CLI. Run both before a PR.

On macOS with several Pythons: `make check PY=python3.14`.

## The loop

1. Branch off `main`: `git switch -c area/topic` (e.g. `seat/release-gate`).
2. Write the failing test first when behaviour changes. The suite must not need
   the network or a model: `tests/mock_talvan.py` is the server and
   `tests/fake_hermes.py` is `hermes chat`.
3. `make check`. A change that cannot pass `hermes plugins validate .` does not
   merge, even when the tests pass — the loader is the real consumer.
4. Open a PR. `main` stays green; releases are tags on `main`, never branches.
5. Squash merge. The PR body is the changelog draft: say what changed and what
   you ran.

`main` requires `ci-ok`, so everything goes through a PR, including a one-line docs
fix and a change by an agent. It is one click and it keeps `main` releasable.

## The settings contract

A setting exists in three places and all three are checked:

- `talvan_linked/config.py` — `DEFAULTS`, the env override and the `Settings`
  field (one name, one default);
- `plugin.yaml` — `config_schema` (what `hermes plugins config` shows);
- `README.md` — the settings table (what a person reads).

`tests/test_manifest.py` checks the first two in both directions;
`tests/test_docs.py` checks the README against `DEFAULTS` and every
`TALVAN_*` environment variable. Add the setting to all three in the same
commit or the suite fails.

## Dependencies

Runtime: the Python standard library only. This plugin runs inside someone's
Hermes process, so a dependency is a version conflict on their machine, not
ours. Add one only with a written reason in the PR, and expect a `no`.

Development: `pytest` and `ruff`. Nothing else.

## Versions and releases

Two files carry the version — `plugin.yaml` and `talvan_linked/__init__.py` — and
`tests/test_manifest.py` keeps them equal. Never edit one alone.
[RELEASING.md](RELEASING.md) has the rest.

## Security

- Never commit a token. `tvr_…` values belong in a profile `.env`, the Keychain
  or a 0600 file, never in a fixture or an issue.
- Redact tokens from logs before pasting them anywhere (`hermes talvan status`
  already shows only a hint).
- A change to the owner gate, the release gate, the token resolution or the
  prompt's disclosure brief needs its tests updated in the same PR and a line in
  the PR body saying which boundary moved.
- Report a vulnerability through a private advisory, per [SECURITY.md](SECURITY.md).

## If you are an agent

Same rules, plus two:

- Put the evidence in the PR body: the commands you ran and their result. "Tests
  pass" without the command is not evidence.
- Do not press your own approvals. A proposed call is the owner's decision.
