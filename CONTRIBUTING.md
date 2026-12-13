# Contributing to Orbifier

Thanks for helping improve Orbifier. This guide explains how to report
problems, propose changes, and get a pull request merged.

Orbifier fakes Discord game activity, which can violate Discord's Terms of
Service. It is for educational use only, and contributions must not add
account automation, credential handling, or anything designed to evade
detection.

## Ways to contribute

- **Bug reports:** use the bug report issue template. Include your Orbifier
  version (shown in the status bar), Windows version, exact steps to
  reproduce, and the relevant log lines from the app's log panel.
- **Feature requests:** use the feature request template. Describe the
  problem you are trying to solve and the outcome you expect, then let the
  maintainer narrow the scope before you build it.
- **Code changes:** open a pull request against `main` (rules below).

Be respectful and constructive. Keep issues and comments on topic.

## Getting set up

Orbifier runs from source on Windows with Python 3. Run `run.bat` once: it
creates a `.venv` and installs `requirements.txt`. `run.bat --cli` opens the
console UI instead of the GUI.

To set up manually and run the tests:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
.venv\Scripts\python.exe -m pytest tests -q
```

## Code style

- Follow PEP 8, match the surrounding module's style, and keep functions
  focused and single-purpose.
- Use meaningful names, add docstrings to functions and classes, and comment
  complex logic (not the obvious).

## Contribution rules

1. **Work on a branch, never push to `main` directly.** Only the repo
   maintainer (`@Ry0x7`) pushes to `main`. Everyone else lands changes
   through a pull request.
2. **Never force-push** (`git push --force` / `--force-with-lease`) to any
   shared branch, and never rewrite published history. `main` is protected
   on GitHub: force pushes and branch deletion are blocked for everyone
   except the maintainer. If your branch history is messy, open the PR
   as-is or start a fresh branch.
3. **Branch from current `main`**, name branches descriptively
   (`fix/quest-board-search`, `feat/settings-export`), and keep each PR to
   one logical change. Split unrelated fixes into separate PRs.
4. **Write commits in the repo's style:** one imperative sentence-case
   summary, for example `Add Quest Board search by quest or game name`. A
   body explaining *why* is welcome when the reason is not obvious.
5. **Add or update tests** for behavior changes. Run the full suite before
   opening the PR: `.venv\Scripts\python.exe -m pytest tests -q`. New
   non-trivial logic needs a focused test.
6. **Update the docs** when behavior changes: `README.md` (and
   `docs/ARCHITECTURE.md` if module structure changes). UI changes need a
   screenshot in the PR so the maintainer can check layout and wrapping.
7. **Do not bump the version or create tags in a PR.** Versioning and
   releases are handled by the maintainer: `vMAJOR.MINOR.PATCH` is
   classified by user-visible change (patch = fix, minor = new capability,
   major = breaking change), and `settings.py`, `orbifier/config.py`, and
   the README version entry must agree. Documentation-only PRs never bump
   the version.
8. **Keep the build one-file.** `orbifier.spec` and `orbifier-cli.spec`
   must remain one-file PyInstaller builds; the exe copies itself to make
   game files.

## Pull request checklist

- The PR template is filled in and the linked issue (if any) is referenced.
- Tests pass locally (`python -m pytest tests -q`).
- Docs describe any user-visible change.
- No version bump, no tags, no force pushes, no unrelated refactors mixed in.
- One CODEOWNERS approval is required to merge (`@Ry0x7`, see
  `.github/CODEOWNERS`). The maintainer may request changes; address review
  comments with new commits rather than rewriting pushed history.

## Maintainer notes (current policy)

- `main` is protected: force pushes and branch deletion are blocked,
  non-admin pushes require a PR with one CODEOWNERS approval and resolved
  review threads, and admins are exempt from protection enforcement. That
  keeps everyone else from rewriting history while the maintainer retains
  direct push and release-tagging workflows.

Thanks again for contributing.
