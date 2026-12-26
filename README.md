# windsorcli/.github

Shared CI workflows and Renovate rules for the windsorcli repositories. The organization profile is [profile/README.md](profile/README.md).

## Reusable workflows

A repository keeps a small caller file for each workflow that it uses. The caller sets the triggers, the `name:`, the job permissions, and the secrets.

| Workflow | Caller triggers | Job permissions | Required secrets | Optional secrets |
|---|---|---|---|---|
| `backport.yaml` | `push` to `main`; `issue_comment` created | `contents: write`, `pull-requests: write` | | `PATCH_LINE_APP_ID`, `PATCH_LINE_APP_PRIVATE_KEY`, `BACKPORT_TOKEN` |
| `patch-line-create.yaml` | `release` published | `{}` | `PATCH_LINE_APP_ID`, `PATCH_LINE_APP_PRIVATE_KEY` | `SLACK_RELEASE_WEBHOOK_URL` |
| `patch-line-security-notice.yaml` | `pull_request` closed on `release/**` | `contents: read` | `SLACK_RELEASE_WEBHOOK_URL` | |
| `patch-line-failure-notice.yaml` | `workflow_run` completed | `{}` | `SLACK_RELEASE_WEBHOOK_URL` | |
| `release-drafter.yaml` | `push` to `main` and `release/**` | `contents: write`, `pull-requests: read` | | |
| `pr-labels.yaml` | `pull_request` opened, labeled, unlabeled, synchronize, reopened | `{}` | | |

The other files in `.github/workflows` are the CI of this repository.

Rules for a caller:

- Pin the workflow to the full commit SHA of a release, with the tag in a comment. Renovate updates the two values.
- Give the calling job the permissions in the table. GitHub does not start a run when the called workflow needs more than the caller gives.
- Pass each secret by name. Do not use `secrets: inherit`.
- Do not set the concurrency group `patch-line-create` in the caller. The called job sets it.
- Keep `.github/release-drafter.yml` on `main` and `.github/release-drafter-patch.yml` on each patch line. Do not set `filter-by-commitish` in the patch config: the `vX.Y.0` release targets `main`, so the filter hides it.
- Name each patch line branch `release/vX.Y.x`.
- Name the patch line callers `Create patch line` and `Notify a security patch`. The failure notice finds them by these names.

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

Renovate applies the preset rules first and the `packageRules` of the repository after them, so a repository rule can undo a preset rule. A repository rule that sets `enabled: true` for minor updates MUST NOT match `release/**` branches. A repository rule that sets `pinDigests: true` for the `github-actions` manager also pins `uses-with` inputs, so the repository MUST set `pinDigests: false` for that `depType` after it.

A repository with patch lines sets `baseBranchPatterns`, which replaces the value in the preset. Each patch line takes patch and digest updates, Terraform provider patches included, on any day. It also takes minor updates of this repository. The preset merges no patch line update itself: a repository that wants this adds an `automerge` rule after its review rules. A maintainer backports a major update of this repository.

## Releases

A repository pins a release of this repository by tag and SHA. A change that makes each caller change, such as a new required secret or a removed workflow, is a major release. Tags are immutable.
