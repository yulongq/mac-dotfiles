# mac-dotfiles

Personal development environment for Apple Silicon macOS, managed with chezmoi. This repository defines shell, editor, terminal, Git, developer-tool, and Agent configuration, with explicit ownership and repeatable validation.

`home/` is the default chezmoi source through `.chezmoiroot`. Agent instructions, hooks, and settings live in `agent-policy/` and are configured separately for each host. Configuration application is separate from package installation, account setup, and application data.

The environment uses Zsh with YAML-defined abbreviations and pinned plugin archives, asdf for selected runtimes, `~/.npm-global` for npm CLIs, `~/.pathrc` for local toolchains, and the 1Password SSH agent. LazyVim, Ghostty, kitty, and tmux provide the editor and terminal workspace. Software updates are explicit operator actions.

## Deploy selected targets

Run `scripts/deploy list` in this checkout to find tool names. Give `status`, `diff`, and `apply` the same arguments; pass `--backup-dir PATH` (outside the checkout) to `apply` to snapshot replaced non-secret files before writing. This example selects one dotfile, the kitty configuration, and the execution mode of two agents.

```sh
scripts/deploy status .gitignore_global kitty claude=sandbox pi=host
scripts/deploy diff .gitignore_global kitty claude=sandbox pi=host
scripts/deploy apply --backup-dir /tmp/dotfiles-backup .gitignore_global kitty claude=sandbox pi=host
```

Use an agent name such as `codex` to deploy its baseline CLI configuration. Use `codex=host` by itself to switch only its execution policy. To rebuild the baseline with a particular mode, list both selectors. Opt-in selectors cover the remaining managed surfaces (`bin`, `claude-account`, `codex-desktop`, `codex-browser`, and `skills`). `scripts/check-home` and `scripts/install-skills` remain thin shims over `scripts/deploy`. The [agent deployment instructions](agent-policy/README.md#execution-modes) describe the covered operations and the fresh-session checks for each tool.

## Layout

| Path | Responsibility |
| --- | --- |
| `home/` | Deployable chezmoi source, organized by destination path |
| `home/.chezmoidata/` | Structured inputs, including the abbreviation YAML |
| `packages/` | Homebrew and language-package declarations |
| `maintenance/` | Upstream sources, review cursors, and pending adoption decisions |
| `.agents/skills/` | Repository workflows, shared with Claude Code through `.claude/skills` |
| `tests/` | Isolated rendering, shell, and lifecycle checks |
| `scripts/` | Validation, live-target check, and skill-rebuild entry points |
| `agent-policy/` | Independently configured Agent instructions, settings, hooks, and exact skill registry |
| `docs/` | Environment setup, ownership, and configuration lifecycle |
| `LESSONS.md` | Verified failure mechanisms and the checks that prevent them |
| `licenses/` | Third-party license notices |

## Validate

Install the [validation prerequisites](docs/setup.md#install-tools), then run the hermetic offline commit gate from the checkout root:

```sh
scripts/validate
```

`scripts/validate` (Tier 1) requires no network access and no third-party Agent CLIs on `PATH`. It renders into unique temporary homes with externals excluded, checks repeated application for drift, parses shell/config syntax, verifies PATH selection with synthetic runtimes and abbreviation loading with the installed zsh-abbr, asserts complete disjoint target coverage in `scripts/deploy`, runs the Claude Code hook/statusline scripts and Codex hook contracts, verifies Seatbelt confinement, HTTP MCP transport, and runtime adapter contracts for `scripts/eval-instructions` with synthetic CLIs, verifies Markdown links across the repository, exercises Agent modifier preservation/edge cases, and runs offline skill frontmatter, link, and script checks (`validate-skills.rb --scripts`).

Run the live host and network integration check after upgrading installed CLIs, editing skills, or updating pinned external archives:

```sh
scripts/validate-host
```

`scripts/validate-host` (Tier 2) runs `scripts/validate` plus live GitHub pinned-archive extraction and real Zsh plugin loading (`tests/host/test_externals.py`), installed host CLI contract probes (`validate-skills.rb --host-clis`), and live skill CLI version checks (`scripts/check-skill-versions`). Neither tier starts agents, installs packages, accesses real private environment files, or switches the active chezmoi source; runtime-selection tests do not substitute for Java/Node/project builds or GUI acceptance.

Enable validation before pushes from this checkout with `git config --local core.hooksPath .githooks`. Inspect any existing local hook selection before replacing it. The hook runs `scripts/validate` from an isolated archive of each distinct commit targeted by the pushed refs and aborts the push if a check fails. Ref deletions and tags that do not target commits have no source snapshot to check.

Historical Agent tasks and their measurement boundaries are recorded in the [workflow baseline](docs/agent-workflows.md). Its read-only collector (`scripts/measure-agent-workflows`) measures existing session records without replaying actions or claiming instruction improvements, while [confined instruction trials](docs/agent-workflows.md#confined-instruction-trials) (`scripts/eval-instructions`) run isolated A/B evaluations of candidate instructions under macOS Seatbelt.

## Repository workflows

Use [apply-config](.agents/skills/apply-config/SKILL.md) to preview or apply this repository's selected configuration and verify the actual consumers. For example, ask `$apply-config apply the shell configuration`, or `$apply-config preview the Codex settings without writing them`. Ordinary home configuration and explicitly selected Agent targets have separate deployment scopes.

Use [review-upstreams](.agents/skills/review-upstreams/SKILL.md) to extract lessons from the two recorded sources and assess what fits this environment. For example, ask `$review-upstreams check recent changes and explain what we can learn from them`. A review explains the problems, mechanisms, and local relevance; useful learning can require no configuration change. Implementing selected adaptations or applying them locally follows the requested scope.

The skills stay in this checkout, support automatic discovery, and can also be invoked by name. Validate their structure, links, and CLI contracts with:

```sh
ruby agent-policy/dot_agents/exact_skills/scripts/validate-skills.rb --root .agents/skills --smoke
```

## Edit abbreviations

Edit [home/.chezmoidata/abbreviations.yaml](home/.chezmoidata/abbreviations.yaml). Keep entries under `abbreviations → category → name`, with `command` and `description` fields. chezmoi renders [the Zsh template](home/dot_config/zsh-abbr/abbreviations.zsh.tmpl) during preview and application; no generated Zsh file or separate generator is maintained in Git. Commands retain literal variables, quotes, and shell operators until used.

With the shell configuration installed, preview and apply just the abbreviation target:

```sh
chezmoi --source "$PWD" --refresh-externals=never diff --exclude=encrypted,scripts ~/.config/zsh-abbr/abbreviations.zsh
chezmoi --source "$PWD" --refresh-externals=never apply --exclude=encrypted,scripts ~/.config/zsh-abbr/abbreviations.zsh
```

Open a new shell to load additions, edits, and removals. The installed `reload-abbr` helper performs the apply command and reminds you to start a fresh shell. Add permanent entries to the YAML: interactive `abbr` edits change the generated destination and are overwritten by apply.

## Set up and manage

From this checkout, inspect a selected target without changing it:

```sh
chezmoi --source "$PWD" --refresh-externals=never diff --exclude=encrypted,scripts ~/.zshrc
```

Follow [environment setup](docs/setup.md) to install prerequisites, configure the selected applications, and verify actual shell, editor, and project behavior. On an existing machine, account for symlink ownership and unmanaged directory contents before applying a configuration group.

The [configuration lifecycle](docs/lifecycle.md) covers selecting this checkout as the default source, adding a target, validating changes, applying a selected target, stopping management, and destroying a retired target. Deployment commands still select the intended source explicitly because Agent policy is a separate source.

Review candidate changes from the sources declared in `maintenance/upstreams.toml` using the [upstream adoption procedure](docs/lifecycle.md#review-upstream-changes). This repository records the intended personal configuration, including deliberate differences from those sources.

`packages/Brewfile` declares selected Homebrew-owned tools. `~/Brewfile` links to this package declaration. After reviewing package ownership, `brew bundle --no-upgrade --file packages/Brewfile` installs missing declarations; the `bb` helper performs the same operation. Unlisted packages are not removal candidates. Vendor-installed apps and language toolchains follow [their declared installation and update owners](docs/ownership.md).
