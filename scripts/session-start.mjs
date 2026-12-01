import { setupProblems } from "./status.mjs";

try {
  const problems = setupProblems();
  const output =
    problems.length > 0
      ? { systemMessage: problems[0], suppressOutput: true }
      : { suppressOutput: true };
  process.stdout.write(JSON.stringify(output));
} catch (error) {
  process.stderr.write(`burrow-mcp hook: ${error.message}\n`);
  process.stdout.write("{}");
}
