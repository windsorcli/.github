# windsorcli/.github

Shared CI workflows and Renovate rules for the windsorcli repositories. The organization profile is [profile/README.md](profile/README.md).

## Reusable workflows

A repository keeps a small caller file for each workflow that it uses. The caller sets the triggers, the schedule, the `name:`, the job permissions, and the secrets.

| Workflow | Caller triggers | Job permissions | Required secrets | Optional secrets |
|---|---|---|---|---|
| `backport.yaml` | `push` to `main`; `issue_comment` created | `contents: write`, `pull-requests: write` | | `PATCH_LINE_APP_ID`, `PATCH_LINE_APP_PRIVATE_KEY`, `BACKPORT_TOKEN` |
| `patch-line-create.yaml` | `release` published | `{}` | `PATCH_LINE_APP_ID`, `PATCH_LINE_APP_PRIVATE_KEY` | `SLACK_RELEASE_WEBHOOK_URL` |
| `patch-line-publish.yaml` | `schedule`; `workflow_dispatch` | `{}` | `PATCH_LINE_APP_ID`, `PATCH_LINE_APP_PRIVATE_KEY` | `SLACK_RELEASE_WEBHOOK_URL` |
| `patch-line-security-notice.yaml` | `pull_request` closed on `release/**` | `contents: read` | `SLACK_RELEASE_WEBHOOK_URL` | |
| `patch-line-failure-notice.yaml` | `workflow_run` completed | `{}` | `SLACK_RELEASE_WEBHOOK_URL` | |
| `release-drafter.yaml` | `push` to `main` and `release/**` | `contents: write`, `pull-requests: read` | | |
| `pr-labels.yaml` | `pull_request` opened, labeled, unlabeled, synchronize, reopened | `{}` | | |

The other files in `.github/workflows` are the CI of this repository.

Rules for a caller:

- Pin the workflow to the full commit SHA of a release, with the tag in a comment. Renovate updates the two values.
- Give the calling job the permissions in the table. GitHub does not start a run when the called workflow needs more than the caller gives.
- Pass each secret by name. Do not use `secrets: inherit`.
- Do not set the concurrency groups `patch-line-create` and `patch-line-publish` in the caller. The called jobs set them.
- Keep `.github/release-drafter.yml` in a repository that calls `release-drafter.yaml`. The workflow fails without it. Each patch line branch also needs `.github/release-drafter-patch.yml`, because Release Drafter reads the config from the pushed branch. That file MUST NOT set `filter-by-commitish`, because the first release of a line has the target `main`.
- Name each patch line branch `release/vX.Y.x`. `release-drafter.yaml` fails on another `release/**` name.
- Name the patch line callers `Create patch line`, `Publish patch lines`, and `Notify a security patch`. The failure notice finds them by these names.

This caller creates a patch line:

```yaml
name: Create patch line

on:
  release:
    types: [published]

permissions: {}

jobs:
  create:
    uses: windsorcli/.github/.github/workflows/patch-line-create.yaml@<full commit SHA> # v1.0.0
    permissions: {}
    secrets:
      PATCH_LINE_APP_ID: ${{ secrets.PATCH_LINE_APP_ID }}
      PATCH_LINE_APP_PRIVATE_KEY: ${{ secrets.PATCH_LINE_APP_PRIVATE_KEY }}
      SLACK_RELEASE_WEBHOOK_URL: ${{ secrets.SLACK_RELEASE_WEBHOOK_URL }}
```

### Draft releases

`release-drafter.yaml` keeps one draft for `main` and one for each patch line. For `main`, it reads only the releases and drafts whose target is `main`. For `release/v0.9.x`, it reads only the `v0.9` releases and drafts, and it drafts nothing until the line has a published release.

`patch-line-publish.yaml` publishes a draft of `release/v0.9.x` only when its tag starts with `v0.9.`. For a draft with another version, it posts a notice.

### The `check-labels` check

GitHub names the check of a called job `<caller job> / <called job>`, so `pr-labels.yaml` cannot report a check named `check-labels`. The rulesets require that name. Copy the `check-labels` job from [enforce-pr-labels.yaml](.github/workflows/enforce-pr-labels.yaml) into the caller. It fails unless the called workflow succeeds.

### Backport tokens

`backport.yaml` uses the first token that it has: an app token from the `PATCH_LINE_APP_*` secrets, `BACKPORT_TOKEN`, or `github.token`. A PR that `github.token` opens does not start CI.

GitHub rejects a push that changes `.github/workflows` when the token cannot write workflows. The app token that `backport.yaml` makes cannot, so a maintainer opens that backport PR by hand.

## Renovate preset

Extend the preset at a release tag:

```json
{
  "extends": ["github>windsorcli/.github//renovate/default#v1.0.0"]
}
```

Renovate applies the preset rules first and the `packageRules` of the repository after them, so a repository rule can undo a preset rule. A repository rule that sets `enabled: true` for minor updates MUST NOT match `release/**` branches.

A repository with patch lines sets `baseBranchPatterns`, which replaces the value in the preset. Each patch line takes patch and digest updates. It also takes minor updates of this repository. A maintainer backports a major update of this repository.

## Releases

A repository pins a release of this repository by tag and SHA. A change that makes each caller change, such as a new required secret or a removed workflow, is a major release. Tags are immutable.
