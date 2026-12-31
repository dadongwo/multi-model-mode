#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-status}"
shift || true
LINK_AGENTS_SKILL=0
for arg in "$@"; do
  case "$arg" in
    --link-agents-skill) LINK_AGENTS_SKILL=1 ;;
  esac
done
REPO_ROOT="$(cd -- "$(dirname -- "$0")" && pwd)"
REPO_SKILL="$REPO_ROOT/skills/multi-model-mode"
REPO_RULE="$REPO_ROOT/rules/machine-safety.md"

LOCAL_CONFIG_ROOT="${HOME}/.gemini/config"
LOCAL_SKILL="${LOCAL_CONFIG_ROOT}/skills/multi-model-mode"
LOCAL_RULE="${LOCAL_CONFIG_ROOT}/rules/machine-safety.md"
AGENTS_SKILL="${HOME}/.agents/skills/multi-model-mode"
BACKUP_BASE="${HOME}/Backups"

new_unique_bak_dir() {
  local prefix="$1"
  local ts rand
  ts="$(date +%Y%m%d-%H%M%S)"
  rand="$(python3 -c 'import uuid; print(uuid.uuid4().hex[:6])')"
  echo "${BACKUP_BASE}/${prefix}-${ts}-${rand}"
}

assert_no_symlinks_in_tree() {
  local root="$1"
  local label="$2"
  python3 - "$root" "$label" <<'PY'
import os, sys
root, label = sys.argv[1], sys.argv[2]
if not os.path.lexists(root):
    sys.exit(0)
if os.path.islink(root):
    print(f"[safety] Refusing operation: {label} root is a symlink: {root}", file=sys.stderr)
    sys.exit(1)
stack = [root]
while stack:
    cur = stack.pop()
    with os.scandir(cur) as it:
        for entry in it:
            if entry.name == "__pycache__":
                continue
            if entry.is_symlink():
                print(f"[safety] Refusing operation: {label} contains a symlink (prevents missed backup or target overwrite): {entry.path}", file=sys.stderr)
                sys.exit(1)
            if entry.is_dir(follow_symlinks=False):
                stack.append(entry.path)
PY
}

assert_safe_regular_file_path() {
  local fp="$1"
  local label="$2"
  python3 - "$fp" "$label" <<'PY'
import os, sys
fp, label = sys.argv[1], sys.argv[2]
parent = os.path.abspath(os.path.dirname(fp))
cur = parent
while True:
    if os.path.islink(cur):
        print(f"[safety] Refusing rule file copy: {label} parent contains symlink: {cur}", file=sys.stderr)
        sys.exit(1)
    nxt = os.path.dirname(cur)
    if nxt == cur:
        break
    cur = nxt
if os.path.lexists(fp):
    if os.path.islink(fp):
        print(f"[safety] Refusing rule file copy: {label} is a symlink: {fp}", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(fp):
        print(f"[safety] Refusing rule file copy: {label} is not a regular file: {fp}", file=sys.stderr)
        sys.exit(1)
PY
}

assert_no_legacy_archived_entries() {
  local dir="$1"
  local label="$2"
  python3 - "$dir" "$label" <<'PY'
import os, sys
root, label = sys.argv[1], sys.argv[2]
legacy = [
    "scripts/mmm-block", "scripts/mmm-block.cmd", "scripts/mmm_v2.py",
    "scripts/mmm_quota.py", "scripts/mmm_orca.py", "scripts/mmm_retire.py",
    "scripts/mmm_live_view.py", "scripts/pi_ro_guard.ts", "scripts/hooks",
    "config/models-policy.json", "templates/HANDOFF.template.md",
]
hits = [r for r in legacy if os.path.lexists(os.path.join(root, r))]
if hits:
    print(f"[safety] Refusing sync: {label} contains archived v4 legacy entries: {', '.join(hits)}", file=sys.stderr)
    sys.exit(1)
PY
}

copy_tree_clean() {
  local src="$1"
  local dst="$2"
  [ -d "$src" ] && [ ! -L "$src" ] || { echo "[safety] Source directory missing or symlink: $src" >&2; return 1; }
  assert_no_symlinks_in_tree "$src" "source"
  assert_no_symlinks_in_tree "$dst" "destination"
  mkdir -p "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' "$src/" "$dst/"
  else
    python3 - "$src" "$dst" <<'PY'
import os, shutil, sys
src, dst = sys.argv[1], sys.argv[2]
if not os.path.isdir(src) or os.path.islink(src):
    raise SystemExit(f"[safety] Missing or symlink source directory: {src}")
def _onerr(err):
    raise err
for dp, dn, fns in os.walk(src, followlinks=False, onerror=_onerr):
    dn[:] = [d for d in dn if d != "__pycache__"]
    rel = os.path.relpath(dp, src)
    out_d = dst if rel == "." else os.path.join(dst, rel)
    if os.path.islink(out_d):
        raise SystemExit(f"[safety] Refusing to write through symlink directory: {out_d}")
    os.makedirs(out_d, exist_ok=True)
    for fn in fns:
        if fn.endswith((".pyc", ".pyo")):
            continue
        sp = os.path.join(dp, fn)
        dp_f = os.path.join(out_d, fn)
        if os.path.islink(sp) or os.path.islink(dp_f):
            raise SystemExit(f"[safety] Refusing symlink copy/overwrite: {sp} -> {dp_f}")
        shutil.copy2(sp, dp_f)
PY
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
    r'C:[\\/]Users[\\/](?!demo\b|username\b|secret\b|<)[^\\/"\'\s]+'
)
hits = []
for dp, dn, fns in os.walk(root):
    dn[:] = [d for d in dn if d not in ('.git', 'bak', '__pycache__')]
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

preflight_link_safety() {
  python3 - "$LOCAL_SKILL" "$AGENTS_SKILL" <<'PY'
import os, sys
local_skill, agents_skill = sys.argv[1], sys.argv[2]

def overlaps(a, b):
    a = os.path.normpath(a)
    b = os.path.normpath(b)
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)

local_parent = os.path.realpath(os.path.dirname(local_skill))
agents_parent = os.path.realpath(os.path.dirname(agents_skill))
if local_parent == agents_parent:
    print(f"[safety] Refusing install: LocalSkill parent and AgentsSkill parent resolve to same directory ({local_parent}).", file=sys.stderr)
    sys.exit(1)

real_local = os.path.realpath(local_skill)
real_agents = os.path.realpath(agents_skill)
already_linked = os.path.islink(agents_skill) and os.path.isdir(agents_skill) and real_agents == real_local
if not already_linked:
    if overlaps(real_local, real_agents):
        print(f"[safety] Refusing install: LocalSkill ({real_local}) and AgentsSkill ({real_agents}) overlap or form a nested/reverse link.", file=sys.stderr)
        sys.exit(1)
    if os.path.islink(local_skill):
        print(f"[safety] Refusing install: {local_skill} is a symlink (-> {real_local}); install requires a real directory at LocalSkill.", file=sys.stderr)
        sys.exit(1)
if os.path.lexists(agents_skill) and not os.path.islink(agents_skill) and not os.path.isdir(agents_skill):
    print(f"[safety] Refusing install: {agents_skill} is a regular file, not a directory or symlink.", file=sys.stderr)
    sys.exit(1)
PY
}

verify_post_link() {
  python3 - "$LOCAL_SKILL" "$AGENTS_SKILL" <<'PY'
import os, sys
local_skill, agents_skill = sys.argv[1], sys.argv[2]
ok = (
    os.path.isdir(local_skill)
    and os.path.isdir(agents_skill)
    and os.path.realpath(agents_skill) == os.path.realpath(local_skill)
)
sys.exit(0 if ok else 1)
PY
}

case "$ACTION" in
  install)
    preflight_link_safety
    assert_safe_regular_file_path "$REPO_RULE" "repo rule"
    assert_safe_regular_file_path "$LOCAL_RULE" "local rule"
    [ -d "$REPO_SKILL" ] && [ -f "$REPO_SKILL/SKILL.md" ] || { echo "[safety] Refusing install: repo skill or SKILL.md missing: $REPO_SKILL" >&2; exit 1; }
    [ -f "$REPO_RULE" ] || { echo "[safety] Refusing install: repo rule missing: $REPO_RULE" >&2; exit 1; }
    assert_no_symlinks_in_tree "$REPO_SKILL" "repo skill"
    assert_no_symlinks_in_tree "$LOCAL_SKILL" "local skill"
    BAK_DIR="$(new_unique_bak_dir "multi-model-mode-sync")"
    MOVED_LOCAL=0
    BACKED_RULE=0
    if [ -d "$LOCAL_SKILL" ] || [ -f "$LOCAL_RULE" ]; then
      mkdir -p "$BAK_DIR/rules" "$BAK_DIR/skills"
      if [ -d "$LOCAL_SKILL" ]; then
        mv "$LOCAL_SKILL" "$BAK_DIR/skills/multi-model-mode"
        MOVED_LOCAL=1
      fi
      if [ -f "$LOCAL_RULE" ]; then
        cp "$LOCAL_RULE" "$BAK_DIR/rules/machine-safety.md"
        BACKED_RULE=1
      fi
      echo "[backup] Backed up existing local files to $BAK_DIR"
    fi
    if ! (copy_tree_clean "$REPO_SKILL" "$LOCAL_SKILL" && mkdir -p "$(dirname "$LOCAL_RULE")" && cp "$REPO_RULE" "$LOCAL_RULE"); then
      echo "[rollback] Install copy failed; restoring original local files from $BAK_DIR" >&2
      mkdir -p "$BAK_DIR"
      [ -e "$LOCAL_SKILL" ] && mv "$LOCAL_SKILL" "$BAK_DIR/failed-partial"
      [ "$MOVED_LOCAL" -eq 1 ] && [ -d "$BAK_DIR/skills/multi-model-mode" ] && mv "$BAK_DIR/skills/multi-model-mode" "$LOCAL_SKILL"
      [ "$BACKED_RULE" -eq 1 ] && [ -f "$BAK_DIR/rules/machine-safety.md" ] && cp "$BAK_DIR/rules/machine-safety.md" "$LOCAL_RULE"
      exit 1
    fi
    echo "[install] Installed skill -> $LOCAL_SKILL"
    echo "[install] Installed rule  -> $LOCAL_RULE"
    if [ "$LINK_AGENTS_SKILL" -eq 1 ]; then
      mkdir -p "$(dirname "$AGENTS_SKILL")"
      if [ -L "$AGENTS_SKILL" ]; then
        CUR_TARGET="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$AGENTS_SKILL")"
        EXP_TARGET="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$LOCAL_SKILL")"
        if [ -d "$AGENTS_SKILL" ] && [ "$CUR_TARGET" = "$EXP_TARGET" ]; then
          echo "[link] $AGENTS_SKILL already linked -> $LOCAL_SKILL"
        else
          echo "[link] WARNING: $AGENTS_SKILL is an existing symlink (-> $CUR_TARGET); left untouched for safety." >&2
        fi
      elif [ -e "$AGENTS_SKILL" ]; then
        mkdir -p "$BAK_DIR/agents/skills"
        BAK_AGENTS="$BAK_DIR/agents/skills/multi-model-mode"
        mv "$AGENTS_SKILL" "$BAK_AGENTS"
        echo "[backup] Moved existing $AGENTS_SKILL -> $BAK_AGENTS"
        if ! ln -s "$LOCAL_SKILL" "$AGENTS_SKILL" || ! verify_post_link; then
          echo "[rollback] Symlink creation/verification failed; restoring $BAK_AGENTS -> $AGENTS_SKILL" >&2
          [ -L "$AGENTS_SKILL" ] && unlink "$AGENTS_SKILL"
          [ ! -e "$AGENTS_SKILL" ] && [ ! -L "$AGENTS_SKILL" ] && mv "$BAK_AGENTS" "$AGENTS_SKILL"
          exit 1
        fi
        echo "[link] Linked $AGENTS_SKILL -> $LOCAL_SKILL (verified)"
      else
        if ! ln -s "$LOCAL_SKILL" "$AGENTS_SKILL" || ! verify_post_link; then
          echo "[error] Failed to create/verify symlink $AGENTS_SKILL -> $LOCAL_SKILL" >&2
          [ -L "$AGENTS_SKILL" ] && unlink "$AGENTS_SKILL"
          exit 1
        fi
        echo "[link] Linked $AGENTS_SKILL -> $LOCAL_SKILL (verified)"
      fi
    else
      if [ -L "$AGENTS_SKILL" ]; then
        CUR_TARGET="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$AGENTS_SKILL")"
        EXP_TARGET="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$LOCAL_SKILL")"
        if [ "$CUR_TARGET" = "$EXP_TARGET" ]; then
          unlink "$AGENTS_SKILL"
          echo "[link] Detached $AGENTS_SKILL so worker agents (Codex/etc.) do not auto-load coordinator skill (use --link-agents-skill to opt in)."
        fi
      elif [ -d "$AGENTS_SKILL" ]; then
        mkdir -p "$BAK_DIR/agents/skills"
        mv "$AGENTS_SKILL" "$BAK_DIR/agents/skills/multi-model-mode"
        echo "[backup] Moved $AGENTS_SKILL -> $BAK_DIR/agents/skills/multi-model-mode (use --link-agents-skill to opt in)."
      fi
    fi
    echo "[done] Installation complete."
    ;;
  pull-local)
    [ -d "$LOCAL_SKILL" ] && [ -f "$LOCAL_SKILL/SKILL.md" ] || { echo "Local skill or SKILL.md not found: $LOCAL_SKILL" >&2; exit 1; }
    assert_no_symlinks_in_tree "$LOCAL_SKILL" "local skill"
    assert_no_symlinks_in_tree "$REPO_SKILL" "repo skill"
    assert_no_legacy_archived_entries "$LOCAL_SKILL" "local skill"
    assert_safe_regular_file_path "$LOCAL_RULE" "local rule"
    assert_safe_regular_file_path "$REPO_RULE" "repo rule"
    REPO_BAK="$(new_unique_bak_dir "multi-model-mode-repo-pull")"
    MOVED_REPO=0
    BACKED_REPO_RULE=0
    mkdir -p "$REPO_BAK/rules" "$REPO_BAK/skills"
    if [ -d "$REPO_SKILL" ]; then
      mv "$REPO_SKILL" "$REPO_BAK/skills/multi-model-mode"
      MOVED_REPO=1
    fi
    if [ -f "$REPO_RULE" ]; then
      cp "$REPO_RULE" "$REPO_BAK/rules/machine-safety.md"
      BACKED_REPO_RULE=1
    fi
    echo "[backup] Backed up existing repo files to $REPO_BAK before pull-local"
    if ! (copy_tree_clean "$LOCAL_SKILL" "$REPO_SKILL" && { [ ! -f "$LOCAL_RULE" ] || cp "$LOCAL_RULE" "$REPO_RULE"; }); then
      echo "[rollback] pull-local copy failed; restoring original repo files from $REPO_BAK" >&2
      [ -e "$REPO_SKILL" ] && mv "$REPO_SKILL" "$REPO_BAK/failed-partial"
      [ "$MOVED_REPO" -eq 1 ] && [ -d "$REPO_BAK/skills/multi-model-mode" ] && mv "$REPO_BAK/skills/multi-model-mode" "$REPO_SKILL"
      [ "$BACKED_REPO_RULE" -eq 1 ] && [ -f "$REPO_BAK/rules/machine-safety.md" ] && cp "$REPO_BAK/rules/machine-safety.md" "$REPO_RULE"
      exit 1
    fi
    echo "[pull-local] Cleanly synced local skill & rule into repo (archived files will not resurrect)."
    if ! invoke_privacy_check "$REPO_ROOT"; then
      echo "[pull-local] Privacy check failed! Review flagged file:line locations above before git commit / push." >&2
      git -C "$REPO_ROOT" status -s || true
      exit 1
    fi
    git -C "$REPO_ROOT" status -s || true
    ;;
  test)
    MMM_TEST_MODE="1" python3 -m unittest discover -s "$REPO_SKILL/scripts/tests" -p "test_*.py" -v
    ;;
  *)
    echo "Repo root:    $REPO_ROOT"
    echo "Local skill:  $LOCAL_SKILL"
    echo "Agents skill: $AGENTS_SKILL"
    echo "Local rule:   $LOCAL_RULE"
    echo ""
    echo "Usage:"
    echo "  ./sync.sh install [--link-agents-skill]  # Backup local config, install v5 skill + rule"
    echo "  ./sync.sh pull-local                     # Backup repo skill dir (move), cleanly sync local edits back + privacy scan"
    echo "  ./sync.sh test                           # Run all regression tests (test_*.py)"
    ;;
esac
