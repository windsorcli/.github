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
| `claude-review.yaml` | `pull_request` opened, ready_for_review, synchronize; `issue_comment` created; `workflow_dispatch` | `contents: write`, `pull-requests: write`, `security-events: write` | | `ANTHROPIC_API_KEY` |
| `claude-review-summary.yaml` | `pull_request` opened, ready_for_review, synchronize; `issue_comment` created; `workflow_dispatch` | `contents: read`, `pull-requests: write` | | `ANTHROPIC_API_KEY` |
| `claude-review-issues.yaml` | A job after `claude-review.yaml` in the same caller | `contents: read`, `issues: write`, `pull-requests: write` | `ANTHROPIC_API_KEY` | |
| `image-vulnerability-scan.yaml` | `schedule`, `workflow_dispatch` | `contents: read`, `issues: write` | | `SLACK_RELEASE_WEBHOOK_URL` |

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

### Backports

A PR to `main` that has the `backport` label when it merges gets a backport PR on each patch line. To choose after the merge, a maintainer writes `/backport` on the merged PR. A PR with the `breaking` label gets no backport, and `pr-labels.yaml` fails a PR that has both labels. A repository that uses the label MUST create it.

A cherry-pick conflict opens a draft backport PR with auto-merge off. A comment on that PR lists the conflicted files and the steps to finish it. The run passes with a warning. The other lines still get their PRs. A line that gets no PR at all fails the run.

`pr-labels.yaml` fails while `BACKPORT-CONFLICT` is the head commit of a PR. A repository that requires `check-labels` cannot merge the PR until someone pushes to it.

### Backport tokens

`backport.yaml` uses the first token that it has: an app token from the `PATCH_LINE_APP_*` secrets, `BACKPORT_TOKEN`, or `github.token`. A PR that `github.token` opens does not start CI.

The commits that `backport.yaml` pushes with git are unsigned, so `backport.yaml` creates each one again through the API. GitHub signs those commits for an app token and for `github.token`. It does not sign them for a user token in `BACKPORT_TOKEN`, so that run fails and leaves the PR unsigned.

GitHub rejects a push that changes `.github/workflows` when the token cannot write workflows. The app token that `backport.yaml` makes cannot, so a maintainer opens that backport PR by hand.

## Claude review

`claude-review.yaml` reviews a PR with the `/code-review` command of Claude Code. A full review uses Sonnet 5.6, and a `/review opus` comment runs it with Opus 5.6. It writes a summary into the PR body and posts the findings as review comments. After a push, a smaller model writes the summary again for the new commit.

The PR body never has the text of a finding. It shows the summary, one line with links to the [issues for older bugs](#issues-for-older-bugs), or a warning when the review did not complete. A hidden comment in it names the commit of the last review and the commit of the summary.

| Finding | Place |
|---|---|
| Caused by the PR, on a line that the diff shows | A comment on the line. The review posts every important finding and at most three nits. |
| Caused by the PR, on another line of a changed file | A comment on the file. Its text names the line. |
| Caused by the PR, in a file that the PR does not change | A comment on the changed file that causes it, or else on the first changed file. Its text names the file and the line. |
| A bug that is older than the PR | The job summary, and an [issue](#issues-for-older-bugs) when the caller has the `issues` job. |
| A security fault that is older than the PR | In a public repository, only a [private alert](#private-alerts-for-older-security-faults), because the PR, the job summary, the artifact, and the log are public. In a private repository, the job summary. |

The job summary of the run also has the nits over the limit, each finding that the review did not post, the reason why a review did not complete, and the shared files that it could not read.

Copy [claude-code-review.yaml](.github/workflows/claude-code-review.yaml) into the repository, and replace the local path in both jobs with the pinned workflow:

```yaml
jobs:
  review:
    uses: windsorcli/.github/.github/workflows/claude-review.yaml@<full commit SHA> # v2.x.0
```

| Event | Result |
|---|---|
| PR opened or marked ready | A full review. It skips drafts, bots, forks, and PRs with the `dependencies` label. |
| Push to the PR | A check of the open threads that the review started. It resolves a thread when the fault is gone from the code. It also writes the summary again, when the PR body has the summary of a completed review. The same PRs are skipped. |
| Comment that starts with the word `/review` | A full review, when an owner, a member, or a collaborator writes the comment. The last push MUST be older than the comment. For a PR from a fork, the author of the comment MUST have write access to the repository. When the workflow refuses the review, a comment on the PR gives the reason. |
| Comment with the first line `/review opus` | The same full review with Opus 5.6, under the same rules. The line MUST be exactly that, in lowercase. Any other text after `/review` starts a review with Sonnet 5.6. |
| `workflow_dispatch` with a PR number | A full review. |
| End of a full review that completed | At most three new issues for older bugs, when the caller has the [`issues` job](#issues-for-older-bugs). |

| Input | Default | Use |
|---|---|---|
| `pr-number` | | The PR for a `workflow_dispatch` run. |
| `allow-forks` | `false` | Accept a PR from a fork for `/review` and `workflow_dispatch`. |

A push does not start a new review. Comment `/review` after a push to review the new commits. A push during the first review gets no new summary, because the PR body has none to replace. The next push or `/review` writes it. The warning that the review did not complete stays in the PR body until a full review completes.

The workflow sets its own concurrency group, so the caller MUST NOT set one. A newer review of a PR cancels the older one.

`ANTHROPIC_API_KEY` is optional because a PR from a fork gets no secrets. A review that starts without the key fails with a message that names the secret.

The review follows `REVIEW.md` and `CLAUDE.md` from the base branch of the PR. A PR that changes these files gets a review with the old rules. A thread in which a person wrote an answer stays open, and a new review does not post its finding again.

The review also gets the files of this repository that the PR uses. It looks for `uses: windsorcli/.github/...@<ref>` and `github>windsorcli/.github...#<ref>` in the workflows, the actions, and the Renovate config of the PR head, and writes this repository at each ref next to the files of the PR. The ref MUST be a full commit SHA or a version tag such as `v2.4.0`, and a branch or a tag of this repository MUST contain it. A commit of a fork is refused. A review gets at most four refs and 5 MB. When it cannot get a ref, the review continues without those files, and the job summary names the ref and the reason. It reads no other repository.

The model gets the files of the PR as data. It can read only the workspace of the review, it has no shell and no network tool, and a `CLAUDE.md`, a `.claude` directory, or an `.mcp.json` of the PR configures nothing. `scripts/review/test_cli.py` checks this with the pinned CLI and a fake API, so it also tests each new CLI version.

### Private alerts for older security faults

In a public repository, the review uploads the security faults that are older than the PR to code scanning. Only people with write access to the repository can read these alerts. The name of the tool is `Claude review`.

The caller MUST give `security-events: write`, also in a private repository. Without it, GitHub does not start the run. The step that runs the model does not get the token.

- An alert goes to the base branch of the PR when that is the default branch or a `release/` branch. For any other base, it goes to the default branch.
- GitHub copies the alerts of a branch to an open PR from that branch, where everybody can read them. The review uses the default branch in place of a `release/` branch with an open PR. When the default branch has an open PR too, the upload does not start and the job fails.
- Each review has its own category, so a later review does not close an alert. A person or a task closes it. Two reviews can find the same fault in other words and open two alerts.
- The line in an alert is that of the PR head, and the text names the commit.
- Each review uploads a result, also when it found no such fault. The run, the log, the job summary, and the PR body look the same in both cases.
- When the upload fails, the job fails with a fixed message, and the faults of that review are lost. The PR still gets its review, but the `issues` job does not run. Comment `/review` to try again.
- A PR from a fork does not start a review itself, so its token, which can only read, uploads nothing. With `allow-forks`, a `/review` comment or a `workflow_dispatch` run has the token of the repository, and the review uploads its faults in the same way as for any other PR.
- A private repository has no code scanning. It uploads nothing, and the job summary lists the faults.

### Issues for older bugs

`claude-review-issues.yaml` opens a GitHub issue for a bug that is older than the PR, so that the bug is not lost after the merge. It is optional. A repository that wants it has the `issues` job in `claude-code-review.yaml`, with the same pin as the review. A repository that does not want it removes the job:

```yaml
  issues:
    needs: review
    if: ${{ !cancelled() && needs.review.outputs.artifact != '' }}
    uses: windsorcli/.github/.github/workflows/claude-review-issues.yaml@<full commit SHA> # v2.x.0
    permissions:
      contents: read
      issues: write
      pull-requests: write
    with:
      artifact: ${{ needs.review.outputs.artifact }}
      pr-number: ${{ needs.review.outputs.pr-number }}
      head-sha: ${{ needs.review.outputs.head-sha }}
    secrets:
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

| Input | Use |
|---|---|
| `artifact` | The findings of the review. Required. |
| `pr-number` | The PR of the review. Required. |
| `head-sha` | The commit of the review. Required. |

A bug gets an issue only when the review gives its file, its line, the trigger, and the wrong result. A nit gets no issue. A security fault never gets one.

- A small model compares each bug with the open issues, and with the issues that were closed in the last 90 days. When the bug has an issue, the workflow opens no other one.
- The PR body gets one line with the links to the new issues and to the ones that were there. It says when an issue is closed.
- The reviews of one commit open at most three issues. The other bugs are only in the job summary.
- A new issue has the label `bug` and no milestone. It names the file and the line at the reviewed commit, the branch, the trigger, the wrong result, and the PR.
- A bug in a file that the PR renames or moves gets no issue, because the base branch does not have the new name.
- A PR from a fork opens no issue. Neither does a PR against a branch other than the default branch or a `release/` branch.
- The `issues` job files nothing when the review did not complete. It still files the bugs when GitHub rejects a comment of the review. The job summary of the review has the text of each older bug, also when the `issues` job fails.

The comparison reads at most 500 issues of each state. With more, the job fails and opens no issue.

### Description without a review

`claude-review-summary.yaml` writes the summary into the PR body and reviews nothing. It posts no comment, uploads nothing to code scanning, and files no issue. A repository calls this workflow or `claude-review.yaml`, not both. One that wants only the description has this caller, as `.github/workflows/claude-code-review.yaml`:

```yaml
name: Claude Code Review

on:
  pull_request:
    types: [opened, ready_for_review, synchronize]
  issue_comment:
    types: [created]
  workflow_dispatch:
    inputs:
      pr_number:
        description: PR to describe
        required: true
        type: string

permissions: {}

jobs:
  summary:
    uses: windsorcli/.github/.github/workflows/claude-review-summary.yaml@<full commit SHA> # v3.x.0
    permissions:
      contents: read
      pull-requests: write
    with:
      pr-number: ${{ inputs.pr_number }}
    secrets:
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

| Event | Result |
|---|---|
| PR opened, marked ready, or pushed to | The summary of the new commit. It skips drafts, bots, forks, and PRs with the `dependencies` label. |
| Comment that starts with the word `/review` | The summary again, when an owner, a member, or a collaborator writes the comment. A PR from a fork fails the job. |
| `workflow_dispatch` with a PR number | The summary. |

The summary has the callout, the risk level, and the diagram rule of a review, and the text of the author stays. The model is Sonnet 5.6 with a budget of $1 for each run. The job that runs the model cannot write, and the job that writes runs no model. When a run fails, the body keeps what it had, and `/review` starts another run. A newer run of a PR cancels the older one, so the caller MUST NOT set a concurrency group.

It is a workflow of its own and not an input of `claude-review.yaml`, because GitHub does not start a caller that gives fewer permissions than any job of the called workflow asks for, also a job that it would skip.

### New CLI version

Renovate opens the PR for a new version of the Claude Code CLI and does not merge it. Before you merge it, review these five PRs with the new version and the model of the workflow. The new version MUST find at least as many of the faults as the old one.

| PR | Fault |
|---|---|
| `cli` 3862 | A backend move copies the state without a read of the destination, so it can overwrite newer state. |
| `core` 3648 | The Talos `HostnameConfig` patch does not remove `auto`. |
| `core` 3772 | Metal workers get the disk list of the VM workers. |
| `core` 3833 | The `import` container moved, but the `oauth2-proxy` patch still changes its old place. |
| `core` 3896 | A boot-key Job that runs again can reset an installed Windows guest. |

## Image vulnerability scan

`image-vulnerability-scan.yaml` scans the container images of a blueprint with Grype. The caller MUST be a private or internal repository, because its artifacts and issues hold the findings. In any other repository the run fails before the scan, with no report and no issue. The caller can scan itself or another repository that its `github.token` can read, such as a public one. It builds the Windsor CLI from a pinned commit of `windsorcli/cli` `main` in a digest-pinned `golang` image until v0.11.0, and a blueprint's CLI version constraint does not apply to that build. For each ref, it makes the BOM with `windsor show artifacts -o cyclonedx` and pulls each image for `linux/amd64` from its registry. It scans only the images that the blueprint adds. A finding needs action when its severity is Critical or when it is in the CISA KEV catalog. For each image with such a finding, the workflow also scans the newest patch tag of the same minor version and the newest release tag, and reports what each tag removes and adds.

This caller, in a private repository, scans `main` of `windsorcli/core` each day:

```yaml
name: Scan images

on:
  schedule:
    - cron: '17 6 * * *'
  workflow_dispatch:

permissions: {}

jobs:
  scan:
    uses: windsorcli/.github/.github/workflows/image-vulnerability-scan.yaml@<full commit SHA> # v1.x.0
    permissions:
      contents: read
      issues: write
    with:
      repository: windsorcli/core
      refs: main
    secrets:
      SLACK_RELEASE_WEBHOOK_URL: ${{ secrets.SLACK_RELEASE_WEBHOOK_URL }}
```

GitHub checks the permissions of all jobs before a run starts, so the caller gives `issues: write` also when `publish-issue` is `false`.

| Input | Default | Use |
|---|---|---|
| `repository` | calling repository | Blueprint repository to scan, as `owner/name`. |
| `refs` | | Branches, tags, or commits of the scanned repository to scan, one per line. Required. |
| `context` | default context | Context for `windsor init`. |
| `all-artifacts` | `true` | Scan every image the blueprint can use. Set `false` to scan only the images of the context. |
| `publish-issue` | `true` | Create or update the findings issue and post to Slack. Set `false` to make only the reports. |
| `artifact-name` | `vulnerability-report` | Name of the artifact. Give each call in one run its own name. |

### Results

The artifact has one directory for each ref with `vulnerability-report.md`, `vulnerability-report.json.gz` (the Grype output for every image, with every severity), and a copy of the OpenVEX file. The report gives the scan date, the Grype version, the build date of the vulnerability database, and the digest of the BOM. A result is true on the date of the scan only.

The findings issue is in the calling repository and is titled "Image vulnerability findings: `owner/name`", after the scanned repository. A caller that scans several repositories gets one issue for each, and MUST give each call its own `artifact-name` when the calls are in one run. The issue has one row for each image, with the IDs at the limit; the report names the packages. The workflow updates it on each run, so do not edit its text. Slack gets a message only for a finding that the issue has not listed before. Without the Slack secret, the workflow posts nothing, and it posts the findings on the first run that has the secret.

### Parent blueprints

An image is left out when the `dependencies` graph of the BOM reaches it from a parent blueprint, which is an `oci://` source, or from a parent of that parent. An image that the blueprint and a parent both name is left out when the BOM has one component for it, and scanned when the digests differ. No report covers them unless you also scan each parent at that digest. A scan of the parent's `main` can hold other images than the version that the blueprint pins. The report and `findings.json` name each parent with its tag and digest and give the number of images left out. A blueprint that adds no image gets a report with no findings. The run fails when the BOM has a parent and no graph entry for it.

An image that cannot be scanned is listed as not scanned, and the run fails after it writes the reports. A finding does not fail the run.

### OpenVEX

For a caller that scans itself, the workflow reads `security/vex.openvex.json` of each ref. For another repository, it reads `security/vex/<repo name>.openvex.json` of the caller at the commit of the run, such as `security/vex/core.openvex.json`, and ignores the files of the scanned repository. Without that file, no statement applies. An invalid file fails the run. The report lists each finding that a statement removes, and each statement that is older than 6 months.

- Name the image with its digest, as `docker.io/openebs/kubectl@sha256:<digest>` or as a `pkg:oci` purl with `repository_url`. The digest is the `SHA-256` hash of the image in the BOM.
- A `not_affected` statement needs a `justification` and an `impact_statement`.
- Grype reports some vulnerabilities with a GHSA ID. A statement that names only the CVE ID does not remove such a finding, so add the GHSA ID to `vulnerability.aliases`.

Docker Hub limits anonymous pulls for each IP address. The workflow retries a rate-limited pull, and lists the image as not scanned when the limit stays.

## Renovate preset

Extend the preset at a release tag:

```json
{
  "extends": ["github>windsorcli/.github//renovate/default#v1.0.0"]
}
```

Renovate applies the preset rules first and the `packageRules` of the repository after them, so a repository rule can undo a preset rule. A repository rule that sets `enabled: true` for minor updates MUST NOT match `release/**` branches. A repository rule that sets `pinDigests: true` for the `github-actions` manager also pins `uses-with` inputs, so the repository MUST set `pinDigests: false` for that `depType` after it.

A repository with patch lines sets `baseBranchPatterns`, which replaces the value in the preset. Each patch line takes patch and digest updates, Terraform provider patches included, on any day. It also takes minor updates of this repository and [the latest Windsor CLI](#windsor-cli-pin). Except for a CLI commit pin, the preset merges no patch line update itself: a repository that wants this adds an `automerge` rule after its review rules. That rule MUST set `matchUpdateTypes` without `major`, or it merges a major Windsor CLI release with no person. A maintainer backports a major update of this repository.

### Windsor CLI pin

The preset moves a Windsor CLI pin that has the comment `# renovate: windsor-cli` on the line above it. It reads the `ref:` input of `windsorcli/action` in `.github/workflows/`, and an `ARG NAME=<pin>` line in a `Dockerfile` or `*.Dockerfile`. A pin with no comment does not move.

On `main` and on each patch line, pin a 40-character commit SHA of `windsorcli/cli` `main`:

```yaml
      - uses: windsorcli/action@<action-sha> # main
        with:
          # renovate: windsor-cli
          ref: 8043f8d3b0e6a7441a927b6a424313ed0e640ddc
```

In a release, pin an exact version:

```dockerfile
# renovate: windsor-cli
ARG WINDSOR_VERSION=v0.10.3
```

A commit pin follows `windsorcli/cli` `main`, on a patch line too, because a patch line always works with the latest CLI. Renovate opens or updates one PR per branch for all of them only before 4am in the repository's `timezone` (UTC by default), with no release age, and GitHub auto-merge merges it when CI passes. A PR that merges inside that window can be followed by a second one. A PR that falls behind a branch that must be up to date waits for the next window.

The repository MUST allow auto-merge, or the commit PR can stay open while `cli` `main` moves.

A repository rule that sets `schedule` on `release/**` MUST NOT match the `windsor-cli-pin` `depType`, or it replaces that window.

A version pin follows the CLI releases. On `release/**`, one PR moves it to the latest release, minor and major included, and the preset does not merge it. A `packageRules` entry of the repository that sets `separateMajorMinor: true` on `release/**` MUST NOT match the `windsor-cli-pin` `depType`, or Renovate opens more than one PR.

When a repository makes a release:

1. Replace each commit pin with a CLI release that has what the repository needs, and merge that change.
2. Publish the release. A patch line from its tag starts with the version.
3. Put the commit pins back on `main` and on the patch line: the new one after a minor release, or the released one after a patch release.

Before you add the comment:

- For a commit pin, run each CI job that uses the CLI on PRs to `main` and to `release/**`, and make it a required check on each of those branches. GitHub auto-merge ignores a check that is not required, so the PR can merge while that job still runs or after it fails.
- A commit pin needs a `windsorcli/action` that contains commit `f4a69b1`, because an older one cannot build from a commit SHA.
- Remove a `customManagers` entry of the repository that reads the same pin, or Renovate finds it twice.
- `config:recommended` ignores `**/tests/**`. For a pin in such a folder, set `ignorePaths` without that entry.

## Releases

A repository pins a release of this repository by tag and SHA. A change that makes each caller change, such as a new required secret or a removed workflow, is a major release. Tags are immutable.
