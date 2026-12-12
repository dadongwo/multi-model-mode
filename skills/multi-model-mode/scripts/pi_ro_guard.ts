import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ALLOWED_RO_TOOLS = new Set(["read", "grep", "find", "ls"]);
const ALLOWED_RO_SEARCH_TOOLS = new Set([
  "grok_web_search",
  "grok_x_keyword_search",
  "grok_x_semantic_search",
  "grok_x_user_search",
  "grok_x_thread_fetch",
]);
const PATH_ARG_KEYS_LOWER = new Set([
  "path", "file", "dir", "cwd", "target", "filename", "filepath", "directory",
  "directorypath", "searchpath", "absolutepath",
]);
const IS_WIN = process.platform === "win32";
const WIN_DRIVE_REL_RE = /^[A-Za-z]:(?![\\/])/;
const WIN_DEVICE_OR_EXT_RE = /^(?:\\\\[?.]\\|\/\/[?.]\/)/;
const WIN_UNC_RE = /^(?:\\\\|\/\/)/;
const CTL_RE = /[\x00-\x1f]/;

function stripWinExtended(p: string): string {
  if (!IS_WIN) return p;
  if (p.startsWith("\\\\?\\UNC\\")) return "\\\\" + p.slice(8);
  if (p.startsWith("\\\\?\\")) return p.slice(4);
  return p;
}

function normKey(p: string): string {
  const clean = path.resolve(stripWinExtended(p));
  return IS_WIN ? clean.toLowerCase() : clean;
}

function realpathNearest(absPath: string): string {
  const clean = path.resolve(stripWinExtended(absPath));
  try {
    return stripWinExtended(fs.realpathSync(clean));
  } catch {
    const tail: string[] = [];
    let cur = clean;
    while (true) {
      const parent = path.dirname(cur);
      if (parent === cur) return clean;
      tail.unshift(path.basename(cur));
      cur = parent;
      try {
        const realBase = stripWinExtended(fs.realpathSync(cur));
        return path.join(realBase, ...tail);
      } catch {
        continue;
      }
    }
  }
}

function containsSymlinkOrJunction(rootReal: string, absTarget: string): boolean {
  const rel = path.relative(rootReal, path.resolve(stripWinExtended(absTarget)));
  if (!rel || rel === "." || rel.startsWith("..") || path.isAbsolute(rel)) {
    return false;
  }
  let cur = rootReal;
  for (const part of rel.split(path.sep)) {
    if (!part || part === ".") continue;
    cur = path.join(cur, part);
    try {
      const st = fs.lstatSync(cur);
      if (st.isSymbolicLink()) return true;
      const resolved = stripWinExtended(fs.realpathSync(cur));
      if (normKey(resolved) !== normKey(cur)) return true;
    } catch {
      break;
    }
  }
  return false;
}

function selfSha256(): string {
  try {
    const selfPath = fileURLToPath(import.meta.url);
    return crypto.createHash("sha256").update(fs.readFileSync(selfPath)).digest("hex");
  } catch {
    return "unknown";
  }
}

function parseRoots(): string[] {
  const jsonRaw = (process.env.MMM_RO_ROOTS_JSON || "").trim();
  if (jsonRaw) {
    try {
      const parsed = JSON.parse(jsonRaw);
      if (Array.isArray(parsed)) {
        const cleaned = parsed
          .filter((x): x is string => typeof x === "string" && x.trim().length > 0)
          .map((x) => x.trim());
        if (cleaned.length > 0) return cleaned;
      }
    } catch {
      // Fallback to delimiter-separated MMM_RO_ROOTS
    }
  }
  const rawRoots = (process.env.MMM_RO_ROOTS || "")
    .split(path.delimiter)
    .map((s) => s.trim())
    .filter(Boolean);
  return rawRoots.length > 0 ? rawRoots : [process.cwd()];
}

export default function mmmRoGuard(pi: any) {
  const rootInputs = parseRoots();
  const roots = rootInputs.map((r) => {
    const real = realpathNearest(r);
    return { real, key: normKey(real) };
  });

  const nonce = (process.env.MMM_RO_GUARD_NONCE || "").trim();
  const allowSearch = (process.env.MMM_RO_ALLOW_SEARCH || "").trim() === "1";
  const protPattern = (process.env.MMM_RO_PROTECTED_RE || "").trim();
  let protRe: RegExp | null = null;
  if (protPattern) {
    try {
      protRe = new RegExp(protPattern);
    } catch {
      protRe = null;
    }
  }

  const checkTargetPath = (rawTarget: unknown): { ok: boolean; reason?: string } => {
    if (typeof rawTarget !== "string" || CTL_RE.test(rawTarget)) {
      return { ok: false, reason: "MMM_RO_GUARD blocked invalid path argument" };
    }
    const target = rawTarget.trim() || ".";
    if (IS_WIN) {
      if (WIN_DEVICE_OR_EXT_RE.test(target)) {
        return { ok: false, reason: `MMM_RO_GUARD blocked Windows device/extended path: ${target}` };
      }
      if (WIN_UNC_RE.test(target)) {
        return { ok: false, reason: `MMM_RO_GUARD blocked UNC path: ${target}` };
      }
      if (WIN_DRIVE_REL_RE.test(target)) {
        return { ok: false, reason: `MMM_RO_GUARD blocked drive-relative path: ${target}` };
      }
    }
    const abs = path.resolve(process.cwd(), target);
    const real = realpathNearest(abs);
    const realKey = normKey(real);

    let matchedRoot: { real: string; key: string } | null = null;
    for (const r of roots) {
      if (realKey === r.key || realKey.startsWith(r.key + path.sep)) {
        matchedRoot = r;
        break;
      }
    }
    if (!matchedRoot) {
      return {
        ok: false,
        reason: `MMM_RO_GUARD blocked path outside allowed roots: ${target}`,
      };
    }

    // Also block symlinks or NTFS junctions inside allowed roots pointing elsewhere.
    const absKey = normKey(abs);
    for (const r of roots) {
      if (absKey === r.key || absKey.startsWith(r.key + path.sep)) {
        if (containsSymlinkOrJunction(r.real, abs)) {
          return {
            ok: false,
            reason: `MMM_RO_GUARD blocked symlink/junction traversal: ${target}`,
          };
        }
      }
    }

    if (protRe) {
      const relPosix = path.relative(matchedRoot.real, real).split(path.sep).join("/");
      if (relPosix && protRe.test(relPosix)) {
        return {
          ok: false,
          reason: `MMM_RO_GUARD blocked protected path: ${relPosix}`,
        };
      }
    }
    return { ok: true };
  };

  pi.on("session_start", async () => {
    const digest = selfSha256();
    const parts = ["MMM_RO_GUARD_ACTIVE"];
    if (nonce) parts.push(`nonce=${nonce}`);
    parts.push(`sha256=${digest}`);
    parts.push(`search=${allowSearch ? "1" : "0"}`);
    parts.push(`roots=${roots.map((r) => encodeURIComponent(r.key)).join(",")}`);
    process.stderr.write(parts.join(" ") + "\n");
  });

  pi.on("tool_call", async (event: any) => {
    const toolName = String(event?.toolName || event?.name || "").trim();
    const isSearchTool = allowSearch && ALLOWED_RO_SEARCH_TOOLS.has(toolName);
    if (!ALLOWED_RO_TOOLS.has(toolName) && !isSearchTool) {
      const reason = `MMM_RO_GUARD blocked non-readonly tool: ${toolName}`;
      if (typeof event?.block === "function") event.block(reason);
      return { block: true, reason };
    }
    const input = event?.input ?? event?.args ?? {};
    const targets: unknown[] = [];
    if (input && typeof input === "object") {
      for (const k of Object.keys(input)) {
        if (PATH_ARG_KEYS_LOWER.has(k.toLowerCase()) && input[k] !== undefined && input[k] !== null) {
          targets.push(input[k]);
        }
      }
    }
    if (isSearchTool) {
      if (targets.length > 0) {
        const reason = `MMM_RO_GUARD blocked unexpected path argument on search tool: ${toolName}`;
        if (typeof event?.block === "function") event.block(reason);
        return { block: true, reason };
      }
      return undefined;
    }
    if (targets.length === 0) targets.push(".");
    for (const t of targets) {
      const verdict = checkTargetPath(t);
      if (!verdict.ok) {
        if (typeof event?.block === "function") event.block(verdict.reason);
        return { block: true, reason: verdict.reason };
      }
    }
    return undefined;
  });
}
