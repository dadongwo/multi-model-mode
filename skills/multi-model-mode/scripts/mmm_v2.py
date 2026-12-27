# -*- coding: utf-8 -*-
"""multi-model-mode v2.8.0 core helpers (policy, stream parsing, guard, snapshot, progress-aware budget, circuit breaker)."""
import contextlib
import datetime
import hashlib
import io
import ipaddress
import json
import math
import ntpath
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
if os.name == "nt":
    import msvcrt
else:
    import fcntl
try:
    import tomllib as _tomllib
except ImportError:
    _tomllib = None

SCHEMA_VERSION = 3

DEFAULT_POLICY = {
    "schema_version": 2,
    "priority": ["gemini", "gpt", "grok", "claude"],
    "families": {
        "gemini": {
            "runner": "agy",
            "primary": "gemini-4-neon",
            "fast": "gemini-helium",
            "fallbacks": ["gemini-4-carbon", "gemini-helium", "gemini-4-hydrogen"],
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
            "circuit_breaker": {
                "failure_threshold": 2,
                "cooldown_seconds": 300,
                "fallback_model": "gpt-6.2-sol",
                "fallback_lens": "adversarial_security",
            },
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
        "swarm_monitor": ["gemini-helium", "gemini-4-hydrogen", "gemini-4-neon"],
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
    r"(?:\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|password|passwd)\s*[:=]\s*)\S+)",
    re.I,
)
_JWT_REDACT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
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
MIN_CODEX_VERSION_BY_MODEL = {
    "gpt-6.3-astra": (0, 177, 0),
}
CODEX_CLI_NATIVE_FLAGS_MIN = (0, 180, 0)
VALID_EFFORT_LEVELS = frozenset({"off", "none", "minimal", "low", "medium", "high", "xhigh", "max"})


def validate_effort_level(effort):
    """Validate and normalize reasoning/thinking effort against the strict allowlist."""
    if not isinstance(effort, str):
        raise ValueError("Invalid effort value: %r" % (effort,))
    norm = effort.strip().lower()
    if norm not in VALID_EFFORT_LEVELS:
        raise ValueError(
            "Unsupported effort level %r (allowed: %s)"
            % (effort, ", ".join(sorted(VALID_EFFORT_LEVELS)))
        )
    return norm
_RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_CODEX_VER_CACHE = {}
_CODEX_VER_CACHE_MU = threading.Lock()
_SEMVER_LINE_RE = re.compile(
    r"^\s*(?:[A-Za-z0-9._-]+\s+)?v?(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.+-]+)?(?:\+[0-9A-Za-z.-]+)?\s*$"
)
_CLI_EXIT_MAP = {
    None: None,
    "normal": None,
    "empty_output": 1,
    "provider_error": 1,
    "internal_error": 1,
    "config_error": 2,
    "quota": 4,
    "timeout": 5,
    "no_progress": 6,
    "thinking_runaway": 6,
    "auth": 7,
    "block_not_in_progress": 7,
    "network": 8,
    "boundary_violation": 9,
    "reviewer_write_violation": 9,
    "test_writer_violation": 9,
    "no_worktree_change": 10,
}


def classify_cli_exit(why, final_status):
    """Single shared CLI exit-code classifier for cmd_run and cmd_exec."""
    if why in (None, "normal"):
        return 0 if final_status == "ok" else 1
    mapped = _CLI_EXIT_MAP.get(why)
    if mapped is not None:
        return mapped
    return 0 if final_status == "ok" else 1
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
    r"REVERT(?:_[A-Z0-9]+)?|ROLLBACK(?:_[A-Z0-9]+)?|WAIVE(?:_[A-Z0-9]+)?|"
    r"HALT(?:_[A-Z0-9]+)?|ABORT(?:_[A-Z0-9]+)?|CANCEL(?:_[A-Z0-9]+)?|PASS|FAIL)\b|"
    r"(?:同意|建议|决定|裁决|结论[：:]?)?"
    r"(?:允许|批准|通过|继续|推进|驳回|拒绝|停止|暂停|中止|终止|取消|放弃|暂缓|升级|拆块|重写|回滚|保留|维持|修改|支持|推翻|解封|放行)|"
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
    """Strip Cockpit (agt_codex_*), OpenAI (sk-*), JWT, Bearer, and key=value secrets from text."""
    if text is None:
        return ""
    s = str(text)
    if not s:
        return ""
    s = SECRET_REDACT_RE.sub("[REDACTED]", s)
    return _JWT_REDACT_RE.sub("[REDACTED]", s)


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


def _parse_strict_ipv4_or_ipv6(host):
    """Parse an IP literal strictly, rejecting ambiguous octal/integer/hex forms, zone IDs, and IPv6-mapped IPv4."""
    if not host or "%" in host:
        raise ValueError("Invalid or zone-scoped host in Codex gateway URL: %r" % (host,))
    h = host.strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    # Reject bare integer or hex numeric IPv4 shorthands (e.g. 2130706433, 0x7f000001)
    if re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", h, re.I):
        raise ValueError("Ambiguous numeric host rejected in Codex gateway URL: %r" % (host,))
    # Reject octal or shorthand dotted-numeric forms (e.g. 0177.0.0.1, 127.1)
    if re.fullmatch(r"[0-9a-fx.]+", h, re.I) and "." in h and not any(c.isalpha() and c.lower() not in "abcdefx" for c in h):
        parts = h.split(".")
        if len(parts) != 4 or any((not p.isdigit() or (len(p) > 1 and p.startswith("0"))) for p in parts):
            raise ValueError("Ambiguous dotted numeric host rejected in Codex gateway URL: %r" % (host,))
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        raise ValueError("IPv6-mapped IPv4 host rejected in Codex gateway URL")
    if ip.is_unspecified or ip.is_link_local or ip.is_multicast:
        raise ValueError("Unsafe IP host rejected in Codex gateway URL")
    return ip


def is_fully_qualified_home_dir(path, platform_name=None):
    """Return True iff path is an unambiguous, fully qualified absolute home directory.

    On Windows (`nt`): rejects drive-relative paths like `\\Users\\Alice` or `C:Users\\Alice`;
    requires either a drive letter with root separator (`C:\\...` or `C:/...`) or a valid UNC share (`\\\\server\\share...`).
    On POSIX: requires leading `/`.
    """
    if not isinstance(path, str) or not path or path != path.strip():
        return False
    plat = os.name if platform_name is None else platform_name
    if plat == "nt":
        # Reject Windows Win32 device namespaces (\\?\, \\.\, //?/, //./) explicitly
        if path.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
            return False
        drive, rest = ntpath.splitdrive(path)
        if not drive or rest[:1] not in ("\\", "/"):
            return False
        if len(drive) == 2 and drive[0].isalpha() and drive[1] == ":":
            return True
        if drive.startswith(("\\\\", "//")):
            # UNC drive returned by ntpath.splitdrive is "\\server\share"
            unc_parts = [seg for seg in re.split(r"[\\/]+", drive) if seg]
            if len(unc_parts) != 2:
                return False
            return all(seg not in (".", "..", "?") and not any(ch in '<>:"|?*' for ch in seg) for seg in unc_parts)
        return False
    return path.startswith("/")


def resolve_user_home_dir(env=None):
    """Authoritative platform-consistent home directory resolution shared by Codex and Pi config readers.

    When `env` is explicitly passed (including hermetic empty dicts in tests), resolves strictly from `env`
    without leaking the ambient process home directory. Rejects missing or drive-relative/non-qualified paths.
    """
    if env is None:
        raw = os.path.expanduser("~")
    elif os.name == "nt":
        raw = str(env.get("USERPROFILE") or env.get("HOME") or "").strip()
    else:
        raw = str(env.get("HOME") or "").strip()
    if not is_fully_qualified_home_dir(raw):
        return ""
    return raw


def validate_codex_gateway_url(url, env=None):
    """Strictly validate raw Codex gateway URL hygiene (no lossy stripping) and classify host trust."""
    if not isinstance(url, str) or not url:
        raise ValueError("Codex gateway base_url must be a non-empty string")
    if any(c.isspace() or unicodedata.category(c) == "Cc" for c in url):
        raise ValueError("Whitespace or control characters rejected in Codex gateway URL")
    raw = url
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        raise ValueError("Malformed Codex gateway URL")
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Unsupported scheme in Codex gateway URL (must be http/https)")
    if not parsed.netloc:
        raise ValueError("Missing host in Codex gateway URL")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Embedded userinfo rejected in Codex gateway URL")
    if parsed.params or parsed.query or parsed.fragment:
        raise ValueError("Query/fragment/params rejected in Codex gateway URL")
    if "%" in parsed.netloc:
        raise ValueError("Percent-encoded characters/zone IDs rejected in Codex gateway host")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Malformed port in Codex gateway URL")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Invalid port in Codex gateway URL (must be 1..65535)")
    raw_host = parsed.hostname or ""
    if not raw_host or raw_host != raw_host.strip() or any(c.isspace() for c in raw_host):
        raise ValueError("Missing or malformed hostname in Codex gateway URL")
    host = raw_host.lower()
    ip = _parse_strict_ipv4_or_ipv6(host)
    env_src = os.environ if env is None else env
    allow_remote = str(env_src.get("MMM_ALLOW_REMOTE_CODEX_GATEWAY") or "").strip().lower() in ("1", "true", "yes")

    if host == "localhost" or (ip is not None and ip.is_loopback):
        host_trust = "loopback"
        is_local_or_lan = True
    elif isinstance(ip, ipaddress.IPv4Address) and any(ip in net for net in _RFC1918_NETS):
        host_trust = "rfc1918_lan"
        is_local_or_lan = True
    elif ip is not None and (ip.is_private or ip.is_reserved):
        raise ValueError("Unsupported private/reserved IP in Codex gateway URL")
    else:
        is_local_or_lan = False
        if scheme == "https" and allow_remote:
            host_trust = "remote_opt_in"
        else:
            host_trust = "untrusted"

    eff_port = port if port is not None else (443 if scheme == "https" else 80)
    norm_path = (parsed.path or "").rstrip("/")
    canon_dest = (scheme, host, eff_port, norm_path)
    return {
        "url": raw,
        "scheme": scheme,
        "host": host,
        "port": eff_port,
        "path": norm_path,
        "host_trust": host_trust,
        "is_local_or_lan": is_local_or_lan,
        "canonical_destination": canon_dest,
    }


def _strip_toml_comment_outside_quotes(raw_line):
    """Strip TOML `#` comment outside single-quoted and double-quoted strings."""
    in_dq = False
    in_sq = False
    esc = False
    out = []
    for ch in raw_line:
        if in_dq:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_dq = False
        elif in_sq:
            out.append(ch)
            if ch == "'":
                in_sq = False
        else:
            if ch == "#":
                break
            if ch == '"':
                in_dq = True
            elif ch == "'":
                in_sq = True
            out.append(ch)
    return "".join(out).strip()


def _is_valid_codex_bearer_token(val):
    if not isinstance(val, str):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
        return False
    if val != val.strip():
        return False
    if not val.startswith("agt_codex_"):
        return False
    suffix = val[len("agt_codex_"):]
    return bool(suffix) and not any(ch.isspace() for ch in suffix)


def _is_valid_codex_native_oauth_auth(data):
    """Return True iff ~/.codex/auth.json dict contains valid official Codex ChatGPT OAuth credentials."""
    if not isinstance(data, dict):
        return False
    if _is_valid_codex_bearer_token(data.get("OPENAI_API_KEY")):
        return False
    mode = str(data.get("auth_mode") or "").strip().lower()
    if mode != "chatgpt":
        return False
    toks = data.get("tokens")
    if not isinstance(toks, dict):
        return False
    for key in ("access_token", "refresh_token"):
        val = toks.get(key)
        if isinstance(val, str) and val.strip():
            return True
    return False


def has_codex_native_oauth_auth(env=None, auth_json_path=None):
    """Return (is_valid, auth_path_or_none) for official native Codex OAuth auth.json (rejects symlinks)."""
    cand = auth_json_path
    if cand is None:
        home_dir = resolve_user_home_dir(env=env)
        if not home_dir:
            return False, None
        cand = os.path.join(home_dir, ".codex", "auth.json")
    if not cand or not _is_regular_non_link_file(cand):
        return False, None
    try:
        with open(cand, encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
        if _is_valid_codex_native_oauth_auth(data):
            return True, cand
    except Exception:
        pass
    return False, None


def _is_regular_non_link_file(path):
    """Fail-closed regular file check rejecting symlinks, reparse points, and link ancestors."""
    if not isinstance(path, str) or not path or not os.path.isabs(path) or _has_ambiguous_dot_segments(path):
        return False
    if os.path.islink(path) or _path_or_ancestor_is_link_or_reparse(path):
        return False
    try:
        st_l = os.lstat(path)
        return stat.S_ISREG(st_l.st_mode)
    except OSError:
        return False


def _unescape_toml_basic_string(raw):
    """Strictly unescape TOML basic string; return None on unsupported escape syntax."""
    out = []
    i = 0
    n = len(raw)
    simple = {'b': '\b', 't': '\t', 'n': '\n', 'f': '\f', 'r': '\r', '"': '"', '\\': '\\'}
    while i < n:
        ch = raw[i]
        if ch == '\\':
            if i + 1 >= n:
                return None
            nxt = raw[i + 1]
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
            elif nxt == 'u' and i + 6 <= n:
                hx = raw[i + 2:i + 6]
                if not re.fullmatch(r"[0-9A-Fa-f]{4}", hx):
                    return None
                out.append(chr(int(hx, 16)))
                i += 6
            elif nxt == 'U' and i + 10 <= n:
                hx = raw[i + 2:i + 10]
                if not re.fullmatch(r"[0-9A-Fa-f]{8}", hx):
                    return None
                cp = int(hx, 16)
                if cp > 0x10FFFF:
                    return None
                out.append(chr(cp))
                i += 10
            else:
                return None
        else:
            if ord(ch) < 0x20 and ch != '\t':
                return None
            out.append(ch)
            i += 1
    return "".join(out)


_TOML_SNAP_UNSET = object()


def _parse_toml_section_header(sec_raw):
    """Parse and canonicalize a TOML [section.key] header into a tuple of string segments, or None if malformed."""
    if not isinstance(sec_raw, str):
        return None
    s = sec_raw.strip()
    if not s:
        return None
    segs = []
    i = 0
    n = len(s)
    bare_re = re.compile(r'^[A-Za-z0-9_-]+$')
    while i < n:
        while i < n and s[i] in (" ", "\t"):
            i += 1
        if i >= n:
            return None
        ch = s[i]
        if ch == '"':
            j = i + 1
            esc = False
            while j < n:
                cj = s[j]
                if esc:
                    esc = False
                elif cj == "\\":
                    esc = True
                elif cj == '"':
                    break
                j += 1
            if j >= n or s[j] != '"':
                return None
            seg = _unescape_toml_basic_string(s[i + 1:j])
            if seg is None or seg == "":
                return None
            segs.append(seg)
            i = j + 1
        elif ch == "'":
            j = s.find("'", i + 1)
            if j < 0:
                return None
            seg = s[i + 1:j]
            if not seg:
                return None
            segs.append(seg)
            i = j + 1
        else:
            j = i
            while j < n and s[j] not in (".", " ", "\t"):
                j += 1
            seg = s[i:j]
            if not seg or not bare_re.match(seg):
                return None
            segs.append(seg)
            i = j
        while i < n and s[i] in (" ", "\t"):
            i += 1
        if i < n:
            if s[i] != ".":
                return None
            i += 1
            if i >= n:
                return None
    return tuple(segs) if segs else None


def _parse_toml_minimal_codex_state(text):
    """Strict minimal TOML parser for Python 3.10 returning (state, provider_info_or_none).

    state is one of:
      - 'error': malformed/duplicate TOML or custom provider missing base_url
      - 'native_oauth': valid TOML with model_provider unset or 'openai' (no custom base_url override)
      - 'provider': valid TOML selecting a custom provider with base_url
    """
    if not isinstance(text, str):
        return "error", None
    selected = None
    seen_model_provider = False
    in_section_tuple = None
    seen_sections = set()
    providers = {}
    section_keys = {}
    kv_re = re.compile(r'^([A-Za-z0-9_.-]+)\s*=\s*(.+)$')
    for raw_line in text.splitlines():
        line = _strip_toml_comment_outside_quotes(raw_line)
        if not line:
            continue
        if line.startswith("["):
            if line.startswith("[[") or not line.endswith("]"):
                return "error", None
            sec_raw = line[1:-1].strip()
            if not sec_raw or "[" in sec_raw or "]" in sec_raw:
                return "error", None
            sec_tuple = _parse_toml_section_header(sec_raw)
            if sec_tuple is None:
                return "error", None
            if sec_tuple in seen_sections:
                return "error", None
            if sec_tuple[0] == "model_providers" and len(sec_tuple) != 2:
                return "error", None
            seen_sections.add(sec_tuple)
            in_section_tuple = sec_tuple
            section_keys[sec_tuple] = set()
            continue
        m = kv_re.match(line)
        if not m:
            if in_section_tuple is None or (in_section_tuple and in_section_tuple[0] == "model_providers"):
                return "error", None
            continue
        k = m.group(1)
        val_raw = m.group(2).strip()
        if val_raw.startswith('"""') or val_raw.startswith("'''"):
            return "error", None
        if in_section_tuple is None:
            if k == "model_provider":
                if seen_model_provider:
                    return "error", None
                seen_model_provider = True
                if len(val_raw) >= 2 and val_raw[0] == '"' and val_raw[-1] == '"':
                    v = _unescape_toml_basic_string(val_raw[1:-1])
                    if v is None:
                        return "error", None
                elif len(val_raw) >= 2 and val_raw[0] == "'" and val_raw[-1] == "'":
                    if "'" in val_raw[1:-1]:
                        return "error", None
                    v = val_raw[1:-1]
                else:
                    return "error", None
                selected = v.strip()
        elif len(in_section_tuple) == 2 and in_section_tuple[0] == "model_providers":
            if k in section_keys[in_section_tuple]:
                return "error", None
            section_keys[in_section_tuple].add(k)
            if k in ("base_url", "experimental_bearer_token"):
                if len(val_raw) >= 2 and val_raw[0] == '"' and val_raw[-1] == '"':
                    v = _unescape_toml_basic_string(val_raw[1:-1])
                    if v is None:
                        return "error", None
                elif len(val_raw) >= 2 and val_raw[0] == "'" and val_raw[-1] == "'":
                    if "'" in val_raw[1:-1]:
                        return "error", None
                    v = val_raw[1:-1]
                else:
                    return "error", None
                pid = in_section_tuple[1]
                if not pid or "." in pid:
                    return "error", None
                providers.setdefault(pid, {})[k] = v
    if not selected:
        return "native_oauth", None
    pobj = providers.get(selected)
    if isinstance(pobj, dict):
        base_url = pobj.get("base_url")
        if isinstance(base_url, str) and base_url:
            raw_tok = pobj.get("experimental_bearer_token")
            tok = raw_tok if _is_valid_codex_bearer_token(raw_tok) else None
            return "provider", {
                "provider": selected,
                "base_url": base_url,
                "experimental_bearer_token": tok,
            }
    if selected == "openai":
        return "native_oauth", None
    return "error", None


def _parse_toml_minimal_codex_provider_detail(text):
    """Strict minimal TOML parser for Python 3.10 extracting selected model_provider, base_url, and experimental_bearer_token."""
    st, info = _parse_toml_minimal_codex_state(text)
    return info if st == "provider" else None


def _parse_toml_minimal_codex_provider(text):
    """Minimal fallback parser for Python 3.10 extracting top-level model_provider and [model_providers.<id>].base_url."""
    info = _parse_toml_minimal_codex_provider_detail(text)
    if info and info.get("base_url") and info.get("provider"):
        return info["base_url"], info["provider"]
    return None, None


def _inspect_codex_config_toml_once(env=None, codex_config_path=None):
    """Read ~/.codex/config.toml AT MOST ONCE and return (provider_snap_or_none, native_oauth_eligible_bool).

    Fail-closed: corrupt/unreadable/symlinked config.toml or custom providers without base_url return (None, False).
    Missing config.toml or valid TOML with model_provider unset/'openai' (no custom base_url) return (None, True).
    """
    candidate = codex_config_path
    if candidate is None:
        home_dir = resolve_user_home_dir(env=env)
        if not home_dir:
            return None, False
        candidate = os.path.join(home_dir, ".codex", "config.toml")
    if not candidate or not os.path.isabs(candidate) or _has_ambiguous_dot_segments(candidate):
        return None, False
    if not os.path.lexists(candidate):
        return None, True
    if not _is_regular_non_link_file(candidate):
        return None, False
    try:
        with open(candidate, encoding="utf-8", errors="strict") as fh:
            raw = fh.read()
    except Exception:
        return None, False
    info = None
    if _tomllib is not None:
        try:
            data = _tomllib.loads(raw)
        except Exception:
            return None, False
        if not isinstance(data, dict):
            return None, False
        sel = data.get("model_provider")
        provs = data.get("model_providers")
        if sel is None or (isinstance(sel, str) and not sel.strip()):
            return None, True
        if not isinstance(sel, str):
            return None, False
        sel_id = sel.strip()
        pobj = provs.get(sel_id) if isinstance(provs, dict) else None
        if isinstance(pobj, dict):
            base_url = pobj.get("base_url")
            if isinstance(base_url, str) and base_url:
                raw_tok = pobj.get("experimental_bearer_token")
                tok = raw_tok if _is_valid_codex_bearer_token(raw_tok) else None
                info = {"provider": sel_id, "base_url": base_url, "experimental_bearer_token": tok}
        if info is None:
            return (None, True) if sel_id == "openai" else (None, False)
    else:
        st, info = _parse_toml_minimal_codex_state(raw)
        if st == "native_oauth":
            return None, True
        if st != "provider" or not info:
            return None, False
    env_src = os.environ if env is None else env
    try:
        url_info = validate_codex_gateway_url(info["base_url"], env=env_src)
        info["canonical_destination"] = url_info["canonical_destination"]
        info["host_trust"] = url_info["host_trust"]
    except ValueError:
        info["canonical_destination"] = None
        info["host_trust"] = "invalid"
    return info, False


def _read_codex_config_toml_provider_snapshot(env=None, codex_config_path=None):
    """Read a single immutable provider snapshot (provider, base_url, experimental_bearer_token, canonical_destination)
    from ~/.codex/config.toml (never combining across tables and never falling back after tomllib parse errors)."""
    snap, _oauth_ok = _inspect_codex_config_toml_once(env=env, codex_config_path=codex_config_path)
    return snap


def _read_codex_config_toml_base_url(env=None, codex_config_path=None):
    """Read ONLY the active model_provider's raw base_url from ~/.codex/config.toml using shared home resolution."""
    snap = _read_codex_config_toml_provider_snapshot(env=env, codex_config_path=codex_config_path)
    if snap and snap.get("base_url") and snap.get("provider"):
        return snap["base_url"], snap["provider"]
    return None, None


def resolve_codex_gateway_config(policy, env=None, codex_config_path=None, _toml_snapshot=_TOML_SNAP_UNSET):
    """Resolve and strictly validate Codex gateway config (never permitting danger-full-access)."""
    cfg = dict(CODEX_DEFAULT_GATEWAY)
    base_url_source = "default"
    fam_cfg = ((policy or DEFAULT_POLICY).get("families") or {}).get("gpt") or {}
    pol_gw = fam_cfg.get("codex_gateway")
    if isinstance(pol_gw, dict):
        for k in ("provider_id", "base_url", "env_key", "wire_api", "supports_websockets", "sandbox"):
            if k in pol_gw and pol_gw[k] is not None:
                cfg[k] = pol_gw[k]
                if k == "base_url":
                    base_url_source = "policy"
    env_src = os.environ if env is None else env
    raw_env_url = env_src.get("MMM_CODEX_BASE_URL")
    if raw_env_url is not None and raw_env_url != "":
        cfg["base_url"] = str(raw_env_url)
        base_url_source = "env:MMM_CODEX_BASE_URL"
    else:
        if _toml_snapshot is _TOML_SNAP_UNSET:
            snap = _read_codex_config_toml_provider_snapshot(env=env, codex_config_path=codex_config_path)
        else:
            snap = _toml_snapshot
        toml_url = snap.get("base_url") if isinstance(snap, dict) else None
        if toml_url:
            cfg["base_url"] = toml_url
            base_url_source = "codex_config_toml"
    if env_src.get("MMM_CODEX_SANDBOX") is not None and str(env_src.get("MMM_CODEX_SANDBOX")).strip() != "":
        cfg["sandbox"] = str(env_src["MMM_CODEX_SANDBOX"]).strip()
    sbx = str(cfg.get("sandbox") or "").strip()
    if sbx not in CODEX_ALLOWED_SANDBOXES:
        raise ValueError("Refused unsafe or invalid Codex sandbox mode: %r (allowed: workspace-write, read-only)" % (sbx,))
    cfg["sandbox"] = sbx
    cfg["supports_websockets"] = bool(cfg.get("supports_websockets", False))
    cfg["provider_id"] = str(cfg.get("provider_id") or "cockpit").strip() or "cockpit"
    raw_base_val = cfg.get("base_url")
    cfg["base_url"] = CODEX_DEFAULT_GATEWAY["base_url"] if (raw_base_val is None or raw_base_val == "") else str(raw_base_val)
    cfg["env_key"] = str(cfg.get("env_key") or "MMM_CODEX_API_KEY").strip() or "MMM_CODEX_API_KEY"
    cfg["wire_api"] = str(cfg.get("wire_api") or "responses").strip() or "responses"

    url_info = validate_codex_gateway_url(cfg["base_url"], env=env_src)
    cfg["base_url_source"] = base_url_source
    cfg["host_trust"] = url_info["host_trust"]
    cfg["is_local_or_lan"] = url_info["is_local_or_lan"]
    cfg["canonical_destination"] = url_info["canonical_destination"]
    return cfg


def check_codex_gateway_credential_binding(gateway_cfg, key_source, env=None, codex_config_path=None, _toml_snapshot=_TOML_SNAP_UNSET):
    """Bind Codex credentials strictly to trusted canonical destinations before runner spawn."""
    if not isinstance(gateway_cfg, dict) or not gateway_cfg.get("base_url"):
        return False, "Missing Codex gateway configuration"
    env_src = os.environ if env is None else env
    try:
        info = validate_codex_gateway_url(gateway_cfg["base_url"], env=env_src)
    except ValueError as exc:
        return False, str(exc)
    trust = info["host_trust"]
    if trust == "untrusted":
        return False, (
            "Refused untrusted Codex gateway destination %s (only loopback, RFC1918 LAN, or HTTPS with "
            "MMM_ALLOW_REMOTE_CODEX_GATEWAY=1 permitted)" % info["host"]
        )
    # WS2 P0: experimental_bearer_token from ~/.codex/config.toml MUST match its originating provider's
    # exact canonical destination (scheme, normalized_host, effective_port, normalized_base_path) BEFORE
    # the loopback shortcut (so localhost:57921 != localhost:60031 and localhost != 127.0.0.1!).
    if key_source == "codex_config_toml":
        if _toml_snapshot is _TOML_SNAP_UNSET:
            snap = _read_codex_config_toml_provider_snapshot(env=env, codex_config_path=codex_config_path)
        else:
            snap = _toml_snapshot
        if not isinstance(snap, dict) or not snap.get("base_url") or not snap.get("canonical_destination"):
            return False, "Configured ~/.codex/config.toml provider destination is missing or invalid"
        if snap["canonical_destination"] != info["canonical_destination"]:
            return False, (
                "Refused codex_config_toml experimental_bearer_token for destination %s:%s not matching "
                "selected ~/.codex/config.toml provider canonical destination" % (info["host"], info["port"])
            )
        return True, None
    if trust == "loopback":
        return True, None
    # For RFC1918 LAN or opted-in remote HTTPS:
    # Explicit MMM_CODEX_API_KEY authorizes the permitted destination.
    if key_source == "env:MMM_CODEX_API_KEY":
        return True, None
    # Implicit credentials (auth_json, inherited OPENAI_API_KEY, etc.) MUST match the canonical
    # destination configured in ~/.codex/config.toml (scheme, host, effective port, base path).
    if _toml_snapshot is _TOML_SNAP_UNSET:
        snap = _read_codex_config_toml_provider_snapshot(env=env, codex_config_path=codex_config_path)
    else:
        snap = _toml_snapshot
    toml_url = snap.get("base_url") if isinstance(snap, dict) else None
    if not toml_url:
        return False, (
            "Refused implicit Codex credential (%s) for non-loopback destination %s without matching "
            "~/.codex/config.toml provider (set explicit MMM_CODEX_API_KEY instead)" % (key_source or "unknown", info["host"])
        )
    if not snap.get("canonical_destination"):
        return False, "Configured ~/.codex/config.toml gateway URL is invalid"
    if snap["canonical_destination"] != info["canonical_destination"]:
        return False, (
            "Refused implicit Codex credential (%s) for destination %s not matching ~/.codex/config.toml "
            "canonical destination" % (key_source or "unknown", info["host"])
        )
    return True, None


def parse_semver_tuple(text):
    """Parse strict anchored stable semver (major, minor, patch) from CLI version output; returns None for prereleases/malformed."""
    if not isinstance(text, str) or not text.strip():
        return None
    first_line = ""
    for ln in text.splitlines():
        if ln.strip():
            first_line = ln.strip()
            break
    if not first_line:
        return None
    m = _SEMVER_LINE_RE.match(first_line)
    if not m:
        return None
    if m.group(4):
        return None
    try:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def min_codex_version_for_model(policy, model, wire_model=None):
    """Return required minimum stable (major, minor, patch) tuple for a Codex model or wire alias, or None."""
    fam_cfg = ((policy or DEFAULT_POLICY).get("families") or {}).get("gpt") or {}
    pol_mins = fam_cfg.get("min_codex_version_by_model") or {}
    best = None
    for cand in (model, wire_model):
        if not cand:
            continue
        key = str(cand).strip().lower()
        if "/" in key:
            key = key.split("/", 1)[1]
        if ":" in key:
            key = key.split(":", 1)[0]
        raw_v = pol_mins.get(key, MIN_CODEX_VERSION_BY_MODEL.get(key))
        tup = None
        if isinstance(raw_v, (tuple, list)) and len(raw_v) == 3:
            tup = tuple(int(x) for x in raw_v)
        elif isinstance(raw_v, str):
            tup = parse_semver_tuple(raw_v)
        if tup is not None and (best is None or tup > best):
            best = tup
    return best


_CODEX_SCRIPT_EXTS = frozenset({
    ".ps1", ".bat", ".vbs", ".js", ".mjs", ".cjs", ".py", ".sh",
    ".bash", ".zsh", ".ksh", ".csh", ".fish", ".pl", ".rb", ".php",
})
_POSIX_NATIVE_MAGICS = (
    b"\x7fELF",            # Linux / BSD ELF
    b"\xfe\xed\xfa\xce",   # Mach-O 32-bit BE
    b"\xce\xfa\xed\xfe",   # Mach-O 32-bit LE
    b"\xfe\xed\xfa\xcf",   # Mach-O 64-bit BE
    b"\xcf\xfa\xed\xfe",   # Mach-O 64-bit LE
    b"\xca\xfe\xba\xbe",   # Mach-O Universal BE
    b"\xbe\xba\xfe\xca",   # Mach-O Universal LE
    b"\xca\xfe\xba\xbf",   # Mach-O Universal 64 BE
    b"\xbf\xba\xfe\xca",   # Mach-O Universal 64 LE
)


def _split_native_path_segments(raw_path):
    """Split raw path strictly using platform-native directory separators (POSIX: '/' only; Windows: '/' or '\\')."""
    if os.name == "nt":
        return re.split(r"[\\/]+", raw_path)
    return raw_path.split("/")


def _has_ambiguous_dot_segments(raw_path):
    """Reject raw relative traversal components ('.' / '..') BEFORE lexical normalization can collapse them past symlinks."""
    if not isinstance(raw_path, str) or not raw_path:
        return True
    parts = _split_native_path_segments(raw_path)
    return any(seg in (".", "..") for seg in parts)


def _path_or_ancestor_is_link_or_reparse(path):
    """Return True if raw path contains traversal segments or if path / ANY ancestor is a symlink/reparse point (fail closed)."""
    if not isinstance(path, str) or not path or not os.path.isabs(path) or _has_ambiguous_dot_segments(path):
        return True
    if os.name == "nt":
        drive, tail = os.path.splitdrive(path)
        raw_parts = [seg for seg in re.split(r"[\\/]+", tail) if seg]
        cur = (drive + os.sep) if drive else os.sep
    else:
        raw_parts = [seg for seg in path.split("/") if seg]
        cur = "/"
    prefixes = [cur]
    for seg in raw_parts:
        cur = os.path.join(cur, seg)
        prefixes.append(cur)
    for pref in prefixes:
        try:
            st_l = os.lstat(pref)
            if stat.S_ISLNK(st_l.st_mode):
                return True
            if os.name == "nt":
                if getattr(st_l, "st_reparse_tag", 0) or (getattr(st_l, "st_file_attributes", 0) & 0x0400):
                    return True
        except OSError:
            return True
    return False


def _has_posix_native_magic(path):
    """Return True iff file starts with a native ELF or Mach-O binary magic header (never `#!` script/text)."""
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(4)
        return len(hdr) == 4 and hdr in _POSIX_NATIVE_MAGICS
    except OSError:
        return False


def is_safe_codex_binary_path(codex_bin, env=None):
    """Validate Codex binary path strictly as an absolute regular non-symlink native executable.

    - Rejects leading/trailing whitespace, raw '.'/'..' traversal segments, and symlinks/reparse points on file + every ancestor.
    - On Windows: only `.exe` is permitted in production; `.cmd` test shims are allowed strictly
      when raw `MMM_TEST_MODE == "1"` (no whitespace stripping).
    - On POSIX: requires `os.X_OK` AND native ELF/Mach-O magic header (non-shebang), except
      non-script-extension executable test shims strictly when raw `MMM_TEST_MODE == "1"`.
    """
    if not isinstance(codex_bin, str) or not codex_bin or codex_bin != codex_bin.strip():
        return False
    cand = codex_bin
    if not os.path.isabs(cand) or _has_ambiguous_dot_segments(cand):
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch in '&|<>^%!;"\'' for ch in cand):
        return False
    if _path_or_ancestor_is_link_or_reparse(cand) or not os.path.isfile(cand):
        return False
    ext = os.path.splitext(cand)[1].lower()
    if ext in _CODEX_SCRIPT_EXTS:
        return False
    env_src = os.environ if env is None else env
    exact_test_mode = (env_src.get("MMM_TEST_MODE") == "1")
    if os.name == "nt":
        if ext == ".exe":
            return True
        if ext == ".cmd" and exact_test_mode:
            return True
        return False
    if ext == ".cmd":
        return False
    if not os.access(cand, os.X_OK):
        return False
    if _has_posix_native_magic(cand):
        return True
    return exact_test_mode


def probe_codex_cli_version(codex_bin, timeout=5.0, env=None):
    """Probe a validated Codex binary with `--version` using a sanitized minimal env and short timeout."""
    if not is_safe_codex_binary_path(codex_bin, env=env):
        return None, None
    try:
        real_p = os.path.realpath(codex_bin)
        st = os.stat(real_p)
        cache_key = (os.path.normcase(real_p), st.st_mtime_ns, st.st_size)
    except OSError:
        real_p = codex_bin
        cache_key = None
    if cache_key is not None:
        with _CODEX_VER_CACHE_MU:
            if cache_key in _CODEX_VER_CACHE:
                return _CODEX_VER_CACHE[cache_key]
    env_src = os.environ if env is None else env
    keep = (
        "PATH", "PATHEXT", "SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME", "LANG", "LC_ALL",
        "MMM_V27_FAKE_CODEX_VER",
    )
    child_env = {k: env_src[k] for k in keep if k in env_src}
    try:
        r = subprocess.run(
            [codex_bin, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
            timeout=max(1.0, float(timeout)),
        )
        out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()[:512]
        first = out.splitlines()[0].strip() if out else None
        ver = parse_semver_tuple(out) if r.returncode == 0 else None
        res = (first, ver)
    except Exception:
        res = (None, None)
    if cache_key is not None:
        with _CODEX_VER_CACHE_MU:
            _CODEX_VER_CACHE[cache_key] = res
    return res


def build_codex_exec_cmd(
    codex_bin,
    work_root,
    last_msg_path,
    wire_model,
    sandbox,
    effort,
    is_native_oauth=False,
    read_only=False,
    codex_version=None,
):
    """Build `codex exec` argv (without seatbelt prefix), applying Codex >=0.180.0
    native flags (`--effort`, and for read-only roles `--web-search disabled`,
    `--no-read-memories`, `--no-subagents`) when verified on >=0.180.0 while falling
    back to `-c model_reasoning_effort=...` on older Codex CLIs.
    Never emits `--trust`, `--approve-for-me`, or `danger-full-access`.
    """
    sbx_val = "read-only" if read_only else str(sandbox or "workspace-write")
    if sbx_val not in CODEX_ALLOWED_SANDBOXES:
        raise ValueError("Unsupported Codex sandbox: %r" % (sbx_val,))
    eff_str = validate_effort_level(effort if effort is not None else "high")
    use_v0180 = (
        isinstance(codex_version, tuple)
        and len(codex_version) == 3
        and all(type(x) is int and x >= 0 for x in codex_version)
        and codex_version >= CODEX_CLI_NATIVE_FLAGS_MIN
    )
    cmd = [
        codex_bin, "exec",
        "--ephemeral", "--skip-git-repo-check", "--ignore-rules",
        "--sandbox", sbx_val,
        "--json",
        "-C", work_root,
        "-o", last_msg_path,
        "-m", wire_model,
    ]
    if is_native_oauth:
        cmd.extend(['-c', 'approval_policy="never"', '-c', 'windows.sandbox="unelevated"'])
    if use_v0180:
        cmd.extend(["--effort", eff_str])
        if read_only:
            cmd.extend(["--web-search", "disabled", "--no-read-memories", "--no-subagents"])
    else:
        cmd.extend(["-c", "model_reasoning_effort=%s" % json.dumps(eff_str)])
    cmd.append("-")
    return cmd


def _toml_str(val):
    return json.dumps(str(val), ensure_ascii=False)


def write_isolated_codex_home(codex_home_dir, gateway_cfg):
    """Write minimal isolated CODEX_HOME/config.toml (either gateway env_key indirection or native official OAuth)."""
    os.makedirs(codex_home_dir, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(codex_home_dir, 0o700)
        except OSError:
            pass
    if isinstance(gateway_cfg, dict) and gateway_cfg.get("auth_mode") == "native_oauth":
        oauth_src = gateway_cfg.get("oauth_auth_path")
        if not oauth_src or not _is_regular_non_link_file(oauth_src):
            raise ValueError("Refused missing or unsafe native Codex OAuth auth.json path")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        src_fd = os.open(oauth_src, flags)
        try:
            st_fd = os.fstat(src_fd)
            if not stat.S_ISREG(st_fd.st_mode):
                raise ValueError("Native Codex OAuth auth.json is not a regular file")
            with os.fdopen(src_fd, "rb") as sfh:
                src_fd = -1
                auth_raw = sfh.read()
        finally:
            if src_fd >= 0:
                try:
                    os.close(src_fd)
                except OSError:
                    pass
        lines = [
            'model_provider = "openai"',
            'approval_policy = "never"',
            "",
            "[windows]",
            'sandbox = "unelevated"',
            "",
        ]
        cfg_path = os.path.join(codex_home_dir, "config.toml")
        with open(cfg_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines))
        dst_auth = os.path.join(codex_home_dir, "auth.json")
        wflags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        dst_fd = os.open(dst_auth, wflags, 0o600)
        try:
            with os.fdopen(dst_fd, "wb") as dfh:
                dst_fd = -1
                dfh.write(auth_raw)
        finally:
            if dst_fd >= 0:
                try:
                    os.close(dst_fd)
                except OSError:
                    pass
        if os.name != "nt":
            try:
                os.chmod(dst_auth, 0o600)
            except OSError:
                pass
        return cfg_path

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


def resolve_codex_api_key(env=None, auth_json_path=None, codex_config_path=None, _out_toml_snapshot=None):
    """Resolve Cockpit Tools Codex API key from env, auth.json, or selected config.toml experimental_bearer_token."""
    env_src = os.environ if env is None else env
    primary = str(env_src.get("MMM_CODEX_API_KEY") or "").strip()
    if primary:
        return primary, "env:MMM_CODEX_API_KEY"
    openai_val = str(env_src.get("OPENAI_API_KEY") or "").strip()
    if _is_valid_codex_bearer_token(openai_val):
        return openai_val, "env:OPENAI_API_KEY"
    candidate_auth = auth_json_path
    if candidate_auth is None:
        home_dir = resolve_user_home_dir(env=env)
        if home_dir:
            candidate_auth = os.path.join(home_dir, ".codex", "auth.json")
    if candidate_auth and _is_regular_non_link_file(candidate_auth):
        try:
            with open(candidate_auth, encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                ak = data.get("OPENAI_API_KEY")
                if _is_valid_codex_bearer_token(ak):
                    return ak, "auth_json"
        except Exception:
            pass
    snap = _read_codex_config_toml_provider_snapshot(env=env, codex_config_path=codex_config_path)
    if isinstance(_out_toml_snapshot, dict) and isinstance(snap, dict):
        _out_toml_snapshot.clear()
        _out_toml_snapshot.update(snap)
    if isinstance(snap, dict) and _is_valid_codex_bearer_token(snap.get("experimental_bearer_token")):
        return snap["experimental_bearer_token"], "codex_config_toml"
    return None, None


def resolve_codex_dispatch_credentials(policy, env=None, auth_json_path=None, codex_config_path=None, override_base_url=None):
    """Single-snapshot TOCTOU-safe gateway + credential resolution and binding check per dispatch attempt.

    Reads ~/.codex/config.toml AT MOST ONCE and returns (ok, key, key_source, gateway_cfg, error_msg).
    Supports both Cockpit/gateway API keys and official native Codex OAuth (when no gateway override is active).
    Never places raw tokens inside gateway_cfg or error_msg.
    """
    env_src = os.environ if env is None else env
    toml_snap, native_oauth_eligible = _inspect_codex_config_toml_once(env=env, codex_config_path=codex_config_path)
    if override_base_url is not None:
        try:
            url_info = validate_codex_gateway_url(override_base_url, env=env_src)
        except ValueError as exc:
            return False, None, None, None, str(exc)
        gw_cfg = {
            "base_url": override_base_url,
            "host_trust": url_info["host_trust"],
            "is_local_or_lan": url_info["is_local_or_lan"],
            "canonical_destination": url_info["canonical_destination"],
        }
    else:
        try:
            gw_cfg = resolve_codex_gateway_config(
                policy, env=env_src, codex_config_path=codex_config_path, _toml_snapshot=toml_snap
            )
        except ValueError as exc:
            return False, None, None, None, str(exc)

    # Resolve key (and check native OAuth auth.json in the same single pass) using ALREADY-CAPTURED toml_snap!
    key = None
    key_src = None
    native_oauth_auth_path = None
    primary = str(env_src.get("MMM_CODEX_API_KEY") or "").strip()
    if primary:
        key, key_src = primary, "env:MMM_CODEX_API_KEY"
    else:
        openai_val = str(env_src.get("OPENAI_API_KEY") or "").strip()
        if _is_valid_codex_bearer_token(openai_val):
            key, key_src = openai_val, "env:OPENAI_API_KEY"
        else:
            cand_auth = auth_json_path
            if cand_auth is None:
                home_dir = resolve_user_home_dir(env=env)
                if home_dir:
                    cand_auth = os.path.join(home_dir, ".codex", "auth.json")
            if cand_auth and _is_regular_non_link_file(cand_auth):
                try:
                    with open(cand_auth, encoding="utf-8", errors="replace") as fh:
                        data = json.load(fh)
                    if isinstance(data, dict):
                        if _is_valid_codex_bearer_token(data.get("OPENAI_API_KEY")):
                            key, key_src = data["OPENAI_API_KEY"], "auth_json"
                        elif _is_valid_codex_native_oauth_auth(data):
                            native_oauth_auth_path = cand_auth
                except Exception:
                    pass
            if key is None and isinstance(toml_snap, dict) and _is_valid_codex_bearer_token(toml_snap.get("experimental_bearer_token")):
                key, key_src = toml_snap["experimental_bearer_token"], "codex_config_toml"

    if key is None:
        if gw_cfg.get("host_trust") == "untrusted":
            return False, None, None, gw_cfg, (
                "Refused untrusted Codex gateway destination %s (only loopback, RFC1918 LAN, or HTTPS with "
                "MMM_ALLOW_REMOTE_CODEX_GATEWAY=1 permitted)" % gw_cfg["canonical_destination"][1]
            )
        has_explicit_url = bool(str(env_src.get("MMM_CODEX_BASE_URL") or "").strip())
        if (
            override_base_url is None
            and not has_explicit_url
            and native_oauth_eligible
            and native_oauth_auth_path
            and gw_cfg.get("base_url_source") in ("default", "policy")
            and gw_cfg.get("host_trust") == "loopback"
        ):
            oauth_gw = dict(gw_cfg)
            oauth_gw["auth_mode"] = "native_oauth"
            oauth_gw["provider_id"] = "openai"
            oauth_gw["oauth_auth_path"] = native_oauth_auth_path
            return True, None, "codex_native_oauth", oauth_gw, None
        return True, None, None, gw_cfg, None

    bind_ok, bind_err = check_codex_gateway_credential_binding(
        gw_cfg, key_src, env=env_src, codex_config_path=codex_config_path, _toml_snapshot=toml_snap
    )
    if not bind_ok:
        return False, None, key_src, gw_cfg, bind_err
    return True, key, key_src, gw_cfg, None


CODEX_RO_ACL_ERR_RE = re.compile(
    r"(?i)(?:windows\s+sandbox|unelevated|sandbox[\s\S]{0,60}read[- ]?only)[\s\S]{0,200}"
    r"(?:access\s+is\s+denied|os\s+error\s+5\b|\[winerror\s+5\]|permission\s+denied|\bacl\b)"
    r"|(?:access\s+is\s+denied|os\s+error\s+5\b|\[winerror\s+5\])[\s\S]{0,200}"
    r"(?:windows\s+sandbox|unelevated|snapshot)"
)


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
    if CODEX_RO_ACL_ERR_RE.search(text):
        return "config_error", "codex_ro_acl_denied", 2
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


_ARB_OVERTURN_RE = re.compile(
    r"^(?:(?:OVERTURN|DISMISS)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?(?:推翻|解封|放行))",
    re.I,
)
_ARB_APPROVE_RE = re.compile(
    r"^(?:(?:APPROVE_DIRECTION|APPROVE|CONTINUE|PROCEED|ALLOW|UNLOCK|ACCEPT|ADOPT|PASS)(?![_A-Za-z0-9])|"
    r"(?:同意|建议|决定|裁决|结论[：:]?)?(?:允许|批准|通过|继续|推进)|"
    r"按(?:原|此|该|本|上述|以下|修改后|调整后)?(?:要求|方案|计划|建议|步骤|意见|修复计划|修复方案)(?:继续执行|继续推进|继续|推进|执行))",
    re.I,
)
_ARB_UPHOLD_RE = re.compile(
    r"^(?:(?:UPHOLD|SUSTAIN|KEEP)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?(?:维持|支持|保留))",
    re.I,
)
_ARB_REWORK_RE = re.compile(
    r"^(?:(?:REWORK|SPLIT)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?(?:修改|重写|拆块)|"
    r"按(?:原|此|该|本|上述|以下|修改后|调整后)?(?:要求|方案|计划|建议|步骤|意见)(?:进行|开展|实施|完成|继续)?修复)",
    re.I,
)
_ARB_REJECT_RE = re.compile(
    r"^(?:(?:REJECT|DENY|FAIL|REVERT|ROLLBACK)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?(?:驳回|拒绝|回滚))",
    re.I,
)
_ARB_STOP_RE = re.compile(
    r"^(?:(?:STOP|HALT|ABORT|CANCEL)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?(?:停止|暂停|中止|终止|取消|放弃|暂缓))",
    re.I,
)
_ARB_BLOCK_RE = re.compile(r"^BLOCK(?![_A-Za-z0-9])", re.I)
_ARB_ESCALATE_RE = re.compile(
    r"^(?:(?:ESCALATE_USER|ESCALATE)(?![_A-Za-z0-9])|(?:同意|建议|决定|裁决|结论[：:]?)?升级)",
    re.I,
)
_ARB_REPAIR_DECISIONS = frozenset({"OVERTURN", "APPROVE", "UPHOLD", "REWORK"})
_ARB_HARD_STOP_DECISIONS = frozenset({"REJECT", "STOP", "BLOCK", "ESCALATE"})
_ARB_EXAMPLE_HEADING_RE = re.compile(
    r"(?:\b(?:example|examples|sample|samples|template|templates|format|syntax|usage|illustration)\b|示例|样例|范例|模板|格式说明|举例)",
    re.I,
)
_ARB_EXAMPLE_PROSE_RE = re.compile(
    r"(?:\b(?:for\s+example|as\s+an\s+example|e\.g\.|i\.e\.|illustrative|hypothetical|such\s+as|sample\s+ruling|template\s+ruling|would\s+be)\b|"
    r"例如|比如|举例|仅作示例|作为示例|示例[：:]|模板[：:])",
    re.I,
)
_ARB_NEGATED_RE = re.compile(
    r"^(?:do\s+not|don't|cannot|can't|not|never|refuse\s+to|decline\s+to|no|cancel|revoke|retract|withdraw|rescind)\s+"
    r"(?:overturn|dismiss|approve|continue|proceed|allow|unlock|accept|adopt|pass|uphold|rework|reject|stop|block|escalate|ruling|decision|verdict)\b|"
    r"^(?:不|不要|不应|不得|不可|不予|暂不|禁止|切勿|切忌|严禁|勿|别|拒绝|不能|无法|取消|撤回|撤销)(?:推翻|解封|放行|同意|批准|通过|继续|推进|维持|驳回|修复|执行|裁决|决定|结论)",
    re.I,
)
_ARB_POST_NEGATION_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])(?:not|no|never|neither|nor|don't|doesn't|didn't|won't|wouldn't|cannot|can't|couldn't|"
    r"shouldn't|mustn't|isn't|aren't|wasn't|weren't|false|invalid|wrong|incorrect|mistaken|non-|"
    r"instead|contrary|withhold|withheld|withdraw|withdrawn|withdrawing|retract|retracted|retracting|"
    r"revoke|revoked|revoking|rescind|rescinded|superseded|void|voided|nullified|cancelled|canceled|"
    r"actual\s+(?:decision|ruling|verdict)|real\s+(?:decision|ruling|verdict))(?![A-Za-z0-9])|"
    r"(?:不是|并非|不可|不得|不应|不要|不能|无法|不予|暂不|不再|不必|不用|无须|无需|禁止|切勿|切忌|严禁|勿|别|"
    r"中止|暂缓|放弃|搁置|打回|免于|免除|推迟|延后|"
    r"未通过|未批准|未推翻|相反|实为|改为|否定|保留意见|假定|假设|撤回|撤销|作废|收回|取消|"
    r"(?:不|未|非|无|没|勿|别|否|禁|暂不)[^，。；！？!?,\.;\r\n]{0,12}(?:修复|执行|继续|推进|修改|重写|重做|拆块|"
    r"通过|放行|解锁|解封|推翻|批准|同意|采纳|接受|允许|合并|提交)))",
    re.I,
)
_ARB_CONJOINED_SEP_RE = re.compile(
    r"^\s*(?:/|\||&|;|,|、|\bor\b|\bvs\.?\b|\bversus\b|\band\b|或|或者|还是|与)\s*",
    re.I,
)
_ARB_ALL_RULES = (
    ("OVERTURN", _ARB_OVERTURN_RE),
    ("UPHOLD", _ARB_UPHOLD_RE),
    ("REWORK", _ARB_REWORK_RE),
    ("APPROVE", _ARB_APPROVE_RE),
    ("REJECT", _ARB_REJECT_RE),
    ("STOP", _ARB_STOP_RE),
    ("BLOCK", _ARB_BLOCK_RE),
    ("ESCALATE", _ARB_ESCALATE_RE),
)
# Authoritative single-source English decision vocabulary matching _ARB_*_RE above (plus STOP synonyms).
_ARB_AUTHORITATIVE_EN_VOCAB = {
    "OVERTURN": "OVERTURN",
    "DISMISS": "OVERTURN",
    "APPROVE_DIRECTION": "APPROVE",
    "APPROVE": "APPROVE",
    "CONTINUE": "APPROVE",
    "PROCEED": "APPROVE",
    "ALLOW": "APPROVE",
    "UNLOCK": "APPROVE",
    "ACCEPT": "APPROVE",
    "ADOPT": "APPROVE",
    "PASS": "APPROVE",
    "UPHOLD": "UPHOLD",
    "SUSTAIN": "UPHOLD",
    "KEEP": "UPHOLD",
    "REWORK": "REWORK",
    "SPLIT": "REWORK",
    "REJECT": "REJECT",
    "DENY": "REJECT",
    "FAIL": "REJECT",
    "REVERT": "REJECT",
    "ROLLBACK": "REJECT",
    "STOP": "STOP",
    "HALT": "STOP",
    "ABORT": "STOP",
    "CANCEL": "STOP",
    "BLOCK": "BLOCK",
    "ESCALATE_USER": "ESCALATE",
    "ESCALATE": "ESCALATE",
}
_ARB_UPPER_TOKEN_MAP = dict(_ARB_AUTHORITATIVE_EN_VOCAB)
_ARB_UPPER_KEYS_SORTED = sorted(_ARB_UPPER_TOKEN_MAP.keys(), key=len, reverse=True)
_ARB_UPPER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(_ARB_UPPER_KEYS_SORTED) + r")(?![A-Za-z0-9])")
_ARB_CI_CONFLICT_MAP = {k.lower(): v for k, v in _ARB_AUTHORITATIVE_EN_VOCAB.items()}
_ARB_CI_KEYS_SORTED = sorted(_ARB_CI_CONFLICT_MAP.keys(), key=len, reverse=True)
_ARB_CI_CONFLICT_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(_ARB_CI_KEYS_SORTED) + r")(?![A-Za-z0-9])", re.I)
_ARB_BLOCK_NOUN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:next|this|the|current|per|same|parent|child|new|old|prior|existing|a|another)\s+$",
    re.I,
)
_ARB_KEEP_DECISION_CUE_RE = re.compile(r"(?:[:;/|&]|(?<![A-Za-z0-9])(?:or|vs\.?|versus|decision|verdict|ruling)(?![A-Za-z0-9]))\s*$", re.I)
_ARB_ZH_POS_CONFLICT_RE = re.compile(r"(?:推翻|解封|放行|允许|批准|通过)")
_ARB_ZH_HARD_STOP_CONFLICT_RE = re.compile(r"(?:驳回|拒绝|回滚|停止|暂停|中止|终止|暂缓|放弃|搁置|取消|打回|免于|免除|推迟|延后|切忌|阻断|阻塞|升级|失败)")
_ARB_ZH_UPHOLD_CONFLICT_RE = re.compile(r"(?:维持)")


def _classify_arb_tail(tail):
    if _ARB_EXAMPLE_PROSE_RE.search(tail):
        return None, None
    if _ARB_NEGATED_RE.match(tail):
        return "CONFLICT", None
    matched_dec = None
    matched_tok = None
    rest = ""
    for name, rx in _ARB_ALL_RULES:
        m = rx.match(tail)
        if m:
            matched_dec = name
            matched_tok = m.group(0).strip()
            rest = tail[m.end():]
            break
    if not matched_dec:
        return None, None
    # Scan the ENTIRE ruling tail (not only `rest`): a recognized ruling containing negation, cessation,
    # or retraction language returns CONFLICT so multiline reports NEVER silently drop contradictory rulings!
    if _ARB_POST_NEGATION_RE.search(tail):
        return "CONFLICT", None
    m_sep = _ARB_CONJOINED_SEP_RE.match(rest)
    if m_sep:
        after_sep = rest[m_sep.end():].lstrip("*_`~ ").strip()
        for other_name, other_rx in _ARB_ALL_RULES:
            if other_name != matched_dec and other_rx.match(after_sep):
                return "CONFLICT", None
    for um in _ARB_UPPER_TOKEN_RE.finditer(tail):
        other_dec = _ARB_UPPER_TOKEN_MAP.get(um.group(1))
        if other_dec and other_dec != matched_dec:
            return "CONFLICT", None
    for cm in _ARB_CI_CONFLICT_RE.finditer(tail):
        raw_word = cm.group(1)
        word = raw_word.lower()
        other_dec = _ARB_CI_CONFLICT_MAP.get(word)
        if not other_dec or other_dec == matched_dec:
            continue
        if word == "block" and _ARB_BLOCK_NOUN_PREFIX_RE.search(tail[:cm.start()]):
            continue
        # Preserve ordinary lowercase prose like "REJECT — keep strict check", while rejecting uppercase KEEP or ruling cues
        if word == "keep" and raw_word != "KEEP" and not _ARB_KEEP_DECISION_CUE_RE.search(tail[:cm.start()]):
            continue
        return "CONFLICT", None
    if matched_dec in _ARB_REPAIR_DECISIONS and _ARB_ZH_HARD_STOP_CONFLICT_RE.search(tail):
        return "CONFLICT", None
    if matched_dec in ("OVERTURN", "APPROVE") and _ARB_ZH_UPHOLD_CONFLICT_RE.search(tail):
        return "CONFLICT", None
    if matched_dec in ("UPHOLD", "REJECT", "STOP", "BLOCK", "ESCALATE") and _ARB_ZH_POS_CONFLICT_RE.search(tail):
        return "CONFLICT", None
    return matched_dec, matched_tok


def parse_arbitration_decision(report_text, *, allow_blockquote=False):
    """Strictly parse structured arbitration decision (rejecting fenced, quoted, example, placeholder, withheld, or conflicting rulings)."""
    invalid = {
        "valid": False,
        "decision": None,
        "raw_token": None,
        "allows_repair": False,
        "unlocks_same_sha_fail": False,
    }
    if not isinstance(report_text, str) or not report_text.strip():
        return invalid
    unquoted = _strip_fenced_code_blocks(report_text)
    expanded_lines = []
    example_section_depth = None
    for ln in unquoted.splitlines():
        exp = _expand_tabs_from_col(ln, 0)
        if not allow_blockquote and exp.lstrip(" ").startswith(">"):
            continue
        m_hdr = re.match(r"^\s*(#{1,6})\s+(.*)$", exp)
        if m_hdr:
            lvl = len(m_hdr.group(1))
            htxt = m_hdr.group(2)
            if example_section_depth is not None:
                if lvl > example_section_depth:
                    continue
                example_section_depth = lvl if _ARB_EXAMPLE_HEADING_RE.search(htxt) else None
                if example_section_depth is not None:
                    continue
            elif _ARB_EXAMPLE_HEADING_RE.search(htxt):
                example_section_depth = lvl
                continue
        if example_section_depth is not None:
            continue
        expanded_lines.append(exp)
    expanded = "\n".join(expanded_lines)
    found = []
    for m in ARBITRATION_RE.finditer(expanded):
        tail = m.group(1).strip().strip("*_`~").strip()
        if not tail or _ARB_TEMPLATE_PLACEHOLDER_RE.search(tail):
            continue
        # B05: Evaluate withheld / explicit negation / retraction / non-decision lines BEFORE
        # _ARB_NON_DECISION_RE or _ARB_DECISION_OK_RE can skip them, so multiline rulings like
        # "仲裁：推翻\n仲裁：无法推翻", "仲裁：推翻\n仲裁：尚未裁决", or
        # "ARBITRATION: OVERTURN\nARBITRATION: pending final ruling" fail closed as CONFLICT!
        if not _ARB_EXAMPLE_PROSE_RE.search(tail):
            if _ARB_WITHHELD_RE.search(tail):
                return invalid
            if _ARB_NEGATED_RE.match(tail):
                return invalid
            if _ARB_POST_NEGATION_RE.search(tail) and (
                _ARB_CI_CONFLICT_RE.search(tail)
                or _ARB_ZH_POS_CONFLICT_RE.search(tail)
                or _ARB_ZH_HARD_STOP_CONFLICT_RE.search(tail)
                or _ARB_ZH_UPHOLD_CONFLICT_RE.search(tail)
                or re.search(r"(?:ruling|decision|verdict|arbitration|裁决|决定|结论|修复|执行)", tail, re.I)
            ):
                return invalid
            if _ARB_NON_DECISION_RE.match(tail):
                return invalid
        elif _ARB_NON_DECISION_RE.match(tail):
            continue
        word_chars = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", tail)
        if len(word_chars) < 2 or not _ARB_DECISION_OK_RE.match(tail):
            continue
        dec, raw_tok = _classify_arb_tail(tail)
        if dec == "CONFLICT":
            return invalid
        if dec:
            found.append((dec, raw_tok))
    if not found:
        return invalid
    distinct = {d for d, _ in found}
    if len(distinct) > 1:
        return invalid
    dec, raw_tok = found[-1]
    return {
        "valid": True,
        "decision": dec,
        "raw_token": raw_tok,
        "allows_repair": dec in _ARB_REPAIR_DECISIONS,
        "unlocks_same_sha_fail": dec == "OVERTURN",
    }


def has_valid_arbitration_report(report_text):
    """Return True if report_text has a non-fenced ARBITRATION/仲裁结论 line with a concrete non-template decision."""
    return bool(parse_arbitration_decision(report_text, allow_blockquote=True)["valid"])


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

    if runner_kind == "codex":
        violations = []
        for tname, _args in (tool_calls or []):
            low = str(tname or "").strip().lower()
            if low in ("edit", "write", "file_change", "apply_patch", "patch", "write_file", "edit_file"):
                violations.append("codex_ro_write_tool:%s" % low)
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
                if os.name != "nt":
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
_TRANSIENT_NON_BILLABLE_REASONS = frozenset({"quota", "network", "auth", "interrupted", "orphaned", "config_error"})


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


def index_arbitration_audit_rows(block_name, audit_rows):
    """Build global run_id spawn/exit uniqueness counts across ALL blocks & roles and block-local arbitrator spawn index."""
    global_spawn_counts = {}
    global_exit_counts = {}
    norm_rows = []
    arb_spawns = {}
    arb_spawn_idx = {}
    for item in audit_rows or ():
        row = item[2] if (isinstance(item, tuple) and len(item) == 3) else item
        if not isinstance(row, dict) or row.get("source") == "standalone_exec":
            continue
        ev = row.get("event")
        raw_rid = row.get("run_id")
        if isinstance(raw_rid, str) and raw_rid.strip():
            rid_key = raw_rid.strip()
            if ev == "spawn":
                global_spawn_counts[rid_key] = global_spawn_counts.get(rid_key, 0) + 1
            elif ev == "exit":
                global_exit_counts[rid_key] = global_exit_counts.get(rid_key, 0) + 1
        if row.get("block") != block_name:
            continue
        idx = len(norm_rows)
        norm_rows.append(row)
        if row.get("role") == "arbitrator" and ev == "spawn" and isinstance(raw_rid, str) and raw_rid and raw_rid == raw_rid.strip():
            if raw_rid not in arb_spawns:
                arb_spawns[raw_rid] = row
                arb_spawn_idx[raw_rid] = idx
    return norm_rows, global_spawn_counts, global_exit_counts, arb_spawns, arb_spawn_idx


def validate_arbitrator_pair(
    row,
    idx,
    block_name,
    global_spawn_counts,
    global_exit_counts,
    arb_spawns,
    arb_spawn_idx,
    *,
    canonical_model_fn=None,
    require_input_sha=True,
    expected_frozen_digest=None,
):
    """Shared authoritative arbitrator spawn/exit pair validation used by BOTH same-SHA replay and budget replay."""
    canon_fn = canonical_model_fn or (lambda m: str(m or "").strip().lower())
    raw_rid = row.get("run_id")
    rid = raw_rid if (isinstance(raw_rid, str) and raw_rid and raw_rid == raw_rid.strip()) else ""
    if not rid:
        return False, None
    if global_spawn_counts.get(rid) != 1 or global_exit_counts.get(rid) != 1:
        return False, None
    if arb_spawn_idx.get(rid, idx) >= idx:
        return False, None
    sp = arb_spawns.get(rid)
    if sp is None:
        return False, None
    if sp.get("block") != block_name or sp.get("role") != "arbitrator":
        return False, None
    if canon_fn(sp.get("model")) != canon_fn(row.get("model")):
        return False, None
    sp_sha = sp.get("input_sha")
    hsha = row.get("head_sha")
    if require_input_sha:
        if not isinstance(sp_sha, str) or not sp_sha or sp_sha != hsha:
            return False, None
    elif sp_sha is not None and hsha is not None and sp_sha != hsha:
        return False, None
    if sp.get("frozen_digest") != row.get("frozen_digest"):
        return False, None
    if expected_frozen_digest is not None:
        if row.get("frozen_digest") != expected_frozen_digest or sp.get("frozen_digest") != expected_frozen_digest:
            return False, None
    rc_val = row.get("rc")
    cli_rc_val = row.get("cli_rc")
    if isinstance(rc_val, bool) or rc_val != 0 or isinstance(cli_rc_val, bool) or cli_rc_val != 0:
        return False, None
    if row.get("final_status") != "ok" or row.get("reason") not in (None, "normal"):
        return False, None
    codex_ro_arb = (
        str(row.get("isolation_level") or "") == "codex_ro_sandbox"
        and str(sp.get("isolation_level") or "") == "codex_ro_sandbox"
        and canon_fn(row.get("model")).startswith("gpt-")
    )
    if row.get("isolation_verified") is not True and not codex_ro_arb:
        return False, None
    return True, sp


def _canonical_model_id(model, policy=None):
    m = str(model or "").strip()
    if not m:
        return ""
    aliases = ((policy or DEFAULT_POLICY).get("aliases") or {})
    if isinstance(aliases, dict) and m in aliases:
        return str(aliases[m]).strip().lower()
    return m.lower()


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
    arbitration_hard_stopped = False
    arbitration_hard_stop_decision = None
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
    latest_frozen_digest = None

    norm_rows, global_spawn_counts, global_exit_counts, arb_spawns, arb_spawn_idx = index_arbitration_audit_rows(
        block_name, audit_rows
    )

    for idx, row in enumerate(norm_rows):
        kind = row.get("event")
        if kind == "freeze_tests":
            fdig = row.get("digest")
            if isinstance(fdig, str) and fdig:
                latest_frozen_digest = fdig
            if row.get("test_writer_model"):
                seen_tw_fams.add(fam_of(row["test_writer_model"]))
            continue
        if kind in ("tests_amend_abort", "freeze_tests_rollback"):
            rdig = row.get("restored_digest")
            if isinstance(rdig, str) and rdig:
                latest_frozen_digest = rdig
            elif kind == "freeze_tests_rollback" and row.get("restored_digest") is None:
                latest_frozen_digest = None
            continue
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
                raw_v = row.get("raw_review_verdict")
                is_raw_fail = (raw_v == "FAIL") or (raw_v is None and verdict == "FAIL")
                if is_raw_fail and sha and final_ok:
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
                raw_sv = row.get("schema_version", 1)
                is_valid_legacy_sv = (
                    isinstance(raw_sv, int)
                    and not isinstance(raw_sv, bool)
                    and raw_sv in (1, 2)
                )
                legacy_budget_only = (
                    is_valid_legacy_sv
                    and "arbitration_decision" not in row
                    and "run_id" not in row
                    and row.get("arbitration_valid") is True
                )
                if legacy_budget_only:
                    pair_ok = (final_ok and reason in (None, "normal") and iso_ok)
                else:
                    pair_ok, _sp_arb = validate_arbitrator_pair(
                        row, idx, block_name,
                        global_spawn_counts, global_exit_counts, arb_spawns, arb_spawn_idx,
                        canonical_model_fn=lambda m: _canonical_model_id(m, policy=policy),
                        require_input_sha=True,
                        expected_frozen_digest=latest_frozen_digest,
                    )
                if pair_ok and arb_ok and indep_ok:
                    dec = row.get("arbitration_decision")
                    if dec in _ARB_HARD_STOP_DECISIONS:
                        arbitration_hard_stopped = True
                        arbitration_hard_stop_decision = dec
                    elif (dec in _ARB_REPAIR_DECISIONS or legacy_budget_only) and not arbitration_hard_stopped:
                        consec_gate_fails = 0
                        gate_arb_latched = False
                        epoch_sha_order = []
                        epoch_sha_outcomes = {}
                        last_disputing_reviewer_models = []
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
        "arbitration_hard_stopped": arbitration_hard_stopped,
        "arbitration_hard_stop_decision": arbitration_hard_stop_decision,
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


def select_arbitrator(
    writers,
    test_writers,
    disputing_reviewers,
    family_fn,
    policy=None,
    *,
    platform=None,
    risk="normal",
    has_seatbelt=None,
    allow_win_agy=False,
):
    """Select an eligible independent arbitrator excluding writer, test-writer, disputing, unavailable, and platform-ineligible families."""
    pol = policy or DEFAULT_POLICY
    unavail_raw = os.environ.get("MMM_UNAVAILABLE_FAMILIES", "")
    unavail = {x.strip().lower() for x in unavail_raw.split(",") if x.strip()}
    excluded = set(unavail)
    for m in list(writers or []) + list(test_writers or []) + list(disputing_reviewers or []):
        f = family_fn(m)
        if f and f != "unknown":
            excluded.add(f)
    eff_plat = platform
    eff_sb = has_seatbelt
    if eff_sb is False or (eff_plat == "nt" and not eff_sb):
        # Without OS-level Seatbelt (e.g. Windows or Linux without Seatbelt), agy has no pre-execution read-only sandbox (isolation_verified=False), so it can never authorize strict arbitration.
        excluded.add("claude")
        excluded.add("gemini")
    candidates = ((pol.get("routing") or {}).get("arbitrator_priority")
                  or DEFAULT_POLICY["routing"]["arbitrator_priority"])
    for cand in candidates:
        cf = family_fn(cand)
        if cf != "unknown" and cf not in excluded:
            return cand, excluded
    return None, excluded


# ---------------------------------------------------------------------------
# WS1: Grok Provider Circuit Breaker (shared cache + strict logical accounting)
# ---------------------------------------------------------------------------
_GROK_CIRCUIT_QUALIFYING_REASONS = frozenset({"network", "quota"})


def grok_circuit_config(policy=None):
    """Return validated Grok circuit-breaker settings from policy/DEFAULT_POLICY."""
    src = policy if isinstance(policy, dict) else DEFAULT_POLICY
    def_cb = DEFAULT_POLICY["families"]["grok"]["circuit_breaker"]
    raw_cb = (((src.get("families") or {}).get("grok") or {}).get("circuit_breaker")) or {}
    if not isinstance(raw_cb, dict):
        raw_cb = {}

    def _pos_int(val, fallback, lo=1, hi=86400):
        if isinstance(val, int) and not isinstance(val, bool) and lo <= val <= hi:
            return val
        return fallback

    fb_model = str(raw_cb.get("fallback_model") or def_cb["fallback_model"]).strip() or def_cb["fallback_model"]
    fb_lens = str(raw_cb.get("fallback_lens") or def_cb["fallback_lens"]).strip() or def_cb["fallback_lens"]
    return {
        "failure_threshold": _pos_int(raw_cb.get("failure_threshold"), def_cb["failure_threshold"], lo=1, hi=20),
        "cooldown_seconds": _pos_int(raw_cb.get("cooldown_seconds"), def_cb["cooldown_seconds"], lo=1, hi=3600),
        "fallback_model": fb_model,
        "fallback_lens": fb_lens,
    }


def resolve_grok_circuit_path(env=None):
    """Resolve Grok circuit-breaker state path; returns None under test/CI mode when MMM_GROK_CIRCUIT_FILE is unset."""
    env_src = os.environ if env is None else env
    explicit = str(env_src.get("MMM_GROK_CIRCUIT_FILE") or "").strip()
    if explicit:
        if (not os.path.isabs(explicit) or _has_ambiguous_dot_segments(explicit)
                or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in explicit)):
            return None
        return explicit
    test_mode = str(env_src.get("MMM_TEST_MODE") or "").strip().lower()
    if test_mode and test_mode not in ("0", "false", "no", "off"):
        return None
    if str(env_src.get("PYTEST_CURRENT_TEST") or "").strip():
        return None
    ci_val = str(env_src.get("CI") or "").strip().lower()
    if ci_val and ci_val not in ("0", "false", "no"):
        return None
    if os.name == "nt":
        local_app = str(env_src.get("LOCALAPPDATA") or "").strip()
        if local_app and is_fully_qualified_home_dir(local_app):
            return os.path.join(local_app, "mmm-state", "grok-circuit.json")
    home_dir = resolve_user_home_dir(env=env)
    if not home_dir:
        return None
    return os.path.join(home_dir, ".cache", "mmm-state", "grok-circuit.json")


def _default_grok_circuit_state(source_path=None):
    return {
        "version": 1,
        "provider": "grok",
        "circuit_epoch": 0,
        "consecutive_failures": 0,
        "logical_failure_ids": [],
        "failure_run_ids": [],
        "opened_at": None,
        "open_until": None,
        "open_reason": None,
        "last_failure_reason": None,
        "last_failure_run_id": None,
        "last_failure_at": None,
        "last_success_at": None,
        "pool_blocked_until": None,
        "is_open": False,
        "remaining_sec": 0.0,
        "source_path": source_path,
    }


def _finite_float_or_none(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    return None


def _parse_iso_epoch(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return float(dt.timestamp())
    except Exception:
        return None


def _normalize_grok_circuit_state(raw, now_ts, source_path=None):
    st = _default_grok_circuit_state(source_path=source_path)
    if not isinstance(raw, dict):
        return st
    ep = raw.get("circuit_epoch")
    if isinstance(ep, int) and not isinstance(ep, bool) and ep >= 0:
        st["circuit_epoch"] = ep
    cf = raw.get("consecutive_failures")
    if isinstance(cf, int) and not isinstance(cf, bool) and cf >= 0:
        st["consecutive_failures"] = cf
    for lk in ("logical_failure_ids", "failure_run_ids"):
        lv = raw.get(lk)
        if isinstance(lv, list):
            st[lk] = [str(x) for x in lv if isinstance(x, str) and x.strip()][:16]
    st["opened_at"] = _finite_float_or_none(raw.get("opened_at"))
    st["open_until"] = _finite_float_or_none(raw.get("open_until"))
    st["pool_blocked_until"] = _finite_float_or_none(raw.get("pool_blocked_until"))
    st["last_failure_at"] = _finite_float_or_none(raw.get("last_failure_at"))
    st["last_success_at"] = _finite_float_or_none(raw.get("last_success_at"))
    for sk in ("open_reason", "last_failure_reason", "last_failure_run_id"):
        sv = raw.get(sk)
        if isinstance(sv, str) and sv.strip():
            st[sk] = sv.strip()[:120]

    # Clamp effective open window
    eff_until = 0.0
    eff_reason = None
    if st["open_until"] is not None and st["open_until"] > now_ts:
        eff_until = st["open_until"]
        eff_reason = st["open_reason"] or "consecutive_upstream_failures"
    if st["pool_blocked_until"] is not None and st["pool_blocked_until"] > now_ts:
        if st["pool_blocked_until"] > eff_until:
            eff_until = st["pool_blocked_until"]
            eff_reason = "all_pool_accounts_unavailable"
        elif eff_reason is None:
            eff_reason = "all_pool_accounts_unavailable"
    st["is_open"] = eff_until > now_ts
    st["remaining_sec"] = round(max(0.0, eff_until - now_ts), 2) if st["is_open"] else 0.0
    if st["is_open"] and eff_reason:
        st["open_reason"] = eff_reason
    return st


def _ensure_safe_dir_incremental(dir_path):
    """Validate all existing ancestors BEFORE any filesystem mutation, then create missing components
    one-by-one while rejecting symlinks, reparse points/junctions, and non-directories at every step."""
    if not dir_path or not os.path.isabs(dir_path) or _has_ambiguous_dot_segments(dir_path):
        raise OSError("Refusing relative or ambiguous Grok circuit directory path")
    norm = os.path.normpath(dir_path)
    drive, tail = os.path.splitdrive(norm)
    parts = [p for p in tail.replace("\\", "/").split("/") if p]
    if drive:
        cur = drive + os.sep
    else:
        cur = os.sep
    # Phase 1: Verify every existing ancestor BEFORE creating anything!
    probe = cur
    missing_parts = []
    hit_missing = False
    for part in parts:
        nxt = os.path.join(probe, part)
        if not hit_missing and os.path.lexists(nxt):
            if os.path.islink(nxt) or _path_or_ancestor_is_link_or_reparse(nxt) or not os.path.isdir(nxt):
                raise OSError("Refusing symlink/reparse/non-directory ancestor in Grok circuit path: %s" % nxt)
            probe = nxt
        else:
            hit_missing = True
            missing_parts.append(part)
    # Phase 2: Create missing components incrementally and re-verify each step
    cur = probe
    for part in missing_parts:
        cur = os.path.join(cur, part)
        try:
            if os.name == "nt":
                os.mkdir(cur)
            else:
                os.mkdir(cur, 0o700)
        except FileExistsError:
            pass
        if os.path.islink(cur) or _path_or_ancestor_is_link_or_reparse(cur) or not os.path.isdir(cur):
            raise OSError("Refusing symlink/reparse/non-directory component in Grok circuit path: %s" % cur)


def _grok_circuit_parent_safe(path):
    if not path or not os.path.isabs(path) or _has_ambiguous_dot_segments(path):
        return False
    parent = os.path.dirname(path)
    if not parent:
        return False
    if os.path.lexists(parent):
        if os.path.islink(parent) or _path_or_ancestor_is_link_or_reparse(parent) or not os.path.isdir(parent):
            return False
    else:
        # Check deepest existing ancestor even when parent does not exist yet
        probe = parent
        while probe:
            if os.path.lexists(probe):
                if os.path.islink(probe) or _path_or_ancestor_is_link_or_reparse(probe) or not os.path.isdir(probe):
                    return False
                break
            nxt = os.path.dirname(probe)
            if nxt == probe:
                break
            probe = nxt
    if os.path.lexists(path):
        if os.path.islink(path) or _path_or_ancestor_is_link_or_reparse(path):
            return False
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return False
        except OSError:
            return False
    return True


@contextlib.contextmanager
def _grok_circuit_flock(path):
    lock_path = path + ".lock"
    if not _grok_circuit_parent_safe(path) or not _grok_circuit_parent_safe(lock_path):
        raise OSError("Refusing unsafe or symlinked Grok circuit lock path")
    parent = os.path.dirname(lock_path)
    if parent:
        _ensure_safe_dir_incremental(parent)
    if os.path.lexists(lock_path):
        if os.path.islink(lock_path) or _path_or_ancestor_is_link_or_reparse(lock_path):
            raise OSError("Refusing symlink/reparse Grok circuit lock file")
        if not stat.S_ISREG(os.lstat(lock_path).st_mode):
            raise OSError("Refusing non-regular Grok circuit lock file")
    o_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(lock_path, o_flags, 0o600)
    try:
        st_fd = os.fstat(fd)
        st_lk = os.lstat(lock_path)
        if (not stat.S_ISREG(st_fd.st_mode)
                or _path_or_ancestor_is_link_or_reparse(lock_path)
                or not os.path.samestat(st_fd, st_lk)):
            raise OSError("Refusing substituted or non-regular Grok circuit lock file")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    fh = os.fdopen(fd, "r+b")
    try:
        if os.name == "nt":
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            deadline = time.monotonic() + 5.0
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


def _atomic_write_circuit_json(path, payload):
    if not _grok_circuit_parent_safe(path):
        raise OSError("Refusing symlinked or non-regular Grok circuit path")
    parent = os.path.dirname(path)
    if parent:
        _ensure_safe_dir_incremental(parent)
    if not _grok_circuit_parent_safe(path):
        raise OSError("Refusing symlinked or non-regular Grok circuit path")
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), secrets.token_hex(4))
    data = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    o_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, o_flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if not _grok_circuit_parent_safe(path):
            raise OSError("Refusing symlinked or non-regular Grok circuit path before replace")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_raw_grok_circuit_unlocked(path):
    if not path or not os.path.lexists(path):
        return None
    if not _is_regular_non_link_file(path):
        return None
    try:
        with open(path, encoding="utf-8", errors="strict") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def read_grok_circuit_state(env=None, policy=None, now_ts=None):
    """Read Grok circuit-breaker state fail-open (refusing symlinks/reparse points)."""
    now_v = float(time.time() if now_ts is None else now_ts)
    path = resolve_grok_circuit_path(env=env)
    if not path:
        return _default_grok_circuit_state(source_path=None)
    raw = _read_raw_grok_circuit_unlocked(path)
    return _normalize_grok_circuit_state(raw, now_v, source_path=path)


def record_grok_circuit_outcome(
    final_status,
    reason,
    run_id=None,
    *,
    retry_of=None,
    will_retry=False,
    source=None,
    env=None,
    policy=None,
    now_ts=None,
):
    """Update shared Grok circuit-breaker cache strictly on completed logical block runs.

    - Excludes will_retry=True and source=='standalone_exec'.
    - Only reason in ('network', 'quota') increments; ok/normal resets; other reasons do not increment.
    - Deduplicates logical runs by (retry_of or run_id).
    """
    now_v = float(time.time() if now_ts is None else now_ts)
    cfg = grok_circuit_config(policy)
    path = resolve_grok_circuit_path(env=env)
    if not path:
        return _default_grok_circuit_state(source_path=None)
    if will_retry or source == "standalone_exec":
        return read_grok_circuit_state(env=env, policy=policy, now_ts=now_v)
    fs = str(final_status or "").strip().lower()
    rsn = str(reason or "normal").strip().lower() or "normal"
    is_reset = (fs == "ok" and rsn == "normal")
    is_qualifying_fail = (fs == "error" and rsn in _GROK_CIRCUIT_QUALIFYING_REASONS)
    if not is_reset and not is_qualifying_fail:
        return read_grok_circuit_state(env=env, policy=policy, now_ts=now_v)

    logical_id = str(retry_of or run_id or "").strip() or None
    rid_str = str(run_id or "").strip() or None
    try:
        with _grok_circuit_flock(path):
            raw = _read_raw_grok_circuit_unlocked(path) or {}
            st = _normalize_grok_circuit_state(raw, now_v, source_path=path)
            if is_reset:
                st["circuit_epoch"] = int(st.get("circuit_epoch") or 0) + 1
                st["consecutive_failures"] = 0
                st["logical_failure_ids"] = []
                st["failure_run_ids"] = []
                st["opened_at"] = None
                st["open_until"] = None
                st["open_reason"] = None
                st["pool_blocked_until"] = None
                st["last_success_at"] = now_v
            else:
                # Deduplicate by logical_id (retry_of or run_id)
                lids = list(st.get("logical_failure_ids") or [])
                fids = list(st.get("failure_run_ids") or [])
                if logical_id is None or logical_id not in lids:
                    if logical_id is not None:
                        lids.append(logical_id)
                    if rid_str is not None and rid_str not in fids:
                        fids.append(rid_str)
                    st["logical_failure_ids"] = lids[-16:]
                    st["failure_run_ids"] = fids[-16:]
                    st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
                    st["last_failure_reason"] = rsn
                    st["last_failure_run_id"] = rid_str or logical_id
                    st["last_failure_at"] = now_v
                    if st["consecutive_failures"] >= cfg["failure_threshold"]:
                        st["opened_at"] = now_v
                        st["open_until"] = now_v + float(cfg["cooldown_seconds"])
                        st["open_reason"] = "consecutive_upstream_failures"
            persisted = {
                "version": 1,
                "provider": "grok",
                "circuit_epoch": st["circuit_epoch"],
                "consecutive_failures": st["consecutive_failures"],
                "logical_failure_ids": st["logical_failure_ids"],
                "failure_run_ids": st["failure_run_ids"],
                "opened_at": st["opened_at"],
                "open_until": st["open_until"],
                "open_reason": st["open_reason"],
                "last_failure_reason": st["last_failure_reason"],
                "last_failure_run_id": st["last_failure_run_id"],
                "last_failure_at": st["last_failure_at"],
                "last_success_at": st["last_success_at"],
                "pool_blocked_until": st["pool_blocked_until"],
            }
            _atomic_write_circuit_json(path, persisted)
            return _normalize_grok_circuit_state(persisted, now_v, source_path=path)
    except OSError:
        return _default_grok_circuit_state(source_path=path)


def sync_grok_circuit_from_pool(grok_pool_res, env=None, policy=None, now_ts=None):
    """Sync pool_blocked_until from live mmm_quota.collect_grok_pool() output."""
    now_v = float(time.time() if now_ts is None else now_ts)
    cfg = grok_circuit_config(policy)
    path = resolve_grok_circuit_path(env=env)
    if not path:
        return _default_grok_circuit_state(source_path=None)
    if not isinstance(grok_pool_res, dict) or grok_pool_res.get("ok") is not True:
        return read_grok_circuit_state(env=env, policy=policy, now_ts=now_v)
    total = grok_pool_res.get("total")
    if total is None:
        total = grok_pool_res.get("total_count")
    avail = grok_pool_res.get("available_count")
    if (not isinstance(total, int) or isinstance(total, bool) or total <= 0
            or not isinstance(avail, int) or isinstance(avail, bool) or avail < 0):
        return read_grok_circuit_state(env=env, policy=policy, now_ts=now_v)

    new_pool_until = None
    if avail == 0:
        earliest_ts = None
        for acc in (grok_pool_res.get("accounts") or []):
            if not isinstance(acc, dict) or acc.get("state") == "unavailable":
                continue
            blockers = []
            for key in ("rate_limit_reset_at", "temp_unschedulable_until", "overload_until"):
                ts = _parse_iso_epoch(acc.get(key))
                if ts is not None and ts > now_v:
                    blockers.append(ts)
            if acc.get("weekly_exhausted") is True or acc.get("state") == "exhausted":
                wk_ts = _parse_iso_epoch(acc.get("weekly_reset"))
                if wk_ts is not None and wk_ts > now_v:
                    blockers.append(wk_ts)
            if blockers:
                acct_unblock = max(blockers)
                if earliest_ts is None or acct_unblock < earliest_ts:
                    earliest_ts = acct_unblock
        if earliest_ts is not None and earliest_ts > now_v:
            new_pool_until = min(earliest_ts, now_v + 1800.0)
        else:
            new_pool_until = now_v + float(cfg["cooldown_seconds"])

    try:
        with _grok_circuit_flock(path):
            raw = _read_raw_grok_circuit_unlocked(path) or {}
            st = _normalize_grok_circuit_state(raw, now_v, source_path=path)
            st["pool_blocked_until"] = new_pool_until
            if new_pool_until is not None:
                if not st.get("open_reason"):
                    st["open_reason"] = "all_pool_accounts_unavailable"
            elif st.get("open_reason") == "all_pool_accounts_unavailable":
                st["open_reason"] = None
            persisted = {
                "version": 1,
                "provider": "grok",
                "circuit_epoch": st["circuit_epoch"],
                "consecutive_failures": st["consecutive_failures"],
                "logical_failure_ids": st["logical_failure_ids"],
                "failure_run_ids": st["failure_run_ids"],
                "opened_at": st["opened_at"],
                "open_until": st["open_until"],
                "open_reason": st["open_reason"],
                "last_failure_reason": st["last_failure_reason"],
                "last_failure_run_id": st["last_failure_run_id"],
                "last_failure_at": st["last_failure_at"],
                "last_success_at": st["last_success_at"],
                "pool_blocked_until": st["pool_blocked_until"],
            }
            _atomic_write_circuit_json(path, persisted)
            return _normalize_grok_circuit_state(persisted, now_v, source_path=path)
    except OSError:
        return _default_grok_circuit_state(source_path=path)
