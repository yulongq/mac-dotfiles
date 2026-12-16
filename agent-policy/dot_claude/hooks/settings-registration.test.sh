#!/usr/bin/env bash
# Registration test for the Claude hooks subtree in
# .chezmoitemplates/claude/settings.json.
# The script tests in this directory prove hook behavior; this test proves the
# managed settings still register each hook with the intended matcher and
# deployed command. The modify template replaces the whole top-level
# "hooks" key with the template value, so the template subtree is the deployed
# end state. Template directives only appear outside the hooks subtree, so the
# test blanks {{...}} spans and parses the rest as JSON.
# Run: bash settings-registration.test.sh
# CLAUDE_SETTINGS_TEMPLATE overrides the template path for fixture tests.

set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
TEMPLATE="${CLAUDE_SETTINGS_TEMPLATE:-$HERE/../../.chezmoitemplates/claude/settings.json}"

if [ ! -r "$TEMPLATE" ]; then
  echo "cannot find settings template at $TEMPLATE" >&2
  exit 1
fi

PASS=0
FAIL=0

check() {
  local desc="$1" ok="$2"
  if [ "$ok" = true ]; then
    printf '  ok   %s\n' "$desc"
    PASS=$((PASS + 1))
  else
    printf '  FAIL %s\n' "$desc"
    FAIL=$((FAIL + 1))
  fi
}

HOOKS_JSON=$(perl -ne 'next if /^\s*\{\{.*\}\}\s*$/; s/\{\{.*?\}\}/BLANKED/g; print' "$TEMPLATE" | jq '.hooks' 2>/dev/null)
if [ -z "$HOOKS_JSON" ] || [ "$HOOKS_JSON" = "null" ]; then
  echo "FAIL: template did not parse to JSON with a hooks key" >&2
  exit 1
fi

expect_registration() {
  local event="$1" matcher="$2" command="$3" ok
  ok=$(jq --arg e "$event" --arg m "$matcher" --arg c "$command" '
    [.[$e][]? | select((.matcher // "") == $m) | .hooks[]?
     | select(.command == $c and .type == "command")]
    | length == 1' <<<"$HOOKS_JSON")
  check "$event matcher=${matcher:-<none>} registers $command as type=command" "$ok"
}

section() {
  printf '\n== %s ==\n' "$1"
}

# Mirror the installer's exact command, home-dir span blanked as above, so
# `herdr integration install claude` finds this entry instead of adding a second.
HERDR_HOOK="bash 'BLANKED/.claude/hooks/herdr-agent-state.sh' session"
# Mirror `rex skill setup`'s exact commands so Rex recognizes them in place.
REX_SESSION_HOOK="/bin/sh -c 'rex __internal session-start --agent claude 2>/dev/null || true'"
REX_PROMPT_HOOK="/bin/sh -c 'rex __internal prompt-submit --agent claude 2>/dev/null || true'"
# Vendor-owned tldraw-offline subagent context hook, home-dir span blanked as above.
TLDRAW_HOOK="node 'BLANKED/skills/tldraw-offline/inject-server-context.mjs' SubagentStart"

section "registered end state"
expect_registration PreToolUse "Edit|Write" "~/.claude/hooks/pre-edit-warn-chezmoi.sh"
expect_registration PostToolUse "Bash" "~/.claude/hooks/post-bash-scan-secrets.sh"
expect_registration PostToolUseFailure "Bash" "~/.claude/hooks/post-bash-scan-secrets.sh"
expect_registration PreCompact "" "~/.claude/hooks/pre-compact-instructions.sh"
expect_registration SessionStart "^(startup|resume|clear|compact|fork)$" "$HERDR_HOOK"
expect_registration SessionStart "" "$REX_SESSION_HOOK"
expect_registration SubagentStart "tldraw-offline" "$TLDRAW_HOOK"
expect_registration UserPromptSubmit "" "$REX_PROMPT_HOOK"
check "event/matcher/command tuples are unique" "$(jq '
  [to_entries[] | .key as $event | .value[] | (.matcher // "") as $matcher
   | .hooks[] | [$event, $matcher, .command]]
  | length == (unique | length)' <<<"$HOOKS_JSON")"

check "PreToolUse only registers the managed-file warning" "$(jq '
  [.PreToolUse[].hooks[]] | length == 1' <<<"$HOOKS_JSON")"

section "registered command -> source script"
while IFS= read -r cmd; do
  # Herdr, Rex, and tldraw-offline own the hook commands they register, so no executable_ source deploys them.
  [ "$cmd" = "$HERDR_HOOK" ] || [ "$cmd" = "$REX_SESSION_HOOK" ] || [ "$cmd" = "$REX_PROMPT_HOOK" ] || [ "$cmd" = "$TLDRAW_HOOK" ] && continue
  base="${cmd##*/}"
  # Only an executable_ source deploys as an executable hook; a plain source
  # deploys 0644 and a *.test.* name is chezmoi-ignored, so both would register
  # a command that cannot run.
  src="$HERE/executable_$base"
  check "executable source exists for $cmd" "$([ -r "$src" ] || [ -r "$src.tmpl" ] && echo true || echo false)"
  case "$cmd" in
    "~/.claude/hooks/"*) : ;;
    *) check "command path $cmd is under ~/.claude/hooks/" false ;;
  esac
done < <(jq -r '.[][]?.hooks[]?.command' <<<"$HOOKS_JSON")

section "source script -> registration"
for src in "$HERE"/executable_pre-* "$HERE"/executable_post-*; do
  [ -e "$src" ] || continue
  base="$(basename "$src")"
  base="${base#executable_}"
  base="${base%.tmpl}"
  ok=$(jq --arg c "~/.claude/hooks/$base" \
    '[.[][]?.hooks[]? | select(.command == $c)] | length >= 1' <<<"$HOOKS_JSON")
  check "$base is registered" "$ok"
done

printf '\n=== %d passed, %d failed ===\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
