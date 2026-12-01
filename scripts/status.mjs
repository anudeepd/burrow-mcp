import { findPython, runPython } from "./runtime.mjs";

const CONFIG_CHECK = "from burrow_mcp.settings import Settings; Settings.load()";

function lastLine(value) {
  return String(value || "")
    .trim()
    .split(/\r?\n/)
    .filter(Boolean)
    .pop();
}

export function setupProblems(env = process.env) {
  const python = findPython(env);
  if (!python) {
    return [
      "Python 3.9 or later was not found. Install Python 3.9+ or set BURROW_MCP_PYTHON to its executable.",
    ];
  }

  const result = runPython(python, ["-c", CONFIG_CHECK], {
    env,
    stdio: ["ignore", "ignore", "pipe"],
  });
  if (result.status === 0) {
    return [];
  }

  const detail = lastLine(result.stderr);
  if (!detail || detail.includes("BURROW_BASE_URL is required")) {
    return [
      "Burrow is not configured. Run `gemini extensions config burrow` and set the Burrow base URL.",
    ];
  }
  return [
    `Burrow configuration is invalid: ${detail} Run \`gemini extensions config burrow\` to correct it.`,
  ];
}
