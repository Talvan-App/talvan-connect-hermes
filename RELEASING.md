# Releasing

One release is four small steps, and `scripts/release_check.py` refuses to let
you skip the first three.

## Versioning

`MAJOR.MINOR.PATCH`, starting at 0.2.0. While the Talvan runtime API is still
moving, 0.x is honest: a breaking change to the plugin's behaviour or its
settings bumps MINOR, a fix bumps PATCH, and 1.0.0 is reserved for the point
where the server contract stops moving underneath it.

Compatibility floor: `requires_hermes` in `plugin.yaml` names the oldest Hermes
this build was tested against. Raising it is a MINOR change; lowering it needs a
CI run on that version, not a promise.

## Steps

1. Branch `release/x.y.z`.
2. Bump the version in **both** places: `plugin.yaml` and
   `talvan_linked/__init__.py`. `tests/test_manifest.py` fails if they differ.
3. Add the CHANGELOG heading `## x.y.z — YYYY-MM-DD`, written for a person
   installing it: what changed, what they must do, what broke.
4. `python scripts/release_check.py`. It checks the two versions, the changelog
   heading, a clean tree, the suite, and `hermes plugins validate .` when the
   CLI is installed.
5. PR, `ci-ok` green, squash merge.
6. Tag the merge commit and push the tag:

   ```bash
   git switch main && git pull --ff-only
   git tag -a vX.Y.Z -m "X.Y.Z — <one line>"
   git push origin vX.Y.Z
   ```

7. Publish the GitHub release from the tag:

   ```bash
   gh release create vX.Y.Z --title "Talvan Connect X.Y.Z" --notes-file /tmp/notes.md
   ```

   The notes are the CHANGELOG section; do not write them twice.
8. Prove the artifact, not the branch. In a throwaway home, install the tag and
   run it:

   ```bash
   TMP=$(mktemp -d)
   HERMES_HOME="$TMP" hermes plugins install Talvan-App/talvan-connect-hermes \
     --ref "$(git rev-parse vX.Y.Z^{})" --no-enable --yes-deps
   HERMES_HOME="$TMP" hermes plugins validate "$TMP/plugins/talvan-linked-seat"
   ```

9. Catalog pin (only once the repo is in the Hermes catalog). The catalog pins a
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

## If a release is bad

- Publish a patch that fixes it; do not rewrite a tag people may have installed.
- A tag is a public commit. If the mistake is a secret, rotate the credential
  first, then decide about history — the token is revocable, the commit is not.
- Note the yanked version in the CHANGELOG under the next heading, so
  `hermes talvan status` on an old build has an explanation in the repo.

## What not to do

- Do not tag a branch. Tag the merge commit on `main` after `ci-ok`.
- Do not bump a version without a CHANGELOG heading; `release_check.py` fails.
- Do not install from a working tree to "test the release". Install from the tag
  in a throwaway `HERMES_HOME`; that is the only artifact a user sees.
