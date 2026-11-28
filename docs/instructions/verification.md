# Verification

## Source checks

`scripts/validate` is the hermetic Tier 1 commit gate for managed configuration, deployment coverage, hooks, Markdown links, skills, and offline script checks. New deterministic regression suites must be reachable from this command, use declared offline dependencies, and avoid live network calls or mutable host CLI probes. Reproduce the relevant source and Git layout when testing path resolution.

`scripts/validate-host` is the Tier 2 host and network integration gate. Run it after changing pinned external archives (`home/.chezmoiexternal.toml`), modifying CLI skills, or upgrading installed CLIs to verify live GitHub archive extraction, installed CLI `--help` contracts (`validate-skills.rb --host-clis`), and `scripts/check-skill-versions`.

Both gates use temporary destinations and synthetic runtime inputs; neither proves live deployment, real project builds, GUI behavior, or Agent instruction loading.

## Deployment and activation

After applying configuration, reconcile the selected live targets with `scripts/deploy status TARGET...` (or the `scripts/check-home home|agent-policy TARGET...` shim), including missing files, symlink destinations, nested skill extras, and intended modes, then validate the affected real consumer. Supply explicit non-secret targets as required by the [deployment check](../lifecycle.md#validate).

Check a shell helper's resolved executable and required options in a fresh login shell. Report unresolved deployment or activation per target; a blocked check does not establish a clean result for its scope.

For Agent instruction or skill changes, run the affected runtime loading checks. Distinguish structural and CLI validation from evidence that a new session loaded the intended instructions.
