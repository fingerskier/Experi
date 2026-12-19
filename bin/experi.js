#!/usr/bin/env node
"use strict";

const { spawnSync } = require("node:child_process");
const path = require("node:path");

const pkgRoot = path.resolve(__dirname, "..");
const srcDir = path.join(pkgRoot, "src");

const env = { ...process.env };
env.PYTHONPATH = env.PYTHONPATH
  ? `${srcDir}${path.delimiter}${env.PYTHONPATH}`
  : srcDir;

const candidates = process.platform === "win32" ? ["python", "python3"] : ["python3", "python"];

for (const py of candidates) {
  const result = spawnSync(py, ["-m", "experi", ...process.argv.slice(2)], {
    stdio: "inherit",
    env,
  });
  if (result.error && result.error.code === "ENOENT") {
    continue;
  }
  if (result.error) {
    console.error(`experi: failed to launch ${py}: ${result.error.message}`);
    process.exit(1);
  }
  process.exit(result.status === null ? 1 : result.status);
}

console.error("experi: Python 3.10+ is required (neither python3 nor python was found in PATH).");
process.exit(1);
