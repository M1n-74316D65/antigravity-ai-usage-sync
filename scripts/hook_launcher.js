#!/usr/bin/env node
/**
 * Cross-platform launcher for Antigravity hooks.json and sidecar.json.
 * Resolves python3 / python / py -3 on Windows 11 (cmd.exe), macOS, and Linux.
 * In --hook mode, always emits "{}" on stdout and exits 0 so hooks never block Antigravity.
 */
'use strict';

const { spawnSync, spawn } = require('child_process');
const path = require('path');

const args = process.argv.slice(2);
const isHook = args.includes('--hook');
const scriptPath = path.resolve(__dirname, 'sync_usage.py');

function findPython() {
  const candidates =
    process.platform === 'win32'
      ? [
          ['py', ['-3']],
          ['python', []],
          ['python3', []],
        ]
      : [
          ['python3', []],
          ['python', []],
        ];

  for (const [cmd, prefix] of candidates) {
    try {
      const check = spawnSync(cmd, [...prefix, '--version'], {
        stdio: 'ignore',
        timeout: 3000,
      });
      if (check.status === 0) {
        return { cmd, prefix };
      }
    } catch (_) {
      // Try next candidate
    }
  }
  return null;
}

const py = findPython();
if (!py) {
  if (isHook) {
    process.stdout.write('{}\n');
    process.exit(0);
  }
  process.stderr.write('[error] Python 3 not found in PATH.\n');
  process.exit(1);
}

if (isHook) {
  try {
    // Drain stdin payload sent by Antigravity without inspecting prompt text
    spawnSync(py.cmd, [...py.prefix, scriptPath, ...args], {
      stdio: 'ignore',
      timeout: 15000,
    });
  } catch (_) {
    // Never break Antigravity execution loop
  }
  process.stdout.write('{}\n');
  process.exit(0);
}

const child = spawn(py.cmd, [...py.prefix, scriptPath, ...args], {
  stdio: 'inherit',
});
child.on('exit', (code) => {
  process.exit(code == null ? 0 : code);
});
