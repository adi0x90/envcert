#!/usr/bin/env bash
# CI gate runner shared by action.yml and direct CI shell usage.
# Reads configuration from environment variables so it is directly testable outside GitHub Actions.
# Exit codes:
#   always writes a report and appends markdown to GITHUB_STEP_SUMMARY (if set)
#   when INPUT_BLOCK_ON_FAIL != "true": exits 0 (advisory default) while recording raw exit in summary
#   when INPUT_BLOCK_ON_FAIL == "true": propagates envcert exit code (0 verified, 1 refuted, 2 inconclusive/error)
set -u

MODE="${INPUT_MODE:-verify}"
PACK="${INPUT_PACK:-}"
STAMP="${INPUT_STAMP:-}"
WORKSPACE="${INPUT_WORKSPACE:-.}"
BASE_WORKSPACE="${INPUT_BASE_WORKSPACE:-}"
REPO="${INPUT_REPO:-.}"
BASE="${INPUT_BASE:-}"
HEAD="${INPUT_HEAD:-WORKTREE}"
PATCH="${INPUT_PATCH:-}"
RUNNER="${INPUT_RUNNER:-local}"
IMAGE="${INPUT_IMAGE:-}"
ADVISORY="${INPUT_ADVISORY:-false}"
BLOCK_ON_FAIL="${INPUT_BLOCK_ON_FAIL:-false}"
SARIF_FILE="${INPUT_SARIF_FILE:-envcert.sarif}"
OUT="${INPUT_OUT:-envcert-report.json}"

if [ -z "$PACK" ]; then
  echo "envcert CI: INPUT_PACK is required" >&2
  exit 2
fi

args=(--pack "$PACK" "--out" "$OUT" "--sarif" "$SARIF_FILE" "--markdown" "${OUT%.json}.md")

if [ "$MODE" = "audit" ]; then
  rc=0
  envcert audit "${args[@]}" || rc=$?
else
  if [ "$ADVISORY" = "true" ]; then
    args+=(--advisory)
  elif [ -n "$STAMP" ]; then
    args+=(--stamp "$STAMP")
  else
    echo "envcert CI: INPUT_STAMP required for non-advisory verify" >&2
    exit 2
  fi
  args+=(--runner "$RUNNER")
  if [ -n "$IMAGE" ]; then args+=(--image "$IMAGE"); fi
  if [ -n "$WORKSPACE" ] && [ "$MODE" != "git" ]; then
    args+=(--workspace "$WORKSPACE")
    if [ -n "$BASE_WORKSPACE" ]; then args+=(--base-workspace "$BASE_WORKSPACE"); fi
  else
    if [ -z "$BASE" ]; then
      echo "envcert CI: INPUT_BASE required when MODE=git" >&2
      exit 2
    fi
    args+=(--repo "$REPO" --base "$BASE" --head "$HEAD")
    if [ -n "$PATCH" ]; then args+=(--patch "$PATCH"); fi
  fi
  rc=0
  envcert verify "${args[@]}" || rc=$?
fi

if [ -n "${GITHUB_STEP_SUMMARY:-}" ] && [ -f "${OUT%.json}.md" ]; then
  {
    printf '\n### Raw envcert exit code: %s (block_on_fail=%s)\n\n' "$rc" "$BLOCK_ON_FAIL"
  } >> "$GITHUB_STEP_SUMMARY"
fi

echo "envcert ci_gate: mode=$MODE raw_exit=$rc block_on_fail=$BLOCK_ON_FAIL"

if [ "$BLOCK_ON_FAIL" = "true" ]; then
  exit "$rc"
fi
exit 0
