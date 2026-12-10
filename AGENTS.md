# Project working instructions

- Only bump the version and create a release tag when a commit changes the application itself (code, runtime behavior, dependencies, or build/packaging). Do not bump the version or tag documentation-only, README/showcase, or repo-instruction commits.
- For every commit that changes the application, create a new annotated `vMAJOR.MINOR.PATCH` tag on the committed revision; never move or reuse an existing tag.
- Choose the next version from the existing tags (patch for fixes, minor for features, major for breaking changes). Keep `settings.py`, the fallback in `orbifier/config.py`, and the README version entry aligned before committing.
- When pushing an app-change commit, push its release tag too so `.github/workflows/release.yml` builds and publishes the release. Verify the remote tag points to the intended commit.
