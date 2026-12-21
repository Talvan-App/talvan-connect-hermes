# Releasing

Much of the release is automatic: CI refuses an unbumped runtime change, and a
merge to `main` tags and publishes the version named in `plugin.yaml`. A person
still writes the version and its CHANGELOG heading, proves the published artifact,
and updates the catalog.

## Versioning

`MAJOR.MINOR.PATCH`, starting at 0.2.0. While the Talvan runtime API is still
moving, 0.x is honest: a breaking change to the plugin's behaviour or its
settings bumps MINOR, a fix bumps PATCH, and 1.0.0 is reserved for the point
where the server contract stops moving underneath it.

Compatibility floor: `requires_hermes` in `plugin.yaml` names the oldest Hermes
this build was tested against. Raising it is a MINOR change; lowering it needs a
CI run on that version, not a promise.

## What CI now enforces

- **On a pull request, `version-gate`** (`scripts/version_gate.py`, wired into
  `ci-ok`) compares the branch against its merge base. If runtime files changed —
  `plugin.yaml`, `talvan_linked/**`, root `__init__.py`, `pyproject.toml` or
  `scripts/**` — the version in `plugin.yaml` must be higher than at the base.
  Docs, markdown, `.github/**` and `tests/**` on their own do not force a bump.
- **On push to `main`, the `release` workflow**
  (`.github/workflows/release.yml`) runs `scripts/publish_release.py`. When the
  version in `plugin.yaml` is newer than the highest existing `vX.Y.Z` tag, it
  creates the annotated tag `vX.Y.Z`, pushes it, and publishes the GitHub release
  titled `Talvan Connect X.Y.Z` with the matching `## X.Y.Z` section of
  `CHANGELOG.md` as its notes. If the version moved but there is no CHANGELOG
  heading for it, the run fails non-zero before tagging. If the version did not
  move but runtime files changed since the newest tag (a direct push to `main`),
  the run fails non-zero instead of reporting nothing to release, so an
  unbumped change cannot sit unshipped behind a green check.

## Steps

1. Branch `release/x.y.z`.
2. Bump the version in **both** places: `plugin.yaml` and
   `talvan_linked/__init__.py`. `tests/test_manifest.py` fails if they differ,
   and `version-gate` fails if a runtime change ships without a bump.
3. Add the CHANGELOG heading `## x.y.z — YYYY-MM-DD`, written for a person
   installing it: what changed, what they must do, what broke.
4. `python scripts/release_check.py`. It checks the two versions, the changelog
   heading, a clean tree, the suite, and `hermes plugins validate .` when the
   CLI is installed.
5. PR, `ci-ok` green, squash merge. On the merge to `main`, the release workflow
   creates and pushes `vX.Y.Z` and publishes the GitHub release for you. Watch
   that run; if it is red because the CHANGELOG heading is missing, fix the
   heading, merge the fix, and re-run the workflow from `main`.
6. Prove the artifact, not the branch. In a throwaway home, install the tag and
   run it:

   ```bash
   TMP=$(mktemp -d)
   HERMES_HOME="$TMP" hermes plugins install Talvan-App/talvan-connect-hermes \
     --ref "$(git rev-parse vX.Y.Z^{})" --no-enable --yes-deps
   HERMES_HOME="$TMP" hermes plugins validate "$TMP/plugins/talvan-linked-seat"
   ```

7. Catalog pin (only once the repo is in the Hermes catalog). The catalog pins a
   full 40-character commit, never a tag:

   ```bash
   SHA=$(git rev-parse vX.Y.Z^{})
   sed -i '' "s/^sha: .*/sha: $SHA/" ~/.hermes/drafts/talvan/publish/plugin-catalog-talvan-linked-seat.yaml
   # then a PR to NousResearch/hermes-agent adding plugin-catalog/talvan-linked-seat.yaml
   ```

   A catalog update is a new pin PR; users get it through `hermes plugins update`.

   One GitHub constraint worth knowing: that repository refuses a **sixth open PR
   from one account**. Check before a bump and close a stale PR if the pin PR is
   refused with `CreatePullRequest` / 404:

   ```bash
   gh api "search/issues?q=repo:NousResearch/hermes-agent+is:pr+is:open+author:<you>" --jq .total_count
   ```

## What a person still does

- Write the code, bump both version strings, and add the CHANGELOG heading.
- Run `python scripts/release_check.py` and merge once `ci-ok` is green.
- Watch the `release` workflow; if it fails, fix it.
- Install the published tag in a throwaway `HERMES_HOME` and pin the catalog.
- Handle a bad release (below).

The workflow uses `GITHUB_TOKEN` with `permissions: contents: write`. If a tag
was pushed but the GitHub release was not, publish the release by hand from the
same tag and CHANGELOG section:

```bash
gh release create vX.Y.Z --title "Talvan Connect X.Y.Z" --notes-file /tmp/notes.md
```

## If a release is bad

- Publish a patch that fixes it; do not rewrite a tag people may have installed.
- A tag is a public commit. If the mistake is a secret, rotate the credential
  first, then decide about history — the token is revocable, the commit is not.
- Note the yanked version in the CHANGELOG under the next heading, so
  `hermes talvan status` on an old build has an explanation in the repo.

## What not to do

- Do not tag a branch. The workflow tags the merge commit on `main` after
  `ci-ok`; do not create the tag by hand unless the workflow is broken.
- Do not bump a version without a CHANGELOG heading; `release_check.py` fails,
  and the release workflow refuses to tag it.
- Do not install from a working tree to "test the release". Install from the tag
  in a throwaway `HERMES_HOME`; that is the only artifact a user sees.
