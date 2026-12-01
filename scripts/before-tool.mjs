import { setupProblems } from "./status.mjs";

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  raw += chunk;
});
process.stdin.on("end", () => {
  try {
    let input = {};
    try {
      input = JSON.parse(raw || "{}");
    } catch {
      process.stdout.write("{}");
      return;
    }

    const toolName = String(input.tool_name || "");
    if (!toolName.startsWith("mcp_burrow_")) {
      process.stdout.write("{}");
      return;
    }

    const problems = setupProblems();
    if (problems.length > 0) {
      process.stdout.write(
        JSON.stringify({ decision: "deny", reason: problems[0] }),
      );
      return;
    }
    process.stdout.write("{}");
  } catch (error) {
    process.stderr.write(`burrow-mcp hook: ${error.message}\n`);
    process.stdout.write("{}");
  }
});
