# -*- coding: utf-8 -*-
"""multi-model-mode v2.5.0 core helpers (policy, stream parsing, guard, snapshot, progress-aware budget)."""
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time

SCHEMA_VERSION = 2

DEFAULT_POLICY = {
    "schema_version": 2,
    "priority": ["gemini", "gpt", "grok", "claude"],
    "families": {
        "gemini": {
            "runner": "agy",
            "primary": "gemini-4-neon",
            "fast": "gemini-4-hydrogen",
            "fallbacks": ["gemini-4-carbon", "gemini-4-hydrogen"],
            "high_risk_reviewers": ["gemini-4-neon", "gemini-4-carbon"],
            "default_effort": {"writer": "high", "reviewer": "high", "arbitrator": "high"},
        },
        "gpt": {
            "runner": "pi",
            "writer_runner": "codex",
            "reviewer_runner": "pi",
            "codex_gateway": {
                "provider_id": "cockpit",
                "base_url": "http://localhost:60031/v1",
                "env_key": "MMM_CODEX_API_KEY",
                "wire_api": "responses",
                "supports_websockets": False,
                "sandbox": "workspace-write",
            },
            "model_aliases": {},
            "providers": ["codex-pool"],
            "primary": "gpt-6.2-sol",
            "flagship": "gpt-6.3-astra",
            "security_reviewer": "gpt-6.3-astra",
            "frontend": "gpt-6.1-terra",
            "fallbacks": ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra"],
            "high_risk_reviewers": ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"],
            "default_effort": {"writer": "high", "test-writer": "medium", "reviewer": "high", "arbitrator": "high"},
        },
        "grok": {
            "runner": "pi",
            "providers": ["grok-pool", "sub2api-grok"],
            "primary": "grok-4.7",
            "fallbacks": ["grok-4.7", "grok-4.6"],
            "high_risk_reviewers": [],
            "max_concurrency": 1,
            "slot_wait_seconds": 180,
            "default_effort": {"test-writer": "medium", "reviewer": "high", "writer": "high", "arbitrator": "high", "researcher": "medium"},
        },
        "claude": {
            "runner": "agy",
            "primary": "claude-sonnet-5-5",
            "arbitrator": "claude-opus-5-5",
            "fallbacks": ["claude-opus-5-5", "claude-sonnet-5-5"],
            "high_risk_reviewers": ["claude-opus-5-5"],
            "protect_threshold_pct": 30,
            "default_effort": {"writer": "high", "test-writer": "medium", "reviewer": "high", "arbitrator": "high"},
        },
    },
    "routing": {
        "test_writer": ["claude-sonnet-5-5", "gpt-6.2-sol", "gemini-4-neon", "grok-4.7"],
        "backend_writer": ["gpt-6.2-sol", "gpt-6.3-astra", "gemini-4-neon", "claude-sonnet-5-5"],
        "frontend_writer": ["gemini-4-neon", "claude-sonnet-5-5", "gpt-6.1-terra"],
        "researcher": ["grok-4.7", "grok-4.6"],
        "swarm_monitor": ["gemini-4-hydrogen", "gemini-4-neon"],
        "arbitrator_priority": ["claude-opus-5-5", "gpt-6.3-astra", "gpt-6.2-astra", "gemini-4-neon", "grok-4.7"],
        "windows_high_risk_isolated_reviewers": ["gpt-6.3-astra", "gpt-6.2-astra", "grok-4.7"],
    },
    "watchdog_defaults": {
        "minutes": 30,
        "idle_minutes": 10,
        "ro_transient_retries": 2,
        "ro_retry_base_seconds": 4.0,
        "max_think_minutes_by_role": {"test-writer": 6, "writer": 8, "reviewer": 10, "grok-reviewer": 10, "arbitrator": 10, "researcher": 8},
    },
    "round_caps": {
        "soft_warn_rounds": 5,
        "effective_repair_max": 12,
        "bare_commit_warn": 10,
        "bare_commit_max": 18,
        "stagnation_repeat_arbitrate": 2,
        "non_converging_fail_stop": 4,
        "consec_gate_fail_arbitrate": 2,
        "override_once_bonus": 4,
    },
}

NO_CREDITS_RE = re.compile(
    r"(?:no credits remaining|insufficient_quota|out of credits|add credits to continue|billing[_ ]hard[_ ]limit)",
    re.I,
)
CONCURRENCY_LIMIT_RE = re.compile(
    r"(?:gateway_concurrency_limit|Concurrency limit exceeded)",
    re.I,
)
RATE_LIMIT_RE = re.compile(
    r"(?:RESOURCE_EXHAUSTED|Individual quota reached|quota[ _]exceeded|usage[ _]limit|rate[ _]limit|"
    r"HTTP[/ ]1\.[01][\" ]+429|status[=: ]+429|error[=: ]+429|\"error_code\"\s*:\s*429|\(code 429\))",
    re.I,
)
NETWORK_ERR_RE = re.compile(
    r"(?:Connection error|ECONNRESET|ECONNREFUSED|ECONNABORTED|ETIMEDOUT|ENOTFOUND|EPIPE|EAI_AGAIN|"
    r"TLS handshake timeout|Upstream stream disconnected|peer closed connection|TLS close_notify|close_notify|"
    r"connection reset by peer|network issue connecting|socket hang up|unexpected EOF|fetch failed|"
    r"streamGenerateContent.*timeout)",
    re.I,
)
TRANSIENT_UPSTREAM_RE = re.compile(
    r"(?:HTTP[/ ]1\.[01][\" ]+50[234]\b|API\s+error\s*\(\s*50[234]\s*\)|"
    r"Service temporarily unavailable|\"type\"\s*:\s*\"overloaded_error\"|\boverloaded_error\b|"
    r"\"error_code\"\s*:\s*50[234]\b|status[=: ]+50[234]\b|\(code 50[234]\)|"
    r"unexpected status 50[234]\b|50[234]\s+(?:Bad Gateway|Service Unavailable|Gateway Timeout))",
    re.I,
)
AUTH_ERR_RE = re.compile(
    r"(?:unexpected status 401\b|HTTP[/ ]1\.[01][\" ]+401\b|status[=: ]+401\b|\b401\s+Unauthorized\b|"
    r"\bInvalid API key\b|\bIncorrect API key\b|\binvalid_api_key\b|\bauthentication_error\b|"
    r"\bmissing[_ ]api[_ ]key\b)",
    re.I,
)
SECRET_REDACT_RE = re.compile(
    r"(?:agt_codex_[A-Za-z0-9._-]{4,}|adm_sc_[A-Za-z0-9._-]{4,}|sk-[A-Za-z0-9._-]{6,}|"
    r"\bBearer\s+[A-Za-z0-9._\-]{8,}|"
    r"(?:\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd)\s*[:=]\s*)\S+)",
    re.I,
)
CODEX_BENIGN_META_RE = re.compile(r"Model metadata for\s+`?[^`\n]+`?\s+not found", re.I)
CODEX_ALLOWED_SANDBOXES = frozenset({"workspace-write", "read-only"})
CODEX_DEFAULT_GATEWAY = {
    "provider_id": "cockpit",
    "base_url": "http://localhost:60031/v1",
    "env_key": "MMM_CODEX_API_KEY",
    "wire_api": "responses",
    "supports_websockets": False,
    "sandbox": "workspace-write",
}
AGY_ERR_RE = re.compile(r"AGY_ERROR\s*:\s*(\{.*\})")
AGY_DEGRADED_RE = re.compile(
    r"(?:warning:\s*--mode plan has no effect|terminal sandbox is not available)",
    re.I,
)
URL_SPAN_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s`\"'<>]+", re.I)
FILE_LINE_RE = re.compile(
    r"(?:"
    r"(?<![/:A-Za-z0-9_])[A-Za-z0-9_][A-Za-z0-9_.\-/\\]*\.[A-Za-z0-9_]+(?:[:：]L?\d{1,7}(?!\d)|#L\d{1,7}(?!\d))"
    r"|"
    r"(?<![/:A-Za-z0-9_])(?:[A-Za-z0-9_.\-]+[/\\])+[A-Za-z0-9_][A-Za-z0-9_.\-]*(?:[:：]L?\d{1,7}(?!\d)|#L\d{1,7}(?!\d))"
    r"|"
    r"`?(?<![/:A-Za-z0-9_])[A-Za-z0-9_][A-Za-z0-9_.\-/\\]*\.[A-Za-z0-9_]+`?\s*(?:第\s*\d{1,7}\s*行|\(\s*line\s+\d{1,7}\s*\)|,\s*line\s+\d{1,7}(?!\d))"
    r"|"
    r"`?(?<![/:A-Za-z0-9_])(?:[A-Za-z0-9_.\-]+[/\\])+[A-Za-z0-9_][A-Za-z0-9_.\-]*`?\s*(?:第\s*\d{1,7}\s*行|\(\s*line\s+\d{1,7}\s*\)|,\s*line\s+\d{1,7}(?!\d))"
    r")",
    re.I,
)
INVARIANT_HINT_RE = re.compile(
    r"(?:invariant|不变量|契约|contract|must\s+|应保证|必须|违反|violat|safety|安全|幂等|原子|回滚|锁|leak|double|重复|越界|权限|隐私|BLOCKING|P0|P1)",
    re.I,
)
IMPACT_HINT_RE = re.compile(
    r"(?:impact|影响|后果|导致|造成|允许|丢失|泄露|重复|跳过|绕过|阻塞|卡死|损坏|错误|persist|corrupt|lose|allow|bypass|wrong|charge|consume|stall|block)",
    re.I,
)
REVIEW_FAIL_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*FAIL|结论\s*[：:]\s*(?:不通过|未通过|FAIL|REJECT))\s*[`*]*\s*$",
    re.I | re.M,
)
REVIEW_INVALID_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*INVALID|结论\s*[：:]\s*(?:无效|INVALID))\s*[`*]*\s*$",
    re.I | re.M,
)
REVIEW_PASS_RE = re.compile(
    r"^\s*(?:[#>*`\-\s]*)(?:VERDICT\s*:\s*PASS|结论\s*[：:]\s*(?:通过|PASS|APPROVE))\s*[`*]*\s*$",
    re.I | re.M,
)
ARBITRATION_RE = re.compile(
    r"^[ ]{0,3}(?:>[ ]{0,3})*(?:(?:#{1,6}[ \t]+)?(?:[-*+][ ]{1,4})?[*`_]*)"
    r"(?:ARBITRATION(?:[ \t]+(?:RULING|DECISION|VERDICT|RESULT))?|仲裁(?:结论|裁决|结果)?)"
    r"[`*_\t ]*[：:][ \t]*(.*)$",
    re.I | re.M,
)
_ARB_TEMPLATE_PLACEHOLDER_RE = re.compile(
    r"(?:\||<[^>\n]+>|\{\{[^}\n]+\}\}|\[[^\]\n]*(?:decision|verdict|ruling|approve|reject)[^\]\n]*\])",
    re.I,
)
_ARB_NON_DECISION_RE = re.compile(
    r"^(?:pending|tbd|todo|none|null|n/a|na|unknown|undecided|"
    r"待定|待确认|未定|无|略|暂无|尚不能|尚未|暂不能|暂未|无法决定|不能决定|未能决定|不确定|待进一步|是否)"
    r"(?:[\s.,;:!！。，\-—–]|$|[\u4e00-\u9fff])",
    re.I,
)
_ARB_WITHHELD_RE = re.compile(
    r"(?:^[A-Za-z0-9_]+[ \t]*\?|"
    r"与否|尚未决定|尚不能决定|暂未决定|暂不能决定|无法决定|不能决定|未能决定|"
    r"未作决定|未做决定|尚无定论|暂不裁决|不予裁决|尚未裁决|结论待定|裁决待定|决定待定|"
    r"\b(?:ruling|decision|verdict|arbitration)\s+"
    r"(?:(?:is|are|was|were|remains?|stays?)\s+)?"
    r"(?:(?:still|currently|presently|as\s+yet|temporarily)\s+)?"
    r"(?:pending|tbd|undecided|unclear|unsettled|deferred|withheld|not\s+yet\s+(?:decided|final|made|determined))\b|"
    r"\bpending\s+(?:decision|ruling|verdict|arbitration|further\s+review|final\s+ruling|final\s+decision)\b|"
    r"\b(?:undecided|to\s+be\s+determined|cannot\s+decide|not\s+yet\s+decided|no\s+ruling|withhold(?:ing)?\s+(?:a\s+)?ruling)\b)",
    re.I,
)
_ARB_DECISION_OK_RE = re.compile(
    r"^(?:(?:APPROVE(?:_[A-Z0-9]+)?|REJECT(?:_[A-Z0-9]+)?|ESCALATE(?:_[A-Z0-9]+)?|"
    r"CONTINUE(?:_[A-Z0-9]+)?|PROCEED(?:_[A-Z0-9]+)?|STOP(?:_[A-Z0-9]+)?|BLOCK(?:_[A-Z0-9]+)?|"
    r"REWORK(?:_[A-Z0-9]+)?|SPLIT(?:_[A-Z0-9]+)?|UPHOLD(?:_[A-Z0-9]+)?|OVERTURN(?:_[A-Z0-9]+)?|"
    r"SUSTAIN(?:_[A-Z0-9]+)?|DISMISS(?:_[A-Z0-9]+)?|ACCEPT(?:_[A-Z0-9]+)?|DENY(?:_[A-Z0-9]+)?|"
    r"ALLOW(?:_[A-Z0-9]+)?|UNLOCK(?:_[A-Z0-9]+)?|KEEP(?:_[A-Z0-9]+)?|ADOPT(?:_[A-Z0-9]+)?|"
    r"REVERT(?:_[A-Z0-9]+)?|ROLLBACK(?:_[A-Z0-9]+)?|WAIVE(?:_[A-Z0-9]+)?|PASS|FAIL)\b|"
    r"(?:同意|建议|决定|裁决|结论[：:]?)?"
    r"(?:允许|批准|通过|继续|推进|驳回|拒绝|停止|暂停|升级|拆块|重写|回滚|保留|维持|修改|支持|推翻|解封|放行)|"
    r"按.{0,12}(?:继续|推进|修复|执行))",
    re.I,
)

RO_TOOLS_PI = frozenset({"read", "grep", "find", "ls"})
RO_SEARCH_TOOLS_PI = frozenset({
    "grok_web_search",
    "grok_x_keyword_search",
    "grok_x_semantic_search",
    "grok_x_user_search",
    "grok_x_thread_fetch",
})
RO_TOOLS_AGY = frozenset({
    "read_file", "view_file", "grep_search", "find_by_name", "list_dir",
    "read", "grep", "find", "ls",
})
RO_PATH_ARG_KEYS = (
    "path", "Path", "file", "File", "dir", "DirectoryPath", "SearchPath", "AbsolutePath",
    "cwd", "target", "filename", "filepath", "directory",
)
_RO_PATH_ARG_KEYS_LOWER = frozenset(k.lower() for k in RO_PATH_ARG_KEYS)

MULTI_STACK_RED_RE = re.compile(
    r"(?:==+\s*FAILURES\s*==+|FAILED\s+\S+::|\b\d+\s+failed\b|FAIL\s+\S+\.(?:test|spec)\.|"
    r"AssertionError|Tests run:\s*\d+,\s*Failures:\s*[1-9]\d*|--- FAIL:\s+\S+|"
    r"test result:\s*FAILED|Tests:\s+\d+\s+failed|FAIL:\s+\S+|"
    r"^[ \t]*(?:#|ℹ)\s+fail\s+[1-9]\d*\b|^[ \t]*not ok\s+\d+\s+-|"
    r"^[ \t]*(?:✖\s+)?failing tests:\s*$|\bERR_ASSERTION\b)",
    re.M,
)


def load_policy(here_dir):
    p = os.path.join(os.path.dirname(os.path.realpath(here_dir)), "config", "models-policy.json")
    cfg = json.loads(json.dumps(DEFAULT_POLICY))
    if os.path.isfile(p):
        try:
            with open(p, encoding="utf-8") as fh:
                user = json.load(fh)
            if isinstance(user, dict):
                for k, v in user.items():
                    if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                        cfg[k].update(v)
                    else:
                        cfg[k] = v
            else:
                print("mmm_v2: warning: %s root is not a JSON object; falling back to DEFAULT_POLICY" % p, file=sys.stderr)
        except Exception as exc:
            print("mmm_v2: warning: failed to parse %s (%s); falling back to DEFAULT_POLICY" % (p, exc), file=sys.stderr)
    return cfg


def high_risk_reviewers_from_policy(policy=None):
    """Build the set of high-risk security reviewer models from policy families.*.high_risk_reviewers."""
    src = policy if isinstance(policy, dict) else DEFAULT_POLICY
    fams = src.get("families") or {}
    out = set()
    if isinstance(fams, dict):
        for fcfg in fams.values():
            if not isinstance(fcfg, dict):
                continue
            revs = fcfg.get("high_risk_reviewers") or []
            if isinstance(revs, (list, tuple, set, frozenset)):
                for m in revs:
                    ms = str(m or "").strip()
                    if ms:
                        out.add(ms)
    return out


def guard_ts_path(here_dir):
    return os.path.realpath(os.path.join(os.path.realpath(here_dir), "pi_ro_guard.ts"))


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def new_run_id():
    return "%s-%s" % (time.strftime("%Y%m%d%H%M%S"), secrets.token_hex(6))


def new_nonce():
    return secrets.token_hex(12)


def default_effort_for(policy, model_family_name, role):
    fam_cfg = (policy.get("families") or {}).get(model_family_name) or {}
    eff_map = fam_cfg.get("default_effort") or {}
    return eff_map.get(role) or "high"


def default_think_minutes(policy, role):
    wd = policy.get("watchdog_defaults") or {}
    by_role = wd.get("max_think_minutes_by_role") or {}
    return float(by_role.get(role, 10))


def redact_secrets(text):
    """Strip Cockpit (agt_codex_*), OpenAI (sk-*), Bearer, and key=value secrets from text."""
    if text is None:
        return ""
    s = str(text)
    if not s:
        return ""
    return SECRET_REDACT_RE.sub("[REDACTED]", s)


def resolve_runner_kind(policy, family, role, env=None):
    """Resolve effective runner kind ('agy', 'pi', or 'codex') enforcing read-only isolation invariants."""
    fam = str(family or "").strip().lower()
    rl = str(role or "").strip().lower()
    if fam in ("gemini", "claude"):
        return "agy"
    if fam == "grok":
        return "pi"
    if fam == "gpt":
        # Hard security invariant: GPT read-only roles MUST stay on pi + pi_ro_guard.ts
        if rl in ("reviewer", "grok-reviewer", "arbitrator", "researcher"):
            return "pi"
        env_src = os.environ if env is None else env
        override = str(env_src.get("MMM_GPT_WRITER_RUNNER") or "").strip().lower()
        if override in ("codex", "pi"):
            return override
        fam_cfg = ((policy or DEFAULT_POLICY).get("families") or {}).get("gpt") or {}
        cfg_val = str(fam_cfg.get("writer_runner") or "codex").strip().lower()
        return cfg_val if cfg_val in ("codex", "pi") else "codex"
    return "pi"


def _parse_codex_model_map_env(raw):
    out = {}
    s = str(raw or "").strip()
    if not s:
        return out
    if s.startswith("{"):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    ks = str(k or "").strip().lower()
                    vs = str(v or "").strip()
                    if ks and vs:
                        out[ks] = vs
                return out
        except Exception:
            pass
    for item in s.split(","):
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        ks = k.strip().lower()
        vs = v.strip()
        if ks and vs:
            out[ks] = vs
    return out


def resolve_codex_model_id(policy, logical_model, env=None):
    """Map a logical GPT model ID (e.g. gpt-6.2-sol) to gateway wire model ID via policy/env aliases."""
    raw = str(logical_model or "").strip()
    if not raw:
        return raw
    low = raw.lower()
    env_src = os.environ if env is None else env
    env_map = _parse_codex_model_map_env(env_src.get("MMM_CODEX_MODEL_MAP"))
    if low in env_map:
        return env_map[low]
    fam_cfg = ((policy or DEFAULT_POLICY).get("families") or {}).get("gpt") or {}
    aliases = fam_cfg.get("model_aliases") or {}
    if isinstance(aliases, dict):
        for k, v in aliases.items():
            if str(k or "").strip().lower() == low and str(v or "").strip():
                return str(v).strip()
    return raw


def resolve_codex_gateway_config(policy, env=None):
    """Resolve and strictly validate Codex gateway config (never permitting danger-full-access)."""
    cfg = dict(CODEX_DEFAULT_GATEWAY)
    fam_cfg = ((policy or DEFAULT_POLICY).get("families") or {}).get("gpt") or {}
    pol_gw = fam_cfg.get("codex_gateway")
    if isinstance(pol_gw, dict):
        for k in ("provider_id", "base_url", "env_key", "wire_api", "supports_websockets", "sandbox"):
            if k in pol_gw and pol_gw[k] is not None:
                cfg[k] = pol_gw[k]
    env_src = os.environ if env is None else env
    if env_src.get("MMM_CODEX_BASE_URL"):
        cfg["base_url"] = str(env_src["MMM_CODEX_BASE_URL"]).strip()
    if env_src.get("MMM_CODEX_SANDBOX") is not None and str(env_src.get("MMM_CODEX_SANDBOX")).strip() != "":
        cfg["sandbox"] = str(env_src["MMM_CODEX_SANDBOX"]).strip()
    sbx = str(cfg.get("sandbox") or "").strip()
    if sbx not in CODEX_ALLOWED_SANDBOXES:
        raise ValueError("Refused unsafe or invalid Codex sandbox mode: %r (allowed: workspace-write, read-only)" % (sbx,))
    cfg["sandbox"] = sbx
    cfg["supports_websockets"] = bool(cfg.get("supports_websockets", False))
    cfg["provider_id"] = str(cfg.get("provider_id") or "cockpit").strip() or "cockpit"
    cfg["base_url"] = str(cfg.get("base_url") or CODEX_DEFAULT_GATEWAY["base_url"]).strip()
    cfg["env_key"] = str(cfg.get("env_key") or "MMM_CODEX_API_KEY").strip() or "MMM_CODEX_API_KEY"
    cfg["wire_api"] = str(cfg.get("wire_api") or "responses").strip() or "responses"
    return cfg


def _toml_str(val):
    return json.dumps(str(val), ensure_ascii=False)


def write_isolated_codex_home(codex_home_dir, gateway_cfg):
    """Write minimal isolated CODEX_HOME/config.toml using env_key indirection (never literal secrets)."""
    os.makedirs(codex_home_dir, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(codex_home_dir, 0o700)
        except OSError:
            pass
    pid = str(gateway_cfg.get("provider_id") or "cockpit").strip()
    if not re.match(r"^[A-Za-z0-9_-]+$", pid):
        raise ValueError("Invalid Codex provider_id: %r" % (pid,))
    base_url = str(gateway_cfg.get("base_url") or CODEX_DEFAULT_GATEWAY["base_url"]).strip()
    catalog_url = base_url.rstrip("/") + "/models"
    env_key = str(gateway_cfg.get("env_key") or "MMM_CODEX_API_KEY").strip()
    wire_api = str(gateway_cfg.get("wire_api") or "responses").strip()
    ws_bool = "true" if bool(gateway_cfg.get("supports_websockets", False)) else "false"
    lines = [
        'model_provider = %s' % _toml_str(pid),
        'approval_policy = "never"',
        "",
        "[windows]",
        'sandbox = "unelevated"',
        "",
        "[features]",
        "api_key_model_discovery = true",
        "",
        "[model_providers.%s]" % pid,
        'name = "Cockpit Tools Local Gateway"',
        "base_url = %s" % _toml_str(base_url),
        "env_key = %s" % _toml_str(env_key),
        "wire_api = %s" % _toml_str(wire_api),
        "supports_websockets = %s" % ws_bool,
        "model_catalog_url = %s" % _toml_str(catalog_url),
        "",
    ]
    cfg_path = os.path.join(codex_home_dir, "config.toml")
    with open(cfg_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines))
    return cfg_path


def resolve_codex_api_key(env=None, auth_json_path=None):
    """Resolve Cockpit Tools Codex API key from env or auth.json (rejecting legacy sk-* keys)."""
    env_src = os.environ if env is None else env
    primary = str(env_src.get("MMM_CODEX_API_KEY") or "").strip()
    if primary:
        return primary, "env:MMM_CODEX_API_KEY"
    openai_val = str(env_src.get("OPENAI_API_KEY") or "").strip()
    if openai_val.startswith("agt_codex_"):
        return openai_val, "env:OPENAI_API_KEY"
    candidate_auth = auth_json_path
    if candidate_auth is None:
        if env is None:
            home_dir = os.path.expanduser("~")
        else:
            home_dir = str(env_src.get("USERPROFILE") or env_src.get("HOME") or "").strip()
        if home_dir:
            candidate_auth = os.path.join(home_dir, ".codex", "auth.json")
    if candidate_auth and os.path.isfile(candidate_auth):
        try:
            with open(candidate_auth, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                ak = str(data.get("OPENAI_API_KEY") or "").strip()
                if ak.startswith("agt_codex_"):
                    return ak, "auth_json"
        except Exception:
            pass
    return None, None


def classify_error_text(text):
    """Return (reason, subtype, exit_code) or (None, None, 0)."""
    if not text:
        return None, None, 0
    if NO_CREDITS_RE.search(text):
        return "quota", "no_credits", 4
    if CONCURRENCY_LIMIT_RE.search(text):
        return "network", "concurrency_limit", 8
    if RATE_LIMIT_RE.search(text):
        return "quota", "rate_limit", 4
    if AUTH_ERR_RE.search(text):
        return "auth", "invalid_api_key", 7
    if NETWORK_ERR_RE.search(text):
        return "network", "connection", 8
    if TRANSIENT_UPSTREAM_RE.search(text):
        return "network", "upstream_transient", 8
    return None, None, 0


def _strip_outer_blank_lines(text):
    """Strip leading/trailing blank lines and trailing whitespace while preserving first-line indentation."""
    if not text:
        return ""
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return ""
    lines[-1] = lines[-1].rstrip()
    return "\n".join(lines)


def _extract_tool_result_text(result_obj):
    if isinstance(result_obj, str):
        return result_obj
    if isinstance(result_obj, dict):
        content = result_obj.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item, str):
                    parts.append(item)
            return "\n".join(parts)
        if isinstance(content, str):
            return content
        if isinstance(result_obj.get("text"), str):
            return result_obj["text"]
    return ""


def parse_pi_jsonl_file(jsonl_path, out_path, write_out=True):
    """Parse pi --mode json output (stdout/combined log) strictly.
    Returns dict: final_status, reason, error_subtype, error_message, last_text,
                  tool_calls, tool_executions.
    """
    last_text = ""
    err_reason = None
    err_subtype = None
    err_msg = None
    saw_error = False
    tool_calls = []
    tool_executions = []
    exec_by_id = {}
    seen_exec_ids = set()
    raw_tail_lines = []
    non_json_lines = []

    if os.path.isfile(jsonl_path):
        with open(jsonl_path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                raw_tail_lines.append(line)
                if len(raw_tail_lines) > 80:
                    raw_tail_lines.pop(0)
                if not line.startswith("{"):
                    non_json_lines.append(line)
                    if len(non_json_lines) > 40:
                        non_json_lines.pop(0)
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    non_json_lines.append(line)
                    if len(non_json_lines) > 40:
                        non_json_lines.pop(0)
                    continue
                if not isinstance(obj, dict):
                    continue
                ev_type = obj.get("type")
                if ev_type == "tool_execution_start":
                    # Any assistant progress text before a tool execution is intermediate, never the final answer.
                    last_text = ""
                    tname = str(obj.get("toolName") or "")
                    targs = obj.get("args") or {}
                    tool_calls.append((tname, targs))
                    cid = obj.get("toolCallId")
                    cid_ok = isinstance(cid, str) and bool(cid.strip())
                    dup = cid_ok and (cid in seen_exec_ids)
                    if cid_ok:
                        seen_exec_ids.add(cid)
                    rec = {
                        "call_id": cid if cid_ok else None,
                        "tool_name": tname,
                        "args": targs,
                        "duplicate_id": dup,
                        "end_before_start": False,
                        "has_end": False,
                        "is_error": None,
                        "result_text": "",
                    }
                    tool_executions.append(rec)
                    if cid_ok and not dup:
                        exec_by_id[cid] = rec
                elif ev_type == "tool_execution_end":
                    last_text = ""
                    cid = obj.get("toolCallId")
                    tname = str(obj.get("toolName") or "")
                    is_err = obj.get("isError")
                    res_text = _extract_tool_result_text(obj.get("result"))
                    if isinstance(cid, str) and cid in exec_by_id:
                        rec = exec_by_id[cid]
                        if rec["has_end"] or (tname and tname != rec["tool_name"]):
                            rec["duplicate_id"] = True
                            if tname and tname != rec["tool_name"] and not rec.get("end_tool_mismatch"):
                                rec["end_tool_mismatch"] = tname
                        else:
                            rec["has_end"] = True
                            rec["is_error"] = (is_err is True)
                            rec["result_text"] = res_text
                            if tname:
                                rec["end_tool_name"] = tname
                    else:
                        tool_executions.append({
                            "call_id": cid if isinstance(cid, str) and cid.strip() else None,
                            "tool_name": tname,
                            "args": {},
                            "duplicate_id": False,
                            "end_before_start": True,
                            "has_end": True,
                            "is_error": bool(is_err) if is_err is not None else False,
                            "result_text": res_text,
                        })
                # Extract assistant text (always update so an empty final turn clears earlier progress text)
                msg = obj.get("message")
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    parts = [
                        c.get("text", "")
                        for c in (msg.get("content") or [])
                        if isinstance(c, dict) and c.get("type") == "text"
                    ]
                    last_text = _strip_outer_blank_lines("\n".join(p for p in parts if p))
                    if msg.get("stopReason") == "error":
                        saw_error = True
                        err_msg = str(msg.get("errorMessage") or err_msg or "assistant error")
                # Check agent_end
                if ev_type == "agent_end":
                    if obj.get("stopReason") == "error":
                        saw_error = True
                        err_msg = str(obj.get("errorMessage") or err_msg or "agent_end error")
                    msgs = obj.get("messages")
                    if isinstance(msgs, list) and msgs:
                        last_m = msgs[-1]
                        if isinstance(last_m, dict):
                            if last_m.get("role") == "assistant":
                                parts = [
                                    c.get("text", "")
                                    for c in (last_m.get("content") or [])
                                    if isinstance(c, dict) and c.get("type") == "text"
                                ]
                                last_text = _strip_outer_blank_lines("\n".join(p for p in parts if p))
                            else:
                                last_text = ""
                            if last_m.get("stopReason") == "error":
                                saw_error = True
                                err_msg = str(last_m.get("errorMessage") or err_msg or "agent_end message error")
                elif ev_type == "auto_retry_end":
                    if obj.get("success") is False or obj.get("finalError"):
                        saw_error = True
                        err_msg = str(obj.get("finalError") or err_msg or "auto_retry_end failed")

    # Classify error text ONLY from structured error fields and non-JSON runtime diagnostics (never JSON event/tool/prose bodies).
    non_json_tail = "\n".join(non_json_lines[-15:])
    if saw_error:
        r, st, _ = classify_error_text((err_msg or "") + ("\n" + non_json_tail if not err_msg else ""))
        err_reason = r or "provider_error"
        err_subtype = st or "provider_error"
    else:
        # Even if stopReason not emitted, check raw non-JSON CLI/runtime diagnostics (never serialized JSON tool/message bodies).
        r, st, _ = classify_error_text(non_json_tail)
        if r and not last_text:
            saw_error = True
            err_reason, err_subtype = r, st
            err_msg = "\n".join(non_json_lines[-3:])

    if write_out and last_text and out_path:
        with open(out_path, "w", encoding="utf-8", newline="\n") as of:
            of.write(last_text + "\n")

    return {
        "final_status": "error" if saw_error else "ok",
        "reason": err_reason,
        "error_subtype": err_subtype,
        "error_message": err_msg,
        "last_text": last_text,
        "tool_calls": tool_calls,
        "tool_executions": tool_executions,
    }


def parse_agy_output(stdout_path, stderr_path, out_path):
    """Parse agy --output-format stream-json (or plain fallback) cleanly."""
    stdout_raw = open(stdout_path, encoding="utf-8", errors="replace").read() if os.path.isfile(stdout_path) else ""
    stderr_raw = open(stderr_path, encoding="utf-8", errors="replace").read() if os.path.isfile(stderr_path) else ""

    degraded = bool(AGY_DEGRADED_RE.search(stderr_raw))
    saw_error = False
    last_event_was_success_result = False
    err_reason = None
    err_subtype = None
    err_msg = None
    final_response = None
    text_deltas = []
    tool_calls = []
    is_stream_json = False
    non_json_stdout_lines = []

    for raw in stdout_raw.splitlines():
        line = raw.strip()
        if not line:
            continue
        # Decode structured stream-json events BEFORE scanning raw CLI error prefixes so assistant prose
        # quoting "AGY_ERROR: ..." inside a JSON event is never misinterpreted as a runtime error!
        obj = None
        if line.startswith("{"):
            try:
                parsed_obj = json.loads(line)
                if isinstance(parsed_obj, dict) and "event" in parsed_obj:
                    obj = parsed_obj
            except Exception:
                obj = None
        if obj is None:
            if AGY_DEGRADED_RE.search(line):
                degraded = True
            m_err = AGY_ERR_RE.search(line)
            if m_err:
                saw_error = True
                last_event_was_success_result = False
                err_msg = m_err.group(1)
                continue
            non_json_stdout_lines.append(line)
            if len(non_json_stdout_lines) > 40:
                non_json_stdout_lines.pop(0)
            continue
        is_stream_json = True
        ev = obj.get("event")
        if ev == "step_update":
            last_event_was_success_result = False
            final_response = None
            su = obj.get("step_update") or {}
            stype = str(su.get("step_type") or "").lower()
            if stype == "tool" and su.get("state") in ("ACTIVE", "DONE"):
                tinfo = su.get("tool_info") or {}
                tname = str(su.get("tool_name") or tinfo.get("name") or "")
                tparams = tinfo.get("parameters") or {}
                if tname:
                    tool_calls.append((tname, tparams))
            if su.get("text_delta") and stype not in ("thought", "thinking", "reasoning"):
                text_deltas.append(str(su.get("text_delta")))
        elif ev == "result":
            res = obj.get("result") or {}
            st = str(res.get("status") or "").upper()
            if st == "SUCCESS":
                last_event_was_success_result = True
                final_response = res["response"] if isinstance(res.get("response"), str) else None
            else:
                last_event_was_success_result = False
                final_response = None
                if st:
                    saw_error = True
                    err_msg = str(res.get("error") or res.get("message") or st)
        else:
            last_event_was_success_result = False
            final_response = None

    if not saw_error:
        m_err2 = AGY_ERR_RE.search(stderr_raw)
        if m_err2:
            saw_error = True
            err_msg = m_err2.group(1)
    if is_stream_json and not last_event_was_success_result and not saw_error:
        saw_error = True
        err_msg = err_msg or "incomplete stream-json (missing terminal result SUCCESS)"

    diag_tail = stderr_raw[-4000:] + ("\n" + "\n".join(non_json_stdout_lines[-20:]) if (non_json_stdout_lines and is_stream_json) else "")
    if saw_error:
        # Classify ONLY typed error messages, stderr, and non-JSON diagnostics (never stream-json text_deltas/tool payloads).
        r, st, _ = classify_error_text((err_msg or "") + "\n" + diag_tail)
        err_reason = r or "provider_error"
        err_subtype = st or "provider_error"
    else:
        r_err, st_err, _ = classify_error_text(stderr_raw[-4000:])
        if r_err and not (last_event_was_success_result and final_response is not None):
            saw_error = True
            err_reason, err_subtype = r_err, st_err
        elif not is_stream_json and not final_response and not stdout_raw.strip():
            r, st, _ = classify_error_text(stderr_raw[-4000:])
            if r:
                saw_error = True
                err_reason, err_subtype = r, st

    if final_response is not None:
        clean_text = _strip_outer_blank_lines(final_response)
    elif is_stream_json:
        clean_text = _strip_outer_blank_lines("".join(text_deltas)) if last_event_was_success_result else ""
    else:
        # Plain text fallback (strip AGY_ERROR / warning lines)
        clean_lines = [
            ln for ln in stdout_raw.splitlines()
            if not AGY_ERR_RE.search(ln) and not AGY_DEGRADED_RE.search(ln)
        ]
        clean_text = _strip_outer_blank_lines("\n".join(clean_lines))

    if out_path:
        with open(out_path, "w", encoding="utf-8", newline="\n") as of:
            if clean_text:
                of.write(clean_text + "\n")

    return {
        "final_status": "error" if saw_error else "ok",
        "reason": err_reason,
        "error_subtype": err_subtype,
        "error_message": err_msg,
        "last_text": clean_text,
        "tool_calls": tool_calls,
        "degraded": degraded,
    }


def parse_codex_jsonl_file(jsonl_path, stderr_path, out_path, last_msg_path=None, write_out=True):
    """Parse `codex exec --json` JSONL output cleanly with secret redaction & last-message fallback."""
    last_text = ""
    saw_error = False
    saw_turn_completed = False
    err_reason = None
    err_subtype = None
    err_msg = None
    top_err_msg = None
    item_err_msg = None
    tool_calls = []
    raw_tail_lines = []
    non_json_lines = []

    if jsonl_path and os.path.isfile(jsonl_path):
        with open(jsonl_path, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                raw_tail_lines.append(line)
                if len(raw_tail_lines) > 80:
                    raw_tail_lines.pop(0)
                if not line.startswith("{"):
                    non_json_lines.append(line)
                    if len(non_json_lines) > 40:
                        non_json_lines.pop(0)
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    non_json_lines.append(line)
                    if len(non_json_lines) > 40:
                        non_json_lines.pop(0)
                    continue
                if not isinstance(obj, dict):
                    continue
                ev_type = obj.get("type")
                if ev_type == "item.completed":
                    item = obj.get("item")
                    if not isinstance(item, dict):
                        continue
                    itype = str(item.get("type") or "").strip().lower()
                    if itype == "agent_message":
                        txt = str(item.get("text") or "").strip()
                        if txt:
                            last_text = txt
                    elif itype == "command_execution":
                        tool_calls.append(("command_execution", {"command": str(item.get("command") or "")}))
                    elif itype == "file_change":
                        tool_calls.append(("file_change", {"changes": item.get("changes") or []}))
                    elif itype == "mcp_tool_call":
                        tname = "mcp:%s" % (item.get("tool") or "tool")
                        tool_calls.append((tname, item.get("arguments") or {}))
                    elif itype == "error":
                        emsg = str(item.get("message") or item.get("text") or "").strip()
                        if emsg and not CODEX_BENIGN_META_RE.search(emsg):
                            item_err_msg = emsg
                elif ev_type == "turn.completed":
                    saw_turn_completed = True
                elif ev_type == "turn.failed":
                    saw_error = True
                    eobj = obj.get("error")
                    if isinstance(eobj, dict):
                        err_msg = str(eobj.get("message") or eobj.get("error") or err_msg or "turn.failed")
                    else:
                        err_msg = str(eobj or obj.get("message") or err_msg or "turn.failed")
                elif ev_type == "error":
                    emsg = str(obj.get("message") or obj.get("error") or "").strip()
                    if emsg and not CODEX_BENIGN_META_RE.search(emsg):
                        top_err_msg = emsg

    if not saw_turn_completed and not saw_error and (top_err_msg or item_err_msg):
        saw_error = True
        err_msg = top_err_msg or item_err_msg

    if not last_text and last_msg_path and os.path.isfile(last_msg_path):
        try:
            with open(last_msg_path, encoding="utf-8", errors="replace") as lmf:
                lm_txt = lmf.read().strip()
            if lm_txt:
                last_text = lm_txt
        except OSError:
            pass

    stderr_raw = ""
    if stderr_path and os.path.isfile(stderr_path):
        try:
            with open(stderr_path, encoding="utf-8", errors="replace") as sef:
                stderr_raw = sef.read()
        except OSError:
            stderr_raw = ""

    # Classify ONLY typed error fields, non-JSON runtime lines, and stderr (never JSON tool/message payloads).
    probe_text = "\n".join([err_msg or ""] + non_json_lines[-15:] + [stderr_raw[-2000:]])
    if saw_error:
        r, st, _ = classify_error_text(err_msg or "")
        if not r:
            r, st, _ = classify_error_text(probe_text)
        err_reason = r or "provider_error"
        err_subtype = st or "provider_error"
    else:
        r, st, _ = classify_error_text(probe_text)
        if r and not saw_turn_completed and not last_text:
            saw_error = True
            err_reason, err_subtype = r, st
            err_msg = err_msg or (stderr_raw.strip().splitlines()[-1] if stderr_raw.strip() else "codex error")

    if err_msg:
        err_msg = redact_secrets(err_msg)

    if write_out and last_text and out_path:
        with open(out_path, "w", encoding="utf-8", newline="\n") as of:
            of.write(last_text + "\n")

    return {
        "final_status": "error" if saw_error else "ok",
        "reason": err_reason,
        "error_subtype": err_subtype,
        "error_message": err_msg,
        "last_text": last_text,
        "tool_calls": tool_calls,
    }


def check_guard_canary(stderr_text, expected_nonce, expected_sha=None, expected_allow_search=None):
    """Verify an unambiguous MMM_RO_GUARD_ACTIVE canary line in stderr.

    Security invariants:
    - Separates security tokens from trailing ``roots=...`` payloads so filesystem paths can never
      spoof security tokens.
    - Scans ALL lines in ``stderr_text`` matching ``MMM_RO_GUARD_ACTIVE`` (and ``expected_nonce``
      when provided); requires EXACTLY ONE matching line (rejects duplicate or contradictory lines).
    - Requires exact single ``sha256=<expected_sha>`` when ``expected_sha`` is provided.
    - Requires exact single ``search=1`` when ``expected_allow_search is True``, and exact single
      ``search=0`` when ``expected_allow_search is False`` (never accepts omitted ``search=``).
    """
    if not stderr_text or "MMM_RO_GUARD_ACTIVE" not in stderr_text:
        return False
    matched_sec_tokens = []
    for line in stderr_text.splitlines():
        raw_tokens = line.split()
        if "MMM_RO_GUARD_ACTIVE" not in raw_tokens:
            continue
        sec_tokens = []
        for tok in raw_tokens:
            if tok.startswith("roots="):
                break
            sec_tokens.append(tok)
        if "MMM_RO_GUARD_ACTIVE" not in sec_tokens:
            continue
        if expected_nonce:
            nonce_tokens = [tok for tok in sec_tokens if tok.startswith("nonce=")]
            if nonce_tokens != ["nonce=%s" % expected_nonce]:
                continue
        matched_sec_tokens.append(sec_tokens)
    if len(matched_sec_tokens) != 1:
        return False
    sec_tokens = matched_sec_tokens[0]
    if expected_sha:
        sha_tokens = [tok for tok in sec_tokens if tok.startswith("sha256=")]
        if sha_tokens != ["sha256=%s" % expected_sha]:
            return False
    search_tokens = [tok for tok in sec_tokens if tok.startswith("search=")]
    if expected_allow_search is True:
        return search_tokens == ["search=1"]
    if expected_allow_search is False:
        return search_tokens == ["search=0"]
    if search_tokens:
        return len(search_tokens) == 1 and search_tokens[0] in ("search=0", "search=1")
    return True


_BQ_PREFIX_RE = re.compile(r"^(?:[ \t]*>[ \t]?)+")
_ADVISORY_HDR_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?[*_`~]*[ \t]*(?:ADVISORY|NON[- ]?BLOCKING|非阻塞建议|非阻塞|改进建议)[ \t]*[*_`~]*[ \t]*(?:[:：].*)?$",
    re.I,
)
_BLOCKING_HDR_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+)?[*_`~]*[ \t]*(?:BLOCKING|CRITICAL|MUST[- ]?FIX|阻塞项|阻塞缺陷|阻塞问题)[ \t]*[*_`~]*[ \t]*(?:[:：].*)?$",
    re.I,
)
_ANY_MD_HDR_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+\S")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_BQ_ONE_RE = re.compile(r"^[ ]{0,3}>([ ]?)")
_THEMATIC_BREAK_RE = re.compile(r"^[ ]{0,3}(?:(?:\*[ ]*){3,}|(?:-[ ]*){3,}|(?:_[ ]*){3,})$")
_LIST_ONE_RE = re.compile(r"^([ ]{0,3}(?:[-*+]|\d{1,9}[.)]))([ ]+|$)")


def _expand_tabs_from_col(s, start_col=0):
    """Expand tabs in `s` to spaces using 4-column CommonMark tab stops starting at `start_col`."""
    if "\t" not in s:
        return s
    out = []
    col = start_col
    for ch in s:
        if ch == "\t":
            n = 4 - (col % 4)
            out.append(" " * n)
            col += n
        else:
            out.append(ch)
            col += 1
    return "".join(out)


def _match_containers(raw_line, containers):
    """Match active CommonMark block containers (('bq',) or ('list', width)) against `raw_line`.
    Returns (matched_count, remaining_space_expanded_text, is_blank_after_matched)."""
    rest = _expand_tabs_from_col(raw_line, 0)
    matched = 0
    for kind, width in containers:
        if kind == "bq":
            m = _BQ_ONE_RE.match(rest)
            if not m:
                return matched, rest, (not rest.strip())
            rest = rest[m.end():]
            matched += 1
        else:
            if not rest.strip():
                # Blank lines continue list items (but never blockquotes) per CommonMark.
                matched += 1
                rest = ""
                continue
            lead = len(rest) - len(rest.lstrip(" "))
            if lead < width:
                return matched, rest, False
            rest = rest[width:]
            matched += 1
    return matched, rest, (not rest.strip())


def _peel_new_containers(rest, containers):
    """Peel any new blockquote/list containers opening on `rest` and append to `containers`. Returns remaining text."""
    while True:
        m_bq = _BQ_ONE_RE.match(rest)
        if m_bq:
            containers.append(("bq", 0))
            rest = rest[m_bq.end():]
            continue
        if _THEMATIC_BREAK_RE.match(rest):
            # CommonMark §4.1: thematic breaks (`- - -`, `* * *`, `_ _ _`) take precedence over list markers.
            break
        m_list = _LIST_ONE_RE.match(rest)
        if m_list:
            marker, spaces = m_list.group(1), m_list.group(2)
            # CommonMark §5.2: >=5 spaces after marker starts an indented code block with content indent = len(marker)+1.
            adv = (len(marker) + 1) if (not spaces or len(spaces) >= 5) else (len(marker) + len(spaces))
            containers.append(("list", adv))
            rest = rest[adv:]
            continue
        break
    return rest


def _strip_fenced_code_blocks(text):
    """Remove Markdown fenced code blocks (``` or ~~~) using a CommonMark block-container stack (blockquotes + lists)."""
    if not text:
        return ""
    out_lines = []
    containers = []
    fence_char = None
    fence_len = 0
    fence_containers = None

    for line in text.splitlines():
        while True:
            if fence_char is not None:
                matched, rest, is_blank = _match_containers(line, fence_containers)
                if matched < len(fence_containers):
                    # Enclosing blockquote or list item ended: close the fence and re-evaluate this line outside it.
                    fence_char = None
                    fence_len = 0
                    fence_containers = None
                    containers = containers[:matched]
                    continue
                if not is_blank:
                    m_close = re.match(
                        r"^[ ]{0,3}" + re.escape(fence_char) + r"{" + str(fence_len) + r",}[ ]*$",
                        rest,
                    )
                    if m_close:
                        fence_char = None
                        fence_len = 0
                        fence_containers = None
                        break
                # Still inside the fenced code block: discard this line.
                break

            matched, rest, is_blank = _match_containers(line, containers)
            containers = containers[:matched]
            if is_blank:
                out_lines.append(line)
                break
            rest = _peel_new_containers(rest, containers)
            m_open = _FENCE_OPEN_RE.match(rest)
            if m_open:
                f_tok, f_info = m_open.group(1), m_open.group(2)
                if not (f_tok[0] == "`" and "`" in f_info):
                    fence_char = f_tok[0]
                    fence_len = len(f_tok)
                    fence_containers = list(containers)
                    break
            out_lines.append(line)
            break

    return "\n".join(out_lines)


def _extract_refs_from_text(text, limit=20):
    no_urls = URL_SPAN_RE.sub(" ", text or "")
    refs = []
    for m in FILE_LINE_RE.finditer(no_urls):
        tok = m.group(0).strip()
        if tok and len(tok) <= 240 and tok not in refs:
            refs.append(tok)
            if len(refs) >= limit:
                break
    return refs


def _md_heading_level(line):
    m = re.match(r"^[ \t]*(#{1,6})[ \t]+\S", line or "")
    return len(m.group(1)) if m else None


_LABEL_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$")
_LABEL_LIST_RE = re.compile(r"^(?:[-*+]|\d{1,9}[.)])[ \t]+(.*)$")
_LABEL_TOKEN_RE = re.compile(
    r"^(?:"
    r"(?P<adv>ADVISORY|NON[- ]?BLOCKING|NONBLOCKING|非阻塞建议|非阻塞|改进建议|NIT)"
    r"|"
    r"(?P<blk>BLOCKING|CRITICAL|MUST[- ]?FIX|阻塞项|阻塞缺陷|阻塞问题)"
    r")(?![A-Za-z0-9]|_(?=[A-Za-z0-9]))(.*)$",
    re.I,
)
_LABEL_BOUNDARY_RE = re.compile(r"^(?:[*_`~]|[ \t]*(?:$|[:：—–\[(（/\-]))")
_HEADING_SECTION_NOUN_RE = re.compile(
    r"^[ \t]+(?:issues?|findings?|defects?|bugs?|items?|notes?|suggestions?|comments?|remarks?|nits?|problems?)"
    r"[*_`~ \t]*(?:$|[:：—–\[(（/\-])",
    re.I,
)


def _peel_blockquote_and_indent(raw_line):
    """Expand tabs, peel leading blockquote prefixes, and return (indent, stripped_text)."""
    rest = _expand_tabs_from_col(raw_line or "", 0)
    while True:
        m_bq = _BQ_ONE_RE.match(rest)
        if not m_bq:
            break
        rest = rest[m_bq.end():]
    indent = len(rest) - len(rest.lstrip(" "))
    return indent, rest.lstrip(" ")


def _parse_review_label(raw_line):
    """Detect a BLOCKING/ADVISORY section header or inline item label at line start.
    Returns (kind, scope_kind, indent, h_lvl) or None.
    scope_kind is 'section', 'list_item', or 'para_item'.
    """
    indent, s = _peel_blockquote_and_indent(raw_line)
    if not s:
        return None
    h_lvl = None
    is_list = False
    m_h = _LABEL_HEADING_RE.match(s)
    if m_h:
        h_lvl = len(m_h.group(1))
        s = m_h.group(2).lstrip()
    else:
        m_l = _LABEL_LIST_RE.match(s)
        if m_l:
            is_list = True
            s = m_l.group(1).lstrip()

    s_no_emph = s.lstrip("*_`~")
    had_emph = (len(s_no_emph) < len(s))
    s_tok = s_no_emph.lstrip(" \t")
    m_tok = _LABEL_TOKEN_RE.match(s_tok)
    if not m_tok:
        return None

    kind = "advisory" if m_tok.group("adv") else "blocking"
    after = m_tok.group(3)
    # Require explicit label delimiter/closing-emphasis boundary EVEN inside Markdown headings (allowing
    # only standalone section nouns like "## BLOCKING Findings" / "## Advisory Notes"), so descriptive
    # subheadings like "### Blocking calls in the parser" under ## ADVISORY never open a blocking section.
    if not _LABEL_BOUNDARY_RE.match(after):
        if not (h_lvl is not None and _HEADING_SECTION_NOUN_RE.match(after)):
            return None
    if not had_emph and after and after[0] in "*_`~":
        return None

    if is_list:
        return kind, "list_item", indent, h_lvl

    no_urls = URL_SPAN_RE.sub(" ", raw_line or "")
    if FILE_LINE_RE.search(no_urls):
        return kind, "para_item", indent, h_lvl
    if h_lvl is not None:
        return kind, "section", indent, h_lvl

    # Non-heading, non-list: classify as a section header ONLY when (a) entire line is wrapped in a single
    # emphasis span (e.g. **BLOCKING — [HIGH] Title.** or **ADVISORY / 其余核验**), or (b) the label stands
    # alone / has only an optional parenthetical subtitle or trailing colon. Inline prose after closing emphasis
    # (e.g. "**ADVISORY [LOW]** Consider renaming later.") is scoped to the paragraph only so it cannot swallow
    # subsequent general findings after a blank line.
    s_trim = s.strip()
    is_whole_wrapped = bool(
        had_emph and (
            (s_trim.startswith("**") and s_trim.endswith("**") and len(s_trim) > 4 and "**" not in s_trim[2:-2])
            or (s_trim.startswith("__") and s_trim.endswith("__") and len(s_trim) > 4 and "__" not in s_trim[2:-2])
            or (s_trim.startswith("*") and not s_trim.startswith("**") and s_trim.endswith("*") and len(s_trim) > 2 and "*" not in s_trim[1:-1])
            or (s_trim.startswith("_") and not s_trim.startswith("__") and s_trim.endswith("_") and len(s_trim) > 2 and "_" not in s_trim[1:-1])
        )
    )
    if is_whole_wrapped:
        return kind, "section", indent, h_lvl
    rem = after.lstrip("*_`~").strip()
    rem_no_paren = re.sub(r"^(?:\([^)\n]{0,120}\)|（[^）\n]{0,120}）)[*_`~ \t]*", "", rem).strip()
    if not rem_no_paren or rem_no_paren in (":", "："):
        return kind, "section", indent, h_lvl
    return kind, "para_item", indent, h_lvl


def _split_review_sections(unquoted_text):
    """Separate explicit BLOCKING lines and non-ADVISORY lines, distinguishing section headings from inline items."""
    blocking_lines = []
    non_advisory_lines = []
    parent_section = "general"
    parent_level = 0
    inline_mode = None   # None, 'list_item', or 'para_item'
    inline_kind = None
    inline_indent = -1

    for line in (unquoted_text or "").splitlines():
        if REVIEW_FAIL_RE.match(line) or REVIEW_PASS_RE.match(line) or REVIEW_INVALID_RE.match(line):
            parent_section = "general"
            parent_level = 0
            inline_mode = None
            inline_kind = None
            inline_indent = -1
            non_advisory_lines.append(line)
            continue

        if not line.strip():
            if inline_mode == "para_item":
                inline_mode = None
                inline_kind = None
                inline_indent = -1
            continue

        parsed = _parse_review_label(line)
        if parsed is not None:
            kind, scope_kind, indent, h_lvl = parsed
            if scope_kind == "section":
                parent_section = kind
                parent_level = h_lvl or 2
                inline_mode = None
                inline_kind = None
                inline_indent = -1
                effective = kind
            else:
                inline_mode = scope_kind
                inline_kind = kind
                inline_indent = indent
                effective = kind
        else:
            cur_indent, cur_text = _peel_blockquote_and_indent(line)
            m_h = _LABEL_HEADING_RE.match(cur_text)
            h_lvl = len(m_h.group(1)) if m_h else None
            if h_lvl is not None:
                inline_mode = None
                inline_kind = None
                inline_indent = -1
                if parent_section != "general" and h_lvl <= parent_level:
                    parent_section = "general"
                    parent_level = 0
            elif inline_mode == "list_item" and cur_indent <= inline_indent:
                inline_mode = None
                inline_kind = None
                inline_indent = -1
            effective = inline_kind if inline_mode else parent_section

        if effective == "blocking":
            blocking_lines.append(line)
            non_advisory_lines.append(line)
        elif effective != "advisory":
            non_advisory_lines.append(line)
    return "\n".join(blocking_lines), "\n".join(non_advisory_lines)


def _substantive_fail_body_len(unquoted_text):
    kept = []
    for line in unquoted_text.splitlines():
        if REVIEW_FAIL_RE.match(line) or REVIEW_PASS_RE.match(line) or REVIEW_INVALID_RE.match(line):
            continue
        kept.append(line)
    body = " ".join(kept)
    body = re.sub(r"\s+", " ", body).strip()
    return len(body)


def parse_review_verdict_detail(report_text):
    """Return structured verdict dict: verdict, raw_verdict, invalid_reason, evidence_grade, file_line_refs."""
    base = {
        "verdict": "INVALID",
        "raw_verdict": None,
        "invalid_reason": None,
        "evidence_grade": None,
        "file_line_refs": [],
    }
    if not report_text or len(report_text.strip()) < 10:
        base["invalid_reason"] = "empty_or_short"
        return base

    unquoted = _strip_fenced_code_blocks(report_text)
    has_fail = bool(REVIEW_FAIL_RE.search(unquoted))
    has_invalid = bool(REVIEW_INVALID_RE.search(unquoted))
    has_pass = bool(REVIEW_PASS_RE.search(unquoted))

    blocking_txt, non_adv_txt = _split_review_sections(unquoted)
    blocking_refs = _extract_refs_from_text(blocking_txt, limit=20)
    non_adv_refs = _extract_refs_from_text(non_adv_txt, limit=20)
    refs = blocking_refs if blocking_refs else non_adv_refs
    base["file_line_refs"] = refs

    if has_fail:
        base["raw_verdict"] = "FAIL"
        if not refs:
            base["verdict"] = "INVALID"
            base["invalid_reason"] = "fail_missing_file_line"
            base["evidence_grade"] = "weak"
            return base
        body_len = _substantive_fail_body_len(unquoted)
        if body_len < 20:
            base["verdict"] = "INVALID"
            base["invalid_reason"] = "fail_body_too_short"
            base["evidence_grade"] = "weak"
            return base
        has_inv = bool(INVARIANT_HINT_RE.search(unquoted))
        has_imp = bool(IMPACT_HINT_RE.search(unquoted))
        base["verdict"] = "FAIL"
        base["invalid_reason"] = None
        base["evidence_grade"] = "strong" if (has_inv and has_imp) else "structural"
        return base
    if has_invalid:
        base["raw_verdict"] = "INVALID"
        base["verdict"] = "INVALID"
        base["invalid_reason"] = "explicit_invalid"
        return base
    if has_pass:
        base["raw_verdict"] = "PASS"
        base["verdict"] = "PASS"
        base["invalid_reason"] = None
        return base
    base["invalid_reason"] = "missing_verdict_line"
    return base


def parse_review_verdict(report_text):
    """Return 'PASS', 'FAIL', or 'INVALID' using standalone verdict-line & structural evidence matching."""
    return parse_review_verdict_detail(report_text)["verdict"]


def has_valid_arbitration_report(report_text):
    """Return True if report_text has a non-fenced ARBITRATION/仲裁结论 line with a concrete non-template decision."""
    if not isinstance(report_text, str) or not report_text.strip():
        return False
    unquoted = _strip_fenced_code_blocks(report_text)
    expanded = "\n".join(_expand_tabs_from_col(ln, 0) for ln in unquoted.splitlines())
    for m in ARBITRATION_RE.finditer(expanded):
        tail = m.group(1).strip().strip("*_`~").strip()
        if not tail or _ARB_TEMPLATE_PLACEHOLDER_RE.search(tail) or _ARB_NON_DECISION_RE.match(tail) or _ARB_WITHHELD_RE.search(tail):
            continue
        word_chars = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", tail)
        if len(word_chars) >= 2 and _ARB_DECISION_OK_RE.match(tail):
            return True
    return False


def _norm_win_path(p):
    p = os.path.realpath(p)
    return os.path.normcase(p)


def path_within_roots(target_path, cwd, allowed_roots):
    if not isinstance(target_path, str) or "\x00" in target_path:
        return False
    t = target_path.strip() or "."
    abs_p = os.path.abspath(os.path.join(cwd, t))
    real_p = _norm_win_path(abs_p)
    for r in allowed_roots:
        rk = _norm_win_path(r)
        if real_p == rk or real_p.startswith(rk + os.sep):
            return True
    return False


def _extract_ro_path_args(args):
    if not isinstance(args, dict):
        return []
    found = []
    for k, val in args.items():
        if val is not None and str(k).lower() in _RO_PATH_ARG_KEYS_LOWER:
            found.append((k, val))
    return found


def is_pure_ancestor_rel_path(target_path):
    """Return True strictly for pure relative ancestor traversal like '..' or '../..' (never absolute/UNC/drive/subpath)."""
    if not isinstance(target_path, str):
        return False
    t = target_path.strip()
    if not t or any(ord(c) < 0x20 for c in t):
        return False
    if ":" in t or t.startswith("/") or t.startswith("\\"):
        return False
    parts = [p for p in re.split(r"[/\\]+", t) if p != ""]
    if not parts:
        return False
    has_dotdot = False
    for p in parts:
        if p == "..":
            has_dotdot = True
        elif p == ".":
            continue
        else:
            return False
    return has_dotdot


def _check_single_ro_tool_call(tname, args, runner_kind, cwd, allowed_roots, prot_re=None, allow_search=False):
    if runner_kind == "pi" and allow_search and tname in RO_SEARCH_TOOLS_PI:
        if _extract_ro_path_args(args):
            return ["search_tool_path_arg:%s" % tname]
        return []
    allowed_set = RO_TOOLS_PI if runner_kind == "pi" else RO_TOOLS_AGY
    if tname not in allowed_set:
        return ["disallowed_tool:%s" % tname]
    violations = []
    for _k, target in _extract_ro_path_args(args):
        tstr = str(target)
        if not path_within_roots(tstr, cwd, allowed_roots):
            violations.append("path_escape:%s:%s" % (tname, tstr[:120]))
        elif prot_re:
            abs_p = os.path.realpath(os.path.join(cwd, tstr))
            for r in allowed_roots:
                rr = os.path.realpath(r)
                if os.path.normcase(abs_p).startswith(os.path.normcase(rr) + os.sep):
                    rel = os.path.relpath(abs_p, rr).replace("\\", "/")
                    if prot_re.search(rel):
                        violations.append("protected_path:%s:%s" % (tname, rel))
                    break
    return violations


def _soft_ls_probe_candidate(tname, args, cwd, allowed_roots, prot_re=None):
    """Return (True, target_str, viol_str) if this call qualifies as a soft ls ancestor probe candidate."""
    if tname != "ls" or not isinstance(args, dict):
        return False, None, None
    path_items = _extract_ro_path_args(args)
    if len(path_items) != 1:
        return False, None, None
    raw_target = path_items[0][1]
    if not is_pure_ancestor_rel_path(raw_target):
        return False, None, None
    tclean = raw_target.strip()
    viols = _check_single_ro_tool_call(tname, args, "pi", cwd, allowed_roots, prot_re=prot_re)
    if len(viols) == 1 and viols[0].startswith("path_escape:ls:"):
        return True, tclean, viols[0]
    return False, None, None


def audit_readonly_tool_calls(
    tool_calls,
    runner_kind,
    cwd,
    allowed_roots,
    prot_re=None,
    *,
    allow_search=False,
    tool_executions=None,
    soft_probe_limit=0,
    guard_canary_ok=False,
    soft_probes_out=None,
):
    """Return list of violation strings if any tool call is non-readonly or escapes allowed_roots."""
    if runner_kind == "pi" and tool_executions is not None:
        violations = []
        soft_probes = []
        soft_allowed = bool(guard_canary_ok and soft_probe_limit > 0 and not allow_search)
        for rec in tool_executions:
            tname = str(rec.get("tool_name") or "")
            targs = rec.get("args") or {}
            res_txt = str(rec.get("result_text") or "")
            if rec.get("end_before_start"):
                violations.append("end_before_start:%s" % (tname or "unknown"))
                continue
            if rec.get("end_tool_mismatch"):
                violations.append("tool_name_mismatch:%s:%s" % (tname or "unknown", rec.get("end_tool_mismatch")))
            if rec.get("duplicate_id"):
                violations.append("duplicate_tool_call_id:%s" % (tname or "unknown"))
            viols = _check_single_ro_tool_call(
                tname, targs, "pi", cwd, allowed_roots, prot_re=prot_re, allow_search=allow_search
            )
            if not viols:
                if rec.get("is_error") is True and "MMM_RO_GUARD" in res_txt:
                    violations.append("guard_blocked:%s" % (tname or "unknown"))
                continue
            if soft_allowed:
                is_cand, tclean, vstr = _soft_ls_probe_candidate(tname, targs, cwd, allowed_roots, prot_re=prot_re)
                expected_msg = ("MMM_RO_GUARD blocked path outside allowed roots: %s" % tclean) if tclean else ""
                if (is_cand
                        and rec.get("call_id")
                        and not rec.get("duplicate_id")
                        and not rec.get("end_tool_mismatch")
                        and rec.get("has_end") is True
                        and rec.get("is_error") is True
                        and res_txt.strip() == expected_msg
                        and len(soft_probes) < soft_probe_limit):
                    soft_probes.append(vstr)
                    continue
            violations.extend(viols)
        if isinstance(soft_probes_out, list):
            soft_probes_out.extend(soft_probes)
        return violations

    violations = []
    for tname, args in (tool_calls or []):
        violations.extend(_check_single_ro_tool_call(
            tname, args, runner_kind, cwd, allowed_roots, prot_re=prot_re, allow_search=allow_search
        ))
    return violations


def _strip_rel_prefix(rel_posix, convert_backslash=True):
    norm = str(rel_posix)
    if convert_backslash:
        norm = norm.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_protected_rel(rel_posix, prot_re, prot_dirs):
    norm = _strip_rel_prefix(rel_posix, convert_backslash=True)
    if prot_re and prot_re.search(norm):
        return True
    for d in (prot_dirs or []):
        dn = _strip_rel_prefix(str(d), convert_backslash=True).strip("/")
        if dn and (norm == dn or norm.startswith(dn + "/")):
            return True
    return False


def export_readonly_snapshot(wt, sha, dst_dir, prot_re=None, prot_dirs=None):
    """Export commit `sha` directly from git blobs (bypassing export-ignore & stripping symlinks/protected paths), with deadlock-free async stdin writer and collision/completeness verification."""
    os.makedirs(dst_dir, exist_ok=True)
    raw_tree = subprocess.check_output(["git", "ls-tree", "-r", "-z", sha], cwd=wt)
    allowed_blobs = {}
    skipped_symlinks = []
    skipped_protected = []
    for entry in raw_tree.split(b"\x00"):
        if not entry or b"\t" not in entry:
            continue
        meta, path_b = entry.split(b"\t", 1)
        # Preserve raw POSIX git path separators; never fold literal '\' into '/'!
        rel = _strip_rel_prefix(os.fsdecode(path_b), convert_backslash=False)
        meta_parts = meta.decode("ascii", errors="ignore").split()
        mode = meta_parts[0] if len(meta_parts) >= 1 else ""
        obj_type = meta_parts[1] if len(meta_parts) >= 2 else ""
        blob_sha = meta_parts[2] if len(meta_parts) >= 3 else ""
        if mode == "120000":
            skipped_symlinks.append(rel)
            continue
        if _is_protected_rel(rel, prot_re, prot_dirs):
            skipped_protected.append(rel)
            continue
        if mode in ("100644", "100755") and obj_type == "blob" and blob_sha:
            if os.name == "nt" and "\\" in rel:
                raise RuntimeError("snapshot 包含 Windows 非法反斜杠文件名：%s" % repr(rel))
            if rel in allowed_blobs:
                raise RuntimeError("snapshot 检测到重复树路径键冲突：%s" % repr(rel))
            allowed_blobs[rel] = blob_sha

    extracted = []
    dst_real = os.path.realpath(dst_dir)
    if allowed_blobs:
        ordered = sorted(allowed_blobs.items())
        proc = subprocess.Popen(
            ["git", "cat-file", "--batch"],
            cwd=wt,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        writer_err = []
        def _feed_stdin():
            try:
                assert proc.stdin is not None
                for _rel, bsha in ordered:
                    proc.stdin.write((bsha + "\n").encode("ascii"))
                proc.stdin.flush()
            except BaseException as exc:
                writer_err.append(exc)
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
        feeder = threading.Thread(target=_feed_stdin, daemon=True)
        feeder.start()
        try:
            assert proc.stdout is not None
            for rel, bsha in ordered:
                hdr = proc.stdout.readline()
                if not hdr:
                    raise RuntimeError("git cat-file --batch 提前结束，缺失对象 %s (%s)" % (rel, bsha))
                hparts = hdr.decode("ascii", errors="replace").strip().split()
                if len(hparts) < 3 or hparts[1] != "blob":
                    raise RuntimeError("git cat-file --batch 无法读取 blob %s (%s): %s" % (rel, bsha, hdr))
                size = int(hparts[2])
                data = proc.stdout.read(size)
                if len(data) != size:
                    raise RuntimeError("git cat-file --batch 读取长度不足 %s (%d != %d)" % (rel, len(data), size))
                # Consume trailing newline emitted by --batch
                proc.stdout.read(1)
                parts = rel.split("/")
                if any(p in ("", ".", "..") for p in parts):
                    raise RuntimeError("snapshot 检测到非法相对路径：%s" % rel)
                target = os.path.realpath(os.path.join(dst_real, *parts))
                if not (os.path.normcase(target) == os.path.normcase(dst_real)
                        or os.path.normcase(target).startswith(os.path.normcase(dst_real) + os.sep)):
                    raise RuntimeError("snapshot 目标路径逃逸：%s" % rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as out_f:
                    out_f.write(data)
                try:
                    os.chmod(target, stat.S_IREAD)
                except OSError:
                    pass
                extracted.append(rel)
            feeder.join(timeout=10)
            if writer_err:
                raise RuntimeError("git cat-file --batch stdin 写入异常：%s" % writer_err[0])
            rc_cat = proc.wait()
            if rc_cat != 0:
                err_b = proc.stderr.read() if proc.stderr else b""
                raise RuntimeError("git cat-file --batch 失败（rc=%d）：%s" % (rc_cat, err_b.decode("utf-8", errors="replace")))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            feeder.join(timeout=2)

    if set(extracted) != set(allowed_blobs.keys()):
        missing = sorted(set(allowed_blobs.keys()) - set(extracted))
        raise RuntimeError("snapshot 导出不完整，缺失文件：%s" % missing[:10])

    # Verify zero symlinks/reparse points exist anywhere in snapshot tree
    for root, dirs, files in os.walk(dst_real, followlinks=False):
        for name in dirs + files:
            full = os.path.join(root, name)
            if os.path.islink(full):
                raise RuntimeError("snapshot 包含非法符号链接：%s" % full)
            if os.name == "nt":
                try:
                    st = os.lstat(full)
                    if getattr(st, "st_reparse_tag", 0):
                        raise RuntimeError("snapshot 包含非法重解析点：%s" % full)
                except OSError:
                    pass
    return {
        "files": sorted(extracted),
        "skipped_symlinks": sorted(skipped_symlinks),
        "skipped_protected": sorted(skipped_protected),
    }


def make_dir_writable_and_rmtree(path):
    if not path or not os.path.exists(path):
        return
    def _onerror(func, p, _exc):
        try:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_onerror)


def build_sanitized_diff(wt, prev_sha, head_sha, prot_re=None, prot_dirs=None):
    """Build diff prev_sha..head_sha; fail-closed if ANY touched/renamed/deleted path hits protected rules."""
    raw = subprocess.check_output(
        ["git", "diff", "--name-status", "-z", prev_sha, head_sha], cwd=wt
    )
    parts = [os.fsdecode(x) for x in raw.split(b"\x00") if x]
    i = 0
    touched = []
    while i < len(parts):
        status = parts[i]
        i += 1
        if status.startswith(("R", "C")) and i + 1 < len(parts):
            touched.append(parts[i])
            touched.append(parts[i + 1])
            i += 2
        elif i < len(parts):
            touched.append(parts[i])
            i += 1
    bad = [p for p in touched if _is_protected_rel(p, prot_re, prot_dirs)]
    if bad:
        raise RuntimeError("增量 diff 涉及受保护禁区路径，拒绝注入审查提示：%s" % bad[:10])
    diff_txt = subprocess.check_output(
        ["git", "diff", prev_sha, head_sha], cwd=wt, text=True, encoding="utf-8", errors="replace"
    )
    return diff_txt


class StreamWatchdogState:
    """Tracks substantive vs pure-thinking progress across streaming JSONL logs."""
    def __init__(
        self,
        now_ts,
        allow_soft_ls_probe=False,
        soft_probe_limit=2,
        soft_probe_timeout_sec=5.0,
        err_log_path=None,
        guard_nonce=None,
        guard_sha=None,
        allow_search=False,
    ):
        self.offset = 0
        self.partial = ""
        self.last_substantive_ts = now_ts
        self.pure_thinking_since = None
        self.saw_thinking = False
        self.boundary_violation = None
        self.allow_soft_ls_probe = bool(allow_soft_ls_probe)
        self.soft_probe_limit = int(soft_probe_limit)
        self.soft_probe_timeout_sec = float(soft_probe_timeout_sec)
        self.err_log_path = err_log_path
        self.guard_nonce = guard_nonce
        self.guard_sha = guard_sha
        self.allow_search = bool(allow_search)
        self.pending_soft_probes = {}
        self.seen_call_ids = set()
        self.seen_calls = {}
        self.ended_call_ids = set()
        self.soft_boundary_probes = []
        self._canary_verified_live = False

    def _live_canary_ok(self):
        if self._canary_verified_live:
            return True
        if self.err_log_path is None and self.guard_nonce is None:
            return True
        if not self.err_log_path or not os.path.isfile(self.err_log_path):
            return False
        try:
            txt = open(self.err_log_path, encoding="utf-8", errors="replace").read()
        except OSError:
            return False
        if check_guard_canary(
            txt, self.guard_nonce, self.guard_sha, expected_allow_search=self.allow_search
        ):
            self._canary_verified_live = True
            return True
        return False

    def _check_pending_soft_timeouts(self, now_ts):
        if self.boundary_violation or not self.pending_soft_probes:
            return
        for _cid, info in list(self.pending_soft_probes.items()):
            if (now_ts - info["started_at"]) >= self.soft_probe_timeout_sec:
                self.boundary_violation = info["viol"] + ":unconfirmed_timeout"
                return

    def poll_file(self, log_path, now_ts, runner_kind=None, cwd=None, allowed_roots=None, prot_re=None, on_event=None):
        self._check_pending_soft_timeouts(now_ts)
        if not log_path or not os.path.isfile(log_path):
            return
        try:
            sz = os.path.getsize(log_path)
        except OSError:
            return
        if sz <= self.offset:
            return
        try:
            with open(log_path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read(sz - self.offset)
            self.offset += len(chunk)
        except OSError:
            return
        text = self.partial + chunk.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self.partial = lines.pop()
        for raw in lines:
            line = raw.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            ev = obj.get("type") or obj.get("event")
            ame = obj.get("assistantMessageEvent") if isinstance(obj.get("assistantMessageEvent"), dict) else {}
            su = obj.get("step_update") if (ev == "step_update" and isinstance(obj.get("step_update"), dict)) else {}
            cdx_item = obj.get("item") if (runner_kind == "codex" and ev in ("item.started", "item.completed") and isinstance(obj.get("item"), dict)) else {}
            cdx_itype = str(cdx_item.get("type") or "").strip().lower() if cdx_item else ""
            is_think = (
                (ev == "thinking_delta")
                or (ev == "message_update" and ame.get("type") == "thinking_delta")
                or (ev == "step_update" and (
                    su.get("step_type") in ("thought", "thinking", "reasoning")
                    or bool(su.get("thinking_delta"))
                ) and su.get("step_type") != "tool")
                or (runner_kind == "codex" and cdx_itype == "reasoning")
            )
            if is_think:
                self.saw_thinking = True
                if self.pure_thinking_since is None:
                    self.pure_thinking_since = now_ts
                if on_event is not None and not self.boundary_violation:
                    delta_txt = obj.get("delta") or ame.get("delta") or su.get("thinking_delta") or cdx_item.get("text") or ""
                    try:
                        on_event(
                            "thinking",
                            delta_chars=len(str(delta_txt)),
                            pure_thinking_sec=max(0.0, now_ts - self.pure_thinking_since),
                        )
                    except Exception:
                        pass
                continue
            # Check substantive progress events
            is_substantive = False
            if ev in ("tool_execution_start", "tool_execution_end", "turn_end", "agent_end", "message_end", "result", "auto_retry_end"):
                is_substantive = True
            elif ev == "message_update" and ame.get("type") in ("text_delta", "toolcall_start", "toolcall_end"):
                is_substantive = True
            elif ev == "step_update":
                if su.get("step_type") == "tool" or su.get("text_delta"):
                    is_substantive = True
            elif runner_kind == "codex":
                if ev == "turn.completed" or cdx_itype in ("command_execution", "file_change", "mcp_tool_call", "agent_message"):
                    is_substantive = True
            if is_substantive:
                self.last_substantive_ts = now_ts
                self.pure_thinking_since = None
            suppress_ui_event = False
            # Live backup path check for read-only runs MUST run BEFORE any UI projection!
            if allowed_roots and runner_kind == "pi" and ev == "tool_execution_start":
                tname = str(obj.get("toolName") or "")
                targs = obj.get("args") or {}
                cid = obj.get("toolCallId")
                cid_ok = isinstance(cid, str) and bool(cid.strip())
                if cid_ok and cid in self.seen_call_ids:
                    self.boundary_violation = "duplicate_tool_call_id:%s" % (tname or "unknown")
                else:
                    viols = audit_readonly_tool_calls(
                        [(tname, targs)], "pi", cwd or "", allowed_roots, prot_re=prot_re,
                        allow_search=self.allow_search,
                    )
                    if viols:
                        is_cand, tclean, vstr = _soft_ls_probe_candidate(tname, targs, cwd or "", allowed_roots, prot_re=prot_re)
                        total_soft = len(self.soft_boundary_probes) + len(self.pending_soft_probes)
                        if (self.allow_soft_ls_probe
                                and not self.allow_search
                                and is_cand
                                and cid_ok
                                and total_soft < self.soft_probe_limit
                                and self._live_canary_ok()):
                            self.seen_call_ids.add(cid)
                            self.seen_calls[cid] = tname
                            self.pending_soft_probes[cid] = {
                                "started_at": now_ts,
                                "viol": vstr,
                                "target": tclean,
                            }
                            suppress_ui_event = True
                        else:
                            self.boundary_violation = viols[0]
                    elif cid_ok:
                        self.seen_call_ids.add(cid)
                        self.seen_calls[cid] = tname
            elif allowed_roots and runner_kind == "pi" and ev == "tool_execution_end":
                cid = obj.get("toolCallId")
                cid_ok = isinstance(cid, str) and bool(cid.strip())
                end_tname = str(obj.get("toolName") or "")
                res_text = _extract_tool_result_text(obj.get("result")).strip()
                allowed_end_set = (RO_TOOLS_PI | RO_SEARCH_TOOLS_PI) if self.allow_search else RO_TOOLS_PI
                if cid_ok and cid in self.pending_soft_probes:
                    info = self.pending_soft_probes.pop(cid)
                    self.ended_call_ids.add(cid)
                    expected_msg = "MMM_RO_GUARD blocked path outside allowed roots: %s" % info["target"]
                    if obj.get("isError") is True and end_tname in ("", "ls") and res_text == expected_msg:
                        self.soft_boundary_probes.append(info["viol"])
                        suppress_ui_event = True
                    else:
                        self.boundary_violation = info["viol"] + ":not_guard_blocked"
                elif not cid_ok or cid not in self.seen_call_ids:
                    self.boundary_violation = "end_before_start:%s" % (end_tname or "unknown")
                elif cid in self.ended_call_ids:
                    self.boundary_violation = "duplicate_tool_call_id:%s" % (end_tname or "unknown")
                elif end_tname and self.seen_calls.get(cid) and end_tname != self.seen_calls[cid]:
                    self.boundary_violation = "tool_name_mismatch:%s:%s" % (self.seen_calls[cid], end_tname)
                elif end_tname and end_tname not in allowed_end_set:
                    self.boundary_violation = "disallowed_tool:%s" % end_tname
                elif obj.get("isError") is True and "MMM_RO_GUARD" in res_text:
                    self.boundary_violation = "guard_blocked:%s" % (end_tname or self.seen_calls.get(cid) or "unknown")
                else:
                    self.ended_call_ids.add(cid)
            elif allowed_roots and runner_kind == "agy" and ev == "step_update":
                su = obj.get("step_update") or {}
                if su.get("step_type") == "tool":
                    tinfo = su.get("tool_info") or {}
                    tname = str(su.get("tool_name") or tinfo.get("name") or "")
                    if tname:
                        viols = audit_readonly_tool_calls(
                            [(tname, tinfo.get("parameters") or {})],
                            "agy", cwd or "", allowed_roots, prot_re=prot_re
                        )
                        if viols:
                            self.boundary_violation = viols[0]
            if on_event is not None and not self.boundary_violation and not suppress_ui_event:
                try:
                    if ev == "tool_execution_start":
                        on_event("tool_start", tool_name=str(obj.get("toolName") or ""), tool_args=obj.get("args"))
                    elif ev == "tool_execution_end":
                        on_event("tool_end", tool_name=str(obj.get("toolName") or ""))
                    elif ev == "step_update" and su.get("step_type") == "tool":
                        tinfo = su.get("tool_info") or {}
                        tname = str(su.get("tool_name") or tinfo.get("name") or "")
                        if tname:
                            st_u = str(su.get("state") or "").upper()
                            if st_u == "DONE":
                                on_event("tool_end", tool_name=tname)
                            else:
                                on_event("tool_start", tool_name=tname, tool_args=tinfo.get("parameters"))
                    elif runner_kind == "codex" and cdx_itype == "command_execution":
                        if ev == "item.started":
                            on_event("tool_start", tool_name="shell", tool_args={"command": str(cdx_item.get("command") or "")})
                        elif ev == "item.completed":
                            on_event("tool_end", tool_name="shell")
                    elif runner_kind == "codex" and cdx_itype == "file_change":
                        changes = cdx_item.get("changes")
                        first_path = ""
                        if isinstance(changes, list) and changes and isinstance(changes[0], dict):
                            first_path = str(changes[0].get("path") or "")
                        if ev == "item.started":
                            on_event("tool_start", tool_name="edit", tool_args={"path": first_path} if first_path else {})
                        elif ev == "item.completed":
                            on_event("tool_end", tool_name="edit")
                    elif runner_kind == "codex" and cdx_itype == "mcp_tool_call":
                        if ev == "item.started":
                            on_event("tool_start", tool_name="mcp", tool_args={})
                        elif ev == "item.completed":
                            on_event("tool_end", tool_name="mcp")
                except Exception:
                    pass
        self._check_pending_soft_timeouts(now_ts)


def _family_of_model(m):
    s = str(m or "").strip().lower()
    for p in ("gpt-", "grok-", "gemini-", "claude-"):
        if s.startswith(p):
            return p[:-1]
    return "unknown"


_REF_COLON_RE = re.compile(r"^(.+?)(?:[:：]L?|#L)(\d{1,9})$", re.I)
_REF_TEXT_LINE_RE = re.compile(
    r"^(.+?)\s*(?:第\s*(\d{1,9})\s*行|\(\s*line\s+(\d{1,9})\s*\)|,\s*line\s+(\d{1,9}))$",
    re.I,
)
_TRANSIENT_NON_BILLABLE_REASONS = frozenset({"quota", "network", "auth", "interrupted", "orphaned"})


def _normalize_file_line_ref(raw_ref):
    """Return (norm_file, norm_ref) for canonical defect fingerprinting, safely bounding malformed historical refs."""
    if not isinstance(raw_ref, str):
        return None, None
    s = raw_ref.strip().strip("`").strip()
    if not s or len(s) > 300:
        return None, None
    file_part = None
    line_num = None
    m = _REF_COLON_RE.match(s)
    if m:
        file_part, line_num = m.group(1), m.group(2)
    else:
        m2 = _REF_TEXT_LINE_RE.match(s)
        if m2:
            file_part = m2.group(1)
            line_num = m2.group(2) or m2.group(3) or m2.group(4)
    if file_part is not None and line_num is not None:
        nf = _strip_rel_prefix(file_part.strip().strip("`").strip(), convert_backslash=True).lower()
        ln = line_num.lstrip("0") or "0"
        if nf:
            return nf, "%s:%s" % (nf, ln)
    fallback = _strip_rel_prefix(s, convert_backslash=True).lower()
    return (fallback, fallback) if fallback else (None, None)


def _ordered_shas(sha_order, sha_commit_seq):
    """Sort reviewed SHAs by commit order first, preserving first-seen order for synthetic uncommitted SHAs."""
    indexed = list(enumerate(sha_order))
    indexed.sort(key=lambda pair: (0, sha_commit_seq[pair[1]]) if pair[1] in sha_commit_seq else (1, pair[0]))
    return [sha for _idx, sha in indexed]


def _evaluate_stagnation_epoch(sha_order, sha_outcomes, sha_commit_seq, stagnation_repeat_arb):
    """Evaluate same-point stagnation repeats inside the post-last-arbitration epoch (in commit order)."""
    stagnation_repeat_count = 0
    stagnation_latched = False
    consec_fail_shas = []
    prev_fail_refs = None
    prev_fail_files = None
    prev_fail_count = None
    prev_fail_missing_meta = False

    for sha in _ordered_shas(sha_order, sha_commit_seq):
        rec = sha_outcomes.get(sha)
        if not rec:
            continue
        if rec["has_fail"]:
            consec_fail_shas.append(sha)
            cur_refs = rec["fail_refs"]
            cur_files = rec["fail_files"]
            cur_missing = rec["fail_missing_refs_meta"] or (len(cur_refs) == 0)
            cur_count = len(cur_refs)

            if prev_fail_refs is not None:
                same_ref_overlap = bool(cur_refs & prev_fail_refs)
                same_file_stagnant = bool(cur_files & prev_fail_files) and (cur_count >= prev_fail_count)
                if cur_missing or prev_fail_missing_meta or same_ref_overlap or same_file_stagnant:
                    stagnation_repeat_count = 2 if stagnation_repeat_count == 0 else (stagnation_repeat_count + 1)
                    if stagnation_repeat_count >= stagnation_repeat_arb:
                        stagnation_latched = True
                elif not stagnation_latched:
                    stagnation_repeat_count = 0

            prev_fail_refs = set(cur_refs)
            prev_fail_files = set(cur_files)
            prev_fail_count = cur_count
            prev_fail_missing_meta = cur_missing
        elif rec["has_pass"] or rec["has_review_pass"]:
            if not stagnation_latched:
                stagnation_repeat_count = 0
                consec_fail_shas = []
                prev_fail_refs = None
                prev_fail_files = None
                prev_fail_count = None
                prev_fail_missing_meta = False

    return stagnation_repeat_count, consec_fail_shas


def _evaluate_non_converging_history(all_sha_order, all_sha_outcomes, sha_commit_seq, non_converging_fail_limit):
    """Evaluate block-wide non-converging FAIL streak across arbitrations (in commit order)."""
    non_converging_streak = 0
    prev_fail_count = None
    prev_fail_missing_meta = False
    seen_fail_refs = set()

    for sha in _ordered_shas(all_sha_order, sha_commit_seq):
        rec = all_sha_outcomes.get(sha)
        if not rec:
            continue
        if rec["has_fail"]:
            cur_refs = rec["fail_refs"]
            cur_missing = rec["fail_missing_refs_meta"] or (len(cur_refs) == 0)
            cur_count = len(cur_refs)
            returned_to_seen = bool(cur_refs & seen_fail_refs)

            if prev_fail_count is not None:
                is_converging = (
                    (not cur_missing)
                    and (not prev_fail_missing_meta)
                    and (cur_count < prev_fail_count)
                    and (not returned_to_seen)
                )
                if not is_converging:
                    non_converging_streak = 2 if non_converging_streak == 0 else (non_converging_streak + 1)
                elif non_converging_streak < non_converging_fail_limit:
                    non_converging_streak = 0
            elif returned_to_seen:
                # First failing SHA after a clean PASS counts as 1 failing SHA (retaining historical recurrence evidence without double-counting).
                non_converging_streak = max(non_converging_streak, 1)

            prev_fail_count = cur_count
            prev_fail_missing_meta = cur_missing
            seen_fail_refs.update(cur_refs)
        elif rec["has_pass"] or rec["has_review_pass"]:
            if non_converging_streak < non_converging_fail_limit:
                non_converging_streak = 0
                prev_fail_count = None
                prev_fail_missing_meta = False

    return non_converging_streak


def _ensure_epoch_sha(sha_order, sha_outcomes, sha):
    rec = sha_outcomes.get(sha)
    if rec is None:
        rec = {
            "has_fail": False,
            "has_pass": False,
            "has_review_pass": False,
            "fail_refs": set(),
            "fail_files": set(),
            "fail_missing_refs_meta": False,
        }
        sha_outcomes[sha] = rec
        sha_order.append(sha)
    return rec


def _record_fail_refs_into(rec, raw_refs):
    rec["has_fail"] = True
    if isinstance(raw_refs, list):
        parsed_any = False
        for item in raw_refs:
            nf, nref = _normalize_file_line_ref(item)
            if nf and nref:
                rec["fail_files"].add(nf)
                rec["fail_refs"].add(nref)
                parsed_any = True
        if not parsed_any:
            rec["fail_missing_refs_meta"] = True
    else:
        rec["fail_missing_refs_meta"] = True


def compute_block_budget(block_name, audit_rows, policy=None, git_commit_count=0, family_fn=None):
    """Compute progress-aware round/commit/stagnation budget for `block_name` from audit_rows."""
    fam_of = family_fn or _family_of_model
    caps = (policy or DEFAULT_POLICY).get("round_caps") or DEFAULT_POLICY["round_caps"]
    soft_warn_rounds = int(caps.get("soft_warn_rounds", 5))
    base_eff_max = int(caps.get("effective_repair_max", 12))
    bare_warn = int(caps.get("bare_commit_warn", 10))
    base_bare_max = int(caps.get("bare_commit_max", 18))
    stagnation_repeat_arb = int(caps.get("stagnation_repeat_arbitrate", caps.get("consec_review_fail_arbitrate", 2)))
    non_converging_fail_stop = int(caps.get("non_converging_fail_stop", 4))
    consec_gate_fail_arb = int(caps.get("consec_gate_fail_arbitrate", 2))
    override_bonus = int(caps.get("override_once_bonus", 4))

    event_commits = 0
    committed_shas = []
    committed_sha_set = set()
    base_shas = set()
    merged_integration_shas = set()
    saw_merge = False
    post_merge_block_activity = False
    sha_commit_seq = {}
    gated_or_reviewed_shas = set()
    post_override_shas = set()
    writer_closed_shas = set()
    override_count = 0

    consec_gate_fails = 0
    gate_arb_latched = False
    # Track stagnation per arbitration epoch, and non-convergence continuously across the block (ordered by commit seq).
    epoch_sha_order = []
    epoch_sha_outcomes = {}
    all_sha_order = []
    all_sha_outcomes = {}
    cum_review_fail_shas = set()
    last_disputing_reviewer_models = []
    seen_writer_fams = set()
    seen_tw_fams = set()
    pending_ok_since_commit = 0
    prior_uncommitted_writers = 0

    for _ev_file, _lineno, row in audit_rows:
        if row.get("block") != block_name:
            continue
        kind = row.get("event")
        if kind == "new":
            bsha = row.get("base_sha")
            if bsha:
                base_shas.add(bsha)
                if bsha not in sha_commit_seq:
                    sha_commit_seq[bsha] = -1
        elif kind == "note":
            if row.get("writer_model"):
                seen_writer_fams.add(fam_of(row["writer_model"]))
            if row.get("test_writer_model"):
                seen_tw_fams.add(fam_of(row["test_writer_model"]))
        elif kind == "spawn":
            if row.get("role") == "writer" and row.get("model"):
                seen_writer_fams.add(fam_of(row["model"]))
                if saw_merge:
                    post_merge_block_activity = True
            elif row.get("role") == "test-writer" and row.get("model"):
                seen_tw_fams.add(fam_of(row["model"]))
        elif kind == "commit":
            event_commits += 1
            if saw_merge:
                post_merge_block_activity = True
            if row.get("writer_mode") == "coordinator_direct" and row.get("coordinator_model"):
                seen_writer_fams.add(fam_of(row["coordinator_model"]))
            sha = row.get("sha")
            if sha:
                committed_shas.append(sha)
                committed_sha_set.add(sha)
                if sha not in sha_commit_seq or sha_commit_seq[sha] < 0:
                    sha_commit_seq[sha] = len(committed_shas) - 1
                if override_count > 0:
                    post_override_shas.add(sha)
            # Only a non-coordinator_direct commit can retire a single pending changed writer since the prior commit;
            # any surplus earlier attempts become permanent prior_uncommitted_writers and never grant future commit discounts.
            if row.get("writer_mode") != "coordinator_direct" and pending_ok_since_commit > 0:
                prior_uncommitted_writers += (pending_ok_since_commit - 1)
                if sha:
                    writer_closed_shas.add(sha)
            else:
                prior_uncommitted_writers += pending_ok_since_commit
            pending_ok_since_commit = 0
        elif kind == "round_cap_override":
            override_count += 1
        elif kind == "merge":
            saw_merge = True
            post_merge_block_activity = False
            integ_sha = row.get("integration")
            if integ_sha:
                merged_integration_shas.add(integ_sha)
        elif kind == "gate":
            sha = row.get("sha")
            gscope = str(row.get("gate_scope") or "").strip().lower()
            if gscope in ("integration", "baseline", "post_merge"):
                exclude_gate = True
            elif gscope == "block":
                exclude_gate = False
            else:
                is_post_merge_gate = bool(
                    sha and (
                        sha in merged_integration_shas
                        or (saw_merge and not post_merge_block_activity and sha not in committed_sha_set)
                    )
                )
                is_baseline_gate = bool(sha and sha in base_shas and sha not in committed_sha_set)
                exclude_gate = is_post_merge_gate or is_baseline_gate
            if sha and not exclude_gate:
                gated_or_reviewed_shas.add(sha)
            if row.get("verdict") == "pass":
                if not gate_arb_latched:
                    consec_gate_fails = 0
            else:
                consec_gate_fails += 1
                if consec_gate_fails >= consec_gate_fail_arb:
                    gate_arb_latched = True
        elif kind == "exit":
            role = row.get("role")
            final_ok = (row.get("final_status", "ok" if row.get("rc") == 0 else "error") == "ok")
            reason = row.get("reason")
            if role == "writer" and reason not in _TRANSIENT_NON_BILLABLE_REASONS:
                if final_ok and row.get("worktree_changed") is not False:
                    pending_ok_since_commit += 1
                else:
                    prior_uncommitted_writers += 1
            elif role in ("reviewer", "grok-reviewer"):
                sha = row.get("head_sha")
                if sha and final_ok and reason not in _TRANSIENT_NON_BILLABLE_REASONS:
                    gated_or_reviewed_shas.add(sha)
                verdict = row.get("review_verdict")
                if verdict == "FAIL" and sha and final_ok:
                    cum_review_fail_shas.add(sha)
                    raw_refs = row.get("review_file_line_refs")
                    _record_fail_refs_into(_ensure_epoch_sha(epoch_sha_order, epoch_sha_outcomes, sha), raw_refs)
                    _record_fail_refs_into(_ensure_epoch_sha(all_sha_order, all_sha_outcomes, sha), raw_refs)
                    if row.get("model"):
                        last_disputing_reviewer_models.append(row.get("model"))
                elif verdict == "PASS" and sha and final_ok:
                    _ensure_epoch_sha(epoch_sha_order, epoch_sha_outcomes, sha)["has_pass"] = True
                    _ensure_epoch_sha(all_sha_order, all_sha_outcomes, sha)["has_pass"] = True
            elif role == "arbitrator":
                arb_fam = fam_of(row.get("model"))
                disputing_fams = {fam_of(m) for m in last_disputing_reviewer_models}
                excluded_now = (seen_writer_fams | seen_tw_fams | disputing_fams) - {"unknown"}
                arb_ok = (row.get("arbitration_valid") is True)
                indep_ok = (
                    row.get("arbitrator_independent") is True
                    and arb_fam != "unknown"
                    and arb_fam not in excluded_now
                )
                iso_ok = (row.get("isolation_verified") is True)
                if final_ok and reason in (None, "normal") and arb_ok and indep_ok and iso_ok:
                    consec_gate_fails = 0
                    gate_arb_latched = False
                    epoch_sha_order = []
                    epoch_sha_outcomes = {}
        elif kind == "review_pass":
            sha = row.get("sha")
            if sha:
                gated_or_reviewed_shas.add(sha)
                _ensure_epoch_sha(epoch_sha_order, epoch_sha_outcomes, sha)["has_review_pass"] = True
                _ensure_epoch_sha(all_sha_order, all_sha_outcomes, sha)["has_review_pass"] = True

    effective_limit = base_eff_max + (override_bonus if override_count > 0 else 0)
    bare_limit = base_bare_max + (override_bonus if override_count > 0 else 0)
    non_converging_fail_limit = non_converging_fail_stop + (override_bonus if override_count > 0 else 0)

    stagnation_repeat_count, consec_review_fail_shas = _evaluate_stagnation_epoch(
        epoch_sha_order, epoch_sha_outcomes, sha_commit_seq, stagnation_repeat_arb
    )
    non_converging_streak = _evaluate_non_converging_history(
        all_sha_order, all_sha_outcomes, sha_commit_seq, non_converging_fail_limit
    )

    raw_commits = max(event_commits, int(git_commit_count or 0))
    accounted_shas = gated_or_reviewed_shas | post_override_shas | writer_closed_shas
    surplus_pending_ok = max(0, pending_ok_since_commit - 1)
    effective_rounds_for_commit = len(accounted_shas) + prior_uncommitted_writers + surplus_pending_ok
    effective_rounds = len(accounted_shas) + prior_uncommitted_writers + pending_ok_since_commit

    return {
        "raw_commits": raw_commits,
        "committed_shas": committed_shas,
        "effective_rounds": effective_rounds,
        "effective_rounds_for_commit": effective_rounds_for_commit,
        "soft_warn_rounds": soft_warn_rounds,
        "effective_limit": effective_limit,
        "bare_warn": bare_warn,
        "bare_limit": bare_limit,
        "override_count": override_count,
        "override_bonus": override_bonus,
        "consec_gate_fails": consec_gate_fails,
        "consec_gate_fail_arbitrate": consec_gate_fail_arb,
        "gate_arbitration_latched": gate_arb_latched,
        "stagnation_repeat_count": stagnation_repeat_count,
        "stagnation_repeat_arbitrate": stagnation_repeat_arb,
        "non_converging_streak": non_converging_streak,
        "non_converging_fail_limit": non_converging_fail_limit,
        "consec_review_fail_count": stagnation_repeat_count,
        "consec_review_fail_shas": list(consec_review_fail_shas),
        "consec_fail_arb": stagnation_repeat_arb,
        "cum_review_fail_count": len(cum_review_fail_shas),
        "cum_review_fail_limit": non_converging_fail_limit,
        "disputing_reviewers": sorted(set(last_disputing_reviewer_models)),
    }


def select_arbitrator(writers, test_writers, disputing_reviewers, family_fn, policy=None):
    """Select an eligible independent arbitrator excluding writer, test-writer, disputing reviewer, and unavailable families."""
    pol = policy or DEFAULT_POLICY
    unavail_raw = os.environ.get("MMM_UNAVAILABLE_FAMILIES", "")
    unavail = {x.strip().lower() for x in unavail_raw.split(",") if x.strip()}
    excluded = set(unavail)
    for m in list(writers or []) + list(test_writers or []) + list(disputing_reviewers or []):
        f = family_fn(m)
        if f and f != "unknown":
            excluded.add(f)
    candidates = ((pol.get("routing") or {}).get("arbitrator_priority")
                  or DEFAULT_POLICY["routing"]["arbitrator_priority"])
    for cand in candidates:
        cf = family_fn(cand)
        if cf != "unknown" and cf not in excluded:
            return cand, excluded
    return None, excluded
