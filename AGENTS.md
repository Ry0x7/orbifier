# Project working instructions

## Versioning

- Only bump the version and create a release tag when a commit changes the application itself (app code, runtime behavior, dependencies, or build/packaging). Do not bump the version or tag documentation-only, README/showcase, repo-instruction, or test-only commits.
- For every commit that changes the application, create a new annotated `vMAJOR.MINOR.PATCH` tag on the committed revision; never move or reuse an existing tag. Once a release ships it stands — a later reclassification never renames or re-tags it (e.g. `v1.9.0` remains the self-destruct-delay release); the corrected scheme applies from the next release onward.
- Choose the next version from the existing tags, classified by what changes for the user — not by effort or diff size:
  - **Patch** (`1.8.1`) for fixes: existing behavior corrected, with no new user-visible capability. Examples: a crash/hang fix, wrong game/exe detection (the `v1.7.1` Marathon fix), a broken launch path, a packaging fix.
  - **Minor** (`1.9.0`) for features: any new user-visible capability, however small. Examples: a new setting (e.g. `SELF_DESTRUCT_DELAY` in `v1.9.0`), a new CLI subcommand/flag, a new screen or launch mode, a new shipped binary (e.g. `orbifier-cli.exe` in `v1.8.0`). A small feature is still a minor — size never demotes it to patch.
  - **Major** (`2.0.0`) for breaking changes: a settings key, CLI flag/subcommand, session/control-file format, or shipped exe name removed or renamed incompatibly.
  - Tie-breaker when unsure: if users gain something they could not do before, it is a minor; if something they already had now works correctly, it is a patch.
- Keep `settings.py`, the fallback in `orbifier/config.py`, and the README version entry aligned before committing, and run `tests/test_version_consistency.py` — it fails when the three disagree with each other.
- When pushing an app-change commit, push its release tag too so `.github/workflows/release.yml` builds and publishes the release. Verify the remote tag points to the intended commit.
