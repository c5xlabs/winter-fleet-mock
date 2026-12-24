#!/usr/bin/env bash
# The quick static checks a change must pass before it is verified: formatting, lint, types and prose. The merge
# gate (scripts/ci-gate.sh) runs them too, with the tests.
#
# Reports only: it changes no file. Every check runs even after one fails, and the summary comes last.
#
# Invoke as `mise run check:build` or `./scripts/check-build.sh`.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
export NO_COLOR=1

total=0
failed=0
summary=""

# check <name> <how to fix it> <command...>
check() {
  local name="$1" fix="$2" output
  shift 2
  total=$((total + 1))
  if output="$("$@" 2>&1 </dev/null)"; then
    summary+="ok    $name"$'\n'
    return
  fi
  failed=$((failed + 1))
  summary+="FAIL  $name"$'\n'"      fix: $fix"$'\n'
  printf '\n==> %s failed; the end of its output:\n' "$name"
  tail -n 30 <<<"$output" | tail -c 1500
}

check "ruff format" "mise run format" mise x -- uv run ruff format --check .
check "ruff lint" "mise x -- uv run ruff check --fix . ; edit what remains, then: mise run lint" mise run lint
check "types" "edit the lines listed, then: mise run typecheck" mise run typecheck
check "prose lint" "reword the lines listed, then: mise run process-ref-lint" \
  mise run process-ref-lint -- --minAlertLevel=error

printf '\n==> check-build summary\n%s' "$summary"
if [ "$failed" -gt 0 ]; then
  echo "$failed of $total checks failed."
  exit 1
fi
echo "All $total checks passed."
