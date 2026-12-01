#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..");

const mode = process.argv[2] || "serve";
const extraArgs = process.argv.slice(3);
const moduleName = mode === "export" ? "dashboard.export" : "dashboard.serve";

const candidates = process.platform === "win32" ? ["python", "python3", "py"] : ["python3", "python"];
let selected = null;
for (const cmd of candidates) {
  const probe = spawnSync(cmd, ["--version"], { stdio: "ignore" });
  if (probe.status === 0) {
    selected = cmd;
    break;
  }
}

if (!selected) {
  console.error("Python 3.10+ was not found in PATH.");
  process.exit(1);
}

const result = spawnSync(selected, ["-m", moduleName, ...extraArgs], {
  cwd: repoRoot,
  stdio: "inherit",
});
process.exit(result.status ?? 1);
