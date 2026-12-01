import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const extensionRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);

const VERSION_CHECK = "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)";

export function pythonCandidates(env = process.env) {
  const candidates = [];
  const explicit = (env.BURROW_MCP_PYTHON || "").trim();
  if (explicit) {
    candidates.push({ command: explicit, args: [] });
  }
  if (process.platform === "win32") {
    candidates.push({ command: "py", args: ["-3"] });
    candidates.push({ command: "python", args: [] });
    candidates.push({ command: "python3", args: [] });
  } else {
    candidates.push({ command: "python3", args: [] });
    candidates.push({ command: "python", args: [] });
  }
  return candidates;
}

export function findPython(env = process.env) {
  for (const candidate of pythonCandidates(env)) {
    const result = spawnSync(
      candidate.command,
      [...candidate.args, "-c", VERSION_CHECK],
      {
        env,
        stdio: ["ignore", "ignore", "ignore"],
      },
    );
    if (result.status === 0) {
      return candidate;
    }
  }
  return null;
}

export function runPython(candidate, args, options = {}) {
  return spawnSync(candidate.command, [...candidate.args, ...args], {
    cwd: extensionRoot,
    env: process.env,
    encoding: "utf8",
    ...options,
  });
}
