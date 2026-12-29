'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const LAUNCHER = path.resolve(__dirname, '..', 'scripts', 'hook_launcher.js');

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'ai-usage-sync-hook-'));
}

test('isThrottled respects state.json, config.json, and APPDATA fallback', () => {
  const { isThrottled } = require(LAUNCHER);
  assert.equal(typeof isThrottled, 'function');

  const tmp = makeTempDir();
  try {
    const homeDir = path.join(tmp, 'home');
    const appDataDir = path.join(tmp, 'appdata');
    const stateDir = path.join(homeDir, '.config', 'ai-usage-tracker');
    const appCfgDir = path.join(appDataDir, 'ai-usage-tracker');
    fs.mkdirSync(stateDir, { recursive: true });
    fs.mkdirSync(appCfgDir, { recursive: true });

    const nowMs = 1_700_000_000_000;
    const tenMinAgoSec = nowMs / 1000 - 600;
    fs.writeFileSync(
      path.join(stateDir, 'state.json'),
      JSON.stringify({ last_sync_ts: tenMinAgoSec }),
      'utf8'
    );

    // Default interval is 60 min -> 10 min ago is throttled
    assert.equal(isThrottled(homeDir, appDataDir, nowMs), true);

    // APPDATA config sets interval_minutes to 5 -> 10 min ago is due
    fs.writeFileSync(
      path.join(appCfgDir, 'config.json'),
      JSON.stringify({ interval_minutes: 5 }),
      'utf8'
    );
    assert.equal(isThrottled(homeDir, appDataDir, nowMs), false);

    // No state.json -> not throttled
    fs.unlinkSync(path.join(stateDir, 'state.json'));
    assert.equal(isThrottled(homeDir, appDataDir, nowMs), false);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('hook throttled exits fast with {} even when PATH is empty', () => {
  const tmp = makeTempDir();
  try {
    const homeDir = path.join(tmp, 'home');
    const stateDir = path.join(homeDir, '.config', 'ai-usage-tracker');
    fs.mkdirSync(stateDir, { recursive: true });
    fs.writeFileSync(
      path.join(stateDir, 'state.json'),
      JSON.stringify({ last_sync_ts: Date.now() / 1000 }),
      'utf8'
    );

    const start = Date.now();
    const res = spawnSync(process.execPath, [LAUNCHER, '--hook'], {
      env: { HOME: homeDir, USERPROFILE: homeDir, PATH: '' },
      encoding: 'utf8',
      timeout: 3000,
    });
    const elapsed = Date.now() - start;

    assert.equal(res.status, 0);
    assert.equal(res.stdout.trim(), '{}');
    assert.ok(elapsed < 1000, `expected < 1000ms, got ${elapsed}ms`);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test('hook with missing python still emits {} and exits 0', () => {
  const tmp = makeTempDir();
  try {
    const homeDir = path.join(tmp, 'home');
    fs.mkdirSync(homeDir, { recursive: true });

    const res = spawnSync(process.execPath, [LAUNCHER, '--hook'], {
      env: { HOME: homeDir, USERPROFILE: homeDir, PATH: '' },
      encoding: 'utf8',
      timeout: 3000,
    });

    assert.equal(res.status, 0);
    assert.equal(res.stdout.trim(), '{}');
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});
