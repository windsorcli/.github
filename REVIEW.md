# Review rules

Other windsorcli repositories call the workflows in `.github/workflows` and extend `renovate/default.json`. A fault here reaches all of them.

Report as important:

- A job that gets more permissions than it needs, or a caller that has to grant more than before.
- A job with a write token that runs a model, or that runs code or a script from a PR. The local path in `claude-code-review.yaml` is a decision, so do not report it. The same is true for `security-events: write` in the review job of `claude-review.yaml`, as long as the step that runs the model does not get the token.
- An expression with text from an event, such as a branch name or a title, inside a `run:` script.
- An action, image, or tool without a pinned SHA or digest.
- A new required input, secret, or permission, or a renamed workflow, job, or output. It makes each caller change, so the PR needs the `breaking` label.
- A Renovate rule that lets a major update merge without a person, or that changes what reaches a `release/**` branch.
- A script that hides a failure, so that the run passes.

Report as a nit: a README table that no longer matches the inputs, secrets, or permissions of a workflow.

Do not report the style of YAML or Python.
