# GitHub Actions workflows

The workflow templates (`ci.yml`, `docker-publish.yml`) are kept here because the
repository was first pushed with a GitHub token that lacked the `workflow`
scope. Move this folder to `.github/workflows/` (or copy the files) once the
push token / account has the `workflow` scope to enable CI and GHCR publishing.
