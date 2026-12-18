#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-status}"
REPO_ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
REPO_SKILL="$REPO_ROOT/skills/multi-model-mode"
REPO_RULE="$REPO_ROOT/rules/machine-safety.md"

LOCAL_CONFIG_ROOT="${HOME}/.gemini/config"
LOCAL_SKILL="${LOCAL_CONFIG_ROOT}/skills/multi-model-mode"
LOCAL_RULE="${LOCAL_CONFIG_ROOT}/rules/machine-safety.md"
BACKUP_BASE="${HOME}/Backups"

copy_tree_clean() {
  local src="$1"
  local dst="$2"
  mkdir -p "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' "$src/" "$dst/"
  else
    cp -R "$src/." "$dst/"
    find "$dst" -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' | while read -r p; do
      mv "$p" "${BACKUP_BASE}/" 2>/dev/null || true
    done
  fi
}

invoke_privacy_check() {
  local root_dir="$1"
  python3 - "$root_dir" <<'PY'
import os, re, sys
root = sys.argv[1]
pat = re.compile(
    r'sk-[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]+|ghp_[A-Za-z0-9]+|AIza[0-9A-Za-z\-_]{20,}|'
    r'agt_codex_(?!dummy|test|fake|DO_NOT_LEAK|example|placeholder|leak_should)[A-Za-z0-9._-]{24,}|'
    r'adm_sc_(?!dummy|test|fake|FAKE|example|placeholder)[A-Za-z0-9._-]{24,}|'
    r'@(?:qq|gmail|163|2925)\.com|ddwapi|dpdns\.org|'
    r'C:\\Users\\(?!demo\b|username\b|<)[^\\"\'\s]+'
)
hits = []
for dp, dn, fns in os.walk(root):
    dn[:] = [d for d in dn if d not in ('.git', '__pycache__')]
    for fn in fns:
        if fn in ('sync.ps1', 'sync.sh') or fn.endswith(('.pyc', '.pyo')):
            continue
        fp = os.path.join(dp, fn)
        try:
            with open(fp, encoding='utf-8', errors='replace') as fh:
                for idx, line in enumerate(fh, 1):
                    if pat.search(line):
                        hits.append(f"{os.path.relpath(fp, root)}:{idx}")
        except OSError:
            pass
if hits:
    print("[privacy] WARNING: potential personal paths/secrets detected (matched content omitted):", file=sys.stderr)
    for h in hits:
        print(f"  {h}", file=sys.stderr)
    sys.exit(1)
print("[privacy] Clean (no personal paths or tokens detected).")
PY
}

case "$ACTION" in
  install)
    TS="$(date +%Y%m%d-%H%M%S)"
    BAK_DIR="${BACKUP_BASE}/multi-model-mode-sync-${TS}"
    if [ -d "$LOCAL_SKILL" ] || [ -f "$LOCAL_RULE" ]; then
      mkdir -p "$BAK_DIR/rules"
      [ -d "$LOCAL_SKILL" ] && copy_tree_clean "$LOCAL_SKILL" "$BAK_DIR/skills/multi-model-mode"
      [ -f "$LOCAL_RULE" ] && cp "$LOCAL_RULE" "$BAK_DIR/rules/machine-safety.md"
      echo "[backup] Backed up existing local files to $BAK_DIR"
    fi
    copy_tree_clean "$REPO_SKILL" "$LOCAL_SKILL"
    mkdir -p "$(dirname "$LOCAL_RULE")"
    cp "$REPO_RULE" "$LOCAL_RULE"
    chmod +x "$LOCAL_SKILL/scripts/mmm-block" "$LOCAL_SKILL/scripts/hooks/mmm-hook" "$LOCAL_SKILL/scripts/hooks/reference-transaction" 2>/dev/null || true
    echo "[install] Installed skill -> $LOCAL_SKILL"
    echo "[install] Installed rule  -> $LOCAL_RULE"
    python3 "$LOCAL_SKILL/scripts/mmm-block" install-hooks
    echo "[done] Installation complete."
    ;;
  pull-local)
    [ -d "$LOCAL_SKILL" ] || { echo "Local skill not found: $LOCAL_SKILL" >&2; exit 1; }
    copy_tree_clean "$LOCAL_SKILL" "$REPO_SKILL"
    [ -f "$LOCAL_RULE" ] && cp "$LOCAL_RULE" "$REPO_RULE"
    echo "[pull-local] Synced local skill & rule into repo."
    if ! invoke_privacy_check "$REPO_ROOT"; then
      echo "[pull-local] Review flagged file:line locations above before git commit / push." >&2
    fi
    git -C "$REPO_ROOT" status -s || true
    ;;
  test)
    TMP_UI_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mmm-live-ui-test-XXXXXX")"
    trap '[ -n "${TMP_UI_DIR:-}" ] && [ -d "$TMP_UI_DIR" ] && python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" "$TMP_UI_DIR"' EXIT
    MMM_ORCA_UI_DIR="$TMP_UI_DIR" MMM_TEST_MODE="1" python3 -m unittest discover -s "$REPO_SKILL/scripts/tests" -p "test_*.py" -v
    ;;
  *)
    echo "Repo root:   $REPO_ROOT"
    echo "Local skill: $LOCAL_SKILL"
    echo "Local rule:  $LOCAL_RULE"
    echo ""
    echo "Usage:"
    echo "  ./sync.sh install     # Backup local config, install skill + rule + Git hooks"
    echo "  ./sync.sh pull-local  # Sync local edits back into this Git repo"
    echo "  ./sync.sh test        # Run all regression tests (test_*.py)"
    ;;
esac
