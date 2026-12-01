import { spawn } from "node:child_process";

import { extensionRoot, findPython } from "./runtime.mjs";

const python = findPython();
if (!python) {
  process.stderr.write(
    "burrow-mcp: Python 3.9 or later was not found. Install Python 3.9+ or set BURROW_MCP_PYTHON to its executable.\n",
  );
  process.exit(1);
}

const child = spawn(python.command, [...python.args, "-m", "burrow_mcp", "serve"], {
  cwd: extensionRoot,
  env: process.env,
  stdio: "inherit",
});

for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => {
    try {
      child.kill(signal);
    } catch {
      // The child already exited.
    }
  });
}

child.on("error", (error) => {
  process.stderr.write(`burrow-mcp: cannot start Python: ${error.message}\n`);
  process.exit(1);
});

child.on("exit", (code) => {
  process.exit(code ?? 1);
});
