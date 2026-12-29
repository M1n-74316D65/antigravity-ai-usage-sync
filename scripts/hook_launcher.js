#!/usr/bin/env node
/**
 * Cross-platform launcher for Antigravity hooks.json and sidecar.json.
 * Resolves python3 / python / py -3 on Windows 11, macOS, and Linux.
 * In --hook mode, checks throttle directly in Node and spawns Python detached
 * (windowless on Windows) so hooks never block Antigravity. Always emits "{}"
 * on stdout and exits 0 in --hook mode.
 */
'use strict';

const { spawnSync, spawn } = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_INTERVAL_MINUTES = 60;
const MIN_INTERVAL_MINUTES = 5;
const scriptPath = path.resolve(__dirname, 'sync_usage.py');

function readJsonSafe(filePath) {
  try {
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
  } catch (_) {
    return null;
  }
}

function getIntervalMinutes(homeDir, appDataDir) {
  const candidates = [];
  if (homeDir) {
    candidates.push(path.join(homeDir, '.config', 'ai-usage-tracker', 'config.json'));
  }
  if (appDataDir) {
    candidates.push(path.join(appDataDir, 'ai-usage-tracker', 'config.json'));
  }
  for (const cfgPath of candidates) {
    const cfg = readJsonSafe(cfgPath);
    if (cfg && cfg.interval_minutes !== undefined) {
      const n = Number(cfg.interval_minutes);
      if (Number.isFinite(n)) {
        return Math.max(MIN_INTERVAL_MINUTES, Math.floor(n));
      }
    }
  }
  return DEFAULT_INTERVAL_MINUTES;
}

function isThrottled(homeDir, appDataDir, nowMs = Date.now()) {
  if (!homeDir) {
    return false;
  }
  const statePath = path.join(homeDir, '.config', 'ai-usage-tracker', 'state.json');
  const state = readJsonSafe(statePath);
  if (!state) {
    return false;
  }
  const lastSyncSec = Number(state.last_sync_ts);
  if (!Number.isFinite(lastSyncSec) || lastSyncSec <= 0) {
    return false;
  }
  const intervalMinutes = getIntervalMinutes(homeDir, appDataDir);
  return nowMs / 1000 - lastSyncSec < intervalMinutes * 60;
}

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
        windowsHide: true,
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

function main() {
  const args = process.argv.slice(2);
  const isHook = args.includes('--hook');

  if (isHook) {
    const homeDir = process.env.HOME || process.env.USERPROFILE || os.homedir();
    const appDataDir = process.env.APPDATA || '';
    if (isThrottled(homeDir, appDataDir)) {
      process.stdout.write('{}\n');
      process.exit(0);
    }

    const py = findPython();
    if (py) {
      try {
        const child = spawn(py.cmd, [...py.prefix, scriptPath, ...args], {
          detached: true,
          stdio: 'ignore',
          windowsHide: true,
        });
        child.on('error', () => {
          // Never break Antigravity execution loop
        });
        child.unref();
      } catch (_) {
        // Never break Antigravity execution loop
      }
    }
    process.stdout.write('{}\n');
    process.exit(0);
  }

  const py = findPython();
  if (!py) {
    process.stderr.write('[error] Python 3 not found in PATH.\n');
    process.exit(1);
  }

  const child = spawn(py.cmd, [...py.prefix, scriptPath, ...args], {
    stdio: 'inherit',
    windowsHide: true,
  });
  child.on('exit', (code) => {
    process.exit(code == null ? 0 : code);
  });
}

if (require.main === module) {
  main();
}

module.exports = { isThrottled, findPython };
