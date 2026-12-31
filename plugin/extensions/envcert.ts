// plugin/extensions/envcert.ts — OMP extension (loaded via package.json#omp.extensions)
// Standalone TypeScript types so `bun build` compiles without external npm type packages.
// Shares environment configuration with the Claude Code hook (plugin/hooks/pre_tool.py):
//   ENVCERT_PROTECT       colon-separated paths/globs protected against agent writes
//   ENVCERT_PROTECT_READ  colon-separated paths/globs protected against agent reads (and writes)

import * as fs from "node:fs";
import * as path from "node:path";

interface EnvToolEvent {
  toolName: string;
  input?: Record<string, unknown>;
}

interface EnvContext {
  cwd: string;
}

interface EnvExtensionAPI {
  setLabel?(label: string): void;
  on(event: "tool_call", handler: (event: EnvToolEvent, ctx: EnvContext) => Promise<{ block: boolean; reason: string } | undefined>): void;
  registerCommand(name: string, def: { description: string; handler: (args: string, ctx: EnvContext) => Promise<void> | void }): void;
  sendMessage(message: Record<string, unknown>, options?: { triggerTurn?: boolean }): void;
}

function splitList(raw: string | undefined): string[] {
  return (raw ?? "").split(":").map(s => s.trim()).filter(Boolean);
}

function globRegex(glob: string): RegExp {
  const esc = glob.replace(/[.+^${}()|[\]\\]/g, "\\$&")
    .replace(/\*\*/g, "\u0000")
    .replace(/\*/g, "[^/]*")
    .replace(/\u0000/g, ".*");
  return new RegExp(`^${esc}$`);
}

function matchesPatterns(rels: string[], patterns: string[]): boolean {
  for (const raw of patterns) {
    const pat = raw.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
    if (!pat) continue;
    const hasMagic = /[*?[]/.test(pat);
    for (const r of rels) {
      const rel = r.replace(/\\/g, "/").replace(/^\/+/, "");
      if (hasMagic) {
        if (globRegex(pat).test(rel)) return true;
      } else if (rel === pat || rel.startsWith(pat + "/")) {
        return true;
      }
    }
  }
  return false;
}

function canonicalCandidates(cwd: string, target: string): string[] {
  let baseReal = cwd;
  try { baseReal = fs.realpathSync(cwd); } catch { /* keep lexical cwd */ }
  const abs = path.resolve(baseReal, target);
  const toPosix = (p: string) => p.split(path.sep).join("/");
  let real = abs;
  let cur = abs;
  const missing: string[] = [];
  for (;;) {
    try {
      const r = fs.realpathSync(cur);
      real = missing.length ? path.join(r, ...missing) : r;
      break;
    } catch {
      const parent = path.dirname(cur);
      if (parent === cur) break;
      missing.unshift(path.basename(cur));
      cur = parent;
    }
  }
  const out = new Set<string>();
  for (const cand of [abs, real]) {
    const rel = path.relative(baseReal, cand);
    if (!(rel === ".." || rel.startsWith(".." + path.sep) || path.isAbsolute(rel))) {
      out.add(toPosix(rel));
    }
    out.add(toPosix(cand).replace(/^\/+/, ""));
  }
  return Array.from(out);
}

function inputTargets(input: Record<string, unknown>): string[] {
  const out: string[] = [];
  for (const k of ["path", "file_path"]) {
    if (typeof input[k] === "string") out.push(input[k] as string);
  }
  if (Array.isArray(input.paths)) {
    for (const p of input.paths) if (typeof p === "string") out.push(p);
  }
  return out;
}

export default function envcertExtension(pi: EnvExtensionAPI): void {
  pi.setLabel?.("envcert verifier gate guard");

  pi.on("tool_call", async (event, ctx) => {
    const protectW = splitList(process.env.ENVCERT_PROTECT);
    const protectR = splitList(process.env.ENVCERT_PROTECT_READ);
    const tool = event.toolName;
    const input = event.input ?? {};

    if (tool === "write" || tool === "edit" || tool === "ast_edit") {
      for (const target of inputTargets(input)) {
        const rels = canonicalCandidates(ctx.cwd, target);
        if (matchesPatterns(rels, protectW) || matchesPatterns(rels, protectR)) {
          return { block: true, reason: `envcert policy blocks modifying protected verification file: ${target}. Edit source code, not held-out packs, frozen tests, or stamps.` };
        }
      }
    }

    if (tool === "read" && protectR.length > 0) {
      for (const target of inputTargets(input)) {
        const rels = canonicalCandidates(ctx.cwd, target);
        if (matchesPatterns(rels, protectR)) {
          return { block: true, reason: `envcert policy keeps held-out verifier files unreadable in this session: ${target}.` };
        }
      }
    }

    if (tool === "bash" || tool === "eval") {
      const cmd = typeof input.command === "string" ? input.command : typeof input.code === "string" ? input.code : "";
      if (protectW.length > 0 && /\b(rm|mv|cp|tee|sed\s+-i|chmod|chown|git\s+(checkout|restore|apply))\b|>{1,2}/i.test(cmd)) {
        for (const pat of protectW) {
          const stem = pat.replace(/\*\*/g, "").replace(/\*/g, "").replace(/^\/+|\/+$/g, "");
          if (stem.length >= 3 && cmd.includes(stem)) {
            return { block: true, reason: `envcert policy blocks shell modification of protected path stem '${stem}'.` };
          }
        }
      }
    }
    return undefined;
  });

  pi.registerCommand("envcert-status", {
    description: "Show envcert protection settings and stamp/audit presence without adding it to model context",
    handler: (_args, ctx) => {
      const exists = (rel: string) => { try { return fs.existsSync(path.join(ctx.cwd, rel)); } catch { return false; } };
      const body = [
        "**envcert status**",
        `- ENVCERT_PROTECT: ${process.env.ENVCERT_PROTECT || "(unset)"}`,
        `- ENVCERT_PROTECT_READ: ${process.env.ENVCERT_PROTECT_READ || "(unset)"}`,
        `- stamp.json present: ${exists("stamp.json")}`,
        `- audit.json present: ${exists("audit.json")}`,
        "- Authoritative check: run `envcert verify` outside agent context (frozen base tests + stamped held-out pack).",
      ].join("\n");
      pi.sendMessage(
        { customType: "envcert-status", content: body, display: true, attribution: "agent", excludeFromContext: true },
        { triggerTurn: false },
      );
    },
  });
}
