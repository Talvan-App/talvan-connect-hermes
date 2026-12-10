## What and why

<!-- One paragraph. Link the issue or the ENG id if there is one. -->

## Evidence

- [ ] `make check` (ruff + pytest)
- [ ] `make validate` (`hermes plugins validate .`)
- [ ] Installed from the tag in a throwaway `HERMES_HOME` (packaging changes only)

```
paste the commands and their result
```

## Boundaries

- [ ] Token resolution, the owner gate, the release gate and the prompt's
      disclosure brief are untouched — **or** the PR says which one moved and
      which tests cover it.

## Release

- [ ] No version change needed — **or** both `plugin.yaml` and
      `talvan_linked/__init__.py` are bumped and the CHANGELOG has the heading.
- [ ] New settings are in `config.DEFAULTS`, `plugin.yaml` and the README table.
