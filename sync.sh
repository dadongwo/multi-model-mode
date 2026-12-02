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
    git -C "$REPO_ROOT" status -s || true
    ;;
  test)
    python3 -m unittest discover -s "$REPO_SKILL/scripts/tests" -p "test_*.py" -v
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
