#!/usr/bin/env bash
# CI gate runner shared by action.yml and direct CI shell usage.
# Reads configuration from environment variables so it is directly testable outside GitHub Actions.
# Exit codes:
#   configuration errors (bad mode/boolean/runner, missing pack/stamp/base/workspace): always exit 2,
#     even when INPUT_BLOCK_ON_FAIL=false, and report verdict=INCONCLUSIVE
#   audit verdicts: raw exit 0 (calibrated) or 2 (not calibrated / runtime error)
#   verify verdicts: raw exit 0 (VERIFIED), 1 (REFUTED), or 2 (INCONCLUSIVE)
#   verifier verdicts follow INPUT_BLOCK_ON_FAIL: exits raw exit when true, else exits 0
set -u

MODE_INPUT="${INPUT_MODE:-verify}"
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
UPLOAD_SARIF="${INPUT_UPLOAD_SARIF:-false}"
SARIF_FILE="${INPUT_SARIF_FILE:-envcert.sarif}"
OUT="${INPUT_OUT:-envcert-report.json}"
ADVISORY="${ADVISORY:-false}"
BLOCK_ON_FAIL="${BLOCK_ON_FAIL:-false}"
UPLOAD_SARIF="${UPLOAD_SARIF:-false}"

abspath() {
  python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$1"
}

ABS_OUT="$(abspath "$OUT")"
ABS_MD="${ABS_OUT%.json}.md"
ABS_SARIF="$(abspath "$SARIF_FILE")"

emit_outputs() {
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    {
      printf 'verdict=%s\n' "$1"
      printf 'raw-exit-code=%s\n' "$2"
      printf 'exit-code=%s\n' "$3"
      printf 'report-path=%s\n' "$4"
      printf 'markdown-path=%s\n' "$5"
      printf 'sarif-path=%s\n' "$6"
    } >> "$GITHUB_OUTPUT"
  fi
}

fail_config() {
  local msg="$1"
  echo "envcert CI: $msg" >&2
  echo "::error::envcert CI: $msg" >&2
  emit_outputs "INCONCLUSIVE" "2" "2" "$ABS_OUT" "$ABS_MD" "$ABS_SARIF"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    {
      printf '\n### EnvCert configuration error\n\n'
      printf -- '- %s\n' "$msg"
      printf -- '- Verdict: `INCONCLUSIVE` · raw exit: `2` · effective exit: `2` (configuration errors always fail closed)\n\n'
    } >> "$GITHUB_STEP_SUMMARY"
  fi
  exit 2
}

check_bool() {
  case "$2" in
    true|false) ;;
    *) fail_config "$1 must be 'true' or 'false' (got '$2')" ;;
  esac
}

check_bool "INPUT_ADVISORY" "$ADVISORY"
check_bool "INPUT_BLOCK_ON_FAIL" "$BLOCK_ON_FAIL"
check_bool "INPUT_UPLOAD_SARIF" "$UPLOAD_SARIF"

case "$RUNNER" in
  local|docker) ;;
  *) fail_config "INPUT_RUNNER must be 'local' or 'docker' (got '$RUNNER')" ;;
esac

case "$MODE_INPUT" in
  audit) MODE="audit" ;;
  verify|verify-workspace) MODE="verify-workspace" ;;
  git|verify-git) MODE="verify-git" ;;
  *) fail_config "INPUT_MODE must be 'audit', 'verify' (alias verify-workspace), or 'git' (alias verify-git); got '$MODE_INPUT'" ;;
esac

if [ -z "$PACK" ] || [ ! -d "$PACK" ]; then
  fail_config "INPUT_PACK directory not found ('$PACK')"
fi

if [ "$MODE" = "audit" ]; then
  if [ ! -d "$WORKSPACE" ]; then
    fail_config "INPUT_WORKSPACE directory not found ('$WORKSPACE')"
  fi
else
  if [ "$ADVISORY" != "true" ]; then
    if [ -z "$STAMP" ]; then
      fail_config "INPUT_STAMP is required for non-advisory verify (run envcert stamp, or set advisory: true for unstamped pilot mode)"
    fi
    if [ ! -f "$STAMP" ]; then
      fail_config "INPUT_STAMP file not found: '$STAMP'"
    fi
  fi
  if [ "$MODE" = "verify-workspace" ]; then
    if [ ! -d "$WORKSPACE" ]; then
      fail_config "INPUT_WORKSPACE directory not found ('$WORKSPACE')"
    fi
    if [ -n "$BASE_WORKSPACE" ] && [ ! -d "$BASE_WORKSPACE" ]; then
      fail_config "INPUT_BASE_WORKSPACE directory not found ('$BASE_WORKSPACE')"
    fi
  else
    if [ -z "$BASE" ]; then
      fail_config "INPUT_BASE is required when mode is git/verify-git"
    fi
  fi
fi

mkdir -p "$(dirname "$ABS_OUT")" "$(dirname "$ABS_SARIF")"

args=(--pack "$PACK" "--runner" "$RUNNER" "--out" "$ABS_OUT" "--sarif" "$ABS_SARIF" "--markdown" "$ABS_MD")
if [ -n "$IMAGE" ]; then
  args+=(--image "$IMAGE")
fi

if [ "$MODE" = "audit" ]; then
  rc=0
  envcert audit "${args[@]}" --workspace "$WORKSPACE" || rc=$?
else
  if [ "$ADVISORY" = "true" ]; then
    args+=(--advisory)
  else
    args+=(--stamp "$STAMP")
  fi
  if [ "$MODE" = "verify-workspace" ]; then
    args+=(--workspace "$WORKSPACE")
    if [ -n "$BASE_WORKSPACE" ]; then
      args+=(--base-workspace "$BASE_WORKSPACE")
    fi
  else
    args+=(--repo "$REPO" "--base" "$BASE" "--head" "$HEAD")
    if [ -n "$PATCH" ]; then
      args+=(--patch "$PATCH")
    fi
  fi
  rc=0
  envcert verify "${args[@]}" || rc=$?
fi

VERDICT="$(python3 - "$MODE" "$ABS_OUT" "$rc" <<'PY'
import json
import sys

mode, path, raw_rc = sys.argv[1], sys.argv[2], int(sys.argv[3])
doc = {}
try:
    with open(path, encoding="utf-8") as fh:
        loaded = json.load(fh)
    if isinstance(loaded, dict):
        doc = loaded
except (OSError, ValueError):
    pass

if mode == "audit":
    calibrated = doc.get("calibrated")
    if isinstance(calibrated, bool):
        print("CALIBRATED" if calibrated else "NOT_CALIBRATED")
    else:
        print("CALIBRATED" if raw_rc == 0 else "NOT_CALIBRATED")
else:
    verdict = doc.get("verdict")
    if verdict in ("VERIFIED", "REFUTED", "INCONCLUSIVE"):
        print(verdict)
    elif raw_rc == 0:
        print("VERIFIED")
    elif raw_rc == 1:
        print("REFUTED")
    else:
        print("INCONCLUSIVE")
PY
)"

EFFECTIVE_RC="$rc"
if [ "$BLOCK_ON_FAIL" != "true" ]; then
  EFFECTIVE_RC=0
fi

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    if [ -f "$ABS_MD" ]; then
      cat "$ABS_MD"
      printf '\n'
    fi
    printf '\n### Raw envcert exit code: %s (block_on_fail=%s)\n\n' "$rc" "$BLOCK_ON_FAIL"
    printf -- '- Verdict: `%s` · effective exit code: `%s`\n' "$VERDICT" "$EFFECTIVE_RC"
  } >> "$GITHUB_STEP_SUMMARY"
fi

emit_outputs "$VERDICT" "$rc" "$EFFECTIVE_RC" "$ABS_OUT" "$ABS_MD" "$ABS_SARIF"

echo "envcert ci_gate: mode=$MODE verdict=$VERDICT raw_exit=$rc exit=$EFFECTIVE_RC block_on_fail=$BLOCK_ON_FAIL"

exit "$EFFECTIVE_RC"
