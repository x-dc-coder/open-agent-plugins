#!/usr/bin/env node
/** Tier 1 generated adapters: config, normalization and Core policy integration. */
import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { UNIVERSAL_EVENTS, normalizeInput } from '../hooks/core/normalize.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'exp-tier1-'));
const plain = path.join(temp, 'plain');
const exp = path.join(temp, 'exp');
fs.mkdirSync(plain);
fs.mkdirSync(exp);
fs.writeFileSync(path.join(exp, '.exp-contract.yaml'), 'schema_version: 1\n');
const preregDir = path.join(exp, 'prereg', 'sft', 'v1');
fs.mkdirSync(preregDir, { recursive: true });
fs.writeFileSync(path.join(preregDir, 'prereg.json'), '{"schema_version":1,"exp_slug":"sft"}\n');
fs.writeFileSync(path.join(preregDir, 'prereg.frozen.json'), '{"schema_version":1,"prereg_sha256":"drift"}\n');
const plansDir = path.join(exp, 'sync', 'plans');
fs.mkdirSync(plansDir, { recursive: true });
fs.writeFileSync(path.join(plansDir, 'syncplan-test.json'), '{}\n');
const outputDir = path.join(exp, 'outputs', 'official', 'r1');
fs.mkdirSync(outputDir, { recursive: true });
fs.writeFileSync(path.join(outputDir, 'manifest.json'), '{"finalized":true,"files":[]}\n');
const archiveDir = path.join(exp, 'runs', 'archive');
fs.mkdirSync(archiveDir, { recursive: true });
fs.writeFileSync(path.join(archiveDir, 'index-000001.jsonl'), '{"run_id":"archived-run","status":"running","ts_utc":"2026-12-21T00:00:00Z"}\n');
after(() => fs.rmSync(temp, { recursive: true, force: true }));

const hosts = [
  { name: 'antigravity', file: 'antigravity.mjs', kind: 'json' },
  { name: 'claude-code', file: 'claude-code.mjs', kind: 'claude' },
  { name: 'claude-or-grok', file: 'claude-or-grok.mjs', kind: 'claude' },
  { name: 'grok', file: 'grok.mjs', kind: 'json' },
];
function env(extra = {}) {
  const result = { PATH: path.dirname(process.execPath) };
  for (const key of ['SystemRoot', 'ComSpec', 'PATHEXT', 'WINDIR', 'TEMP', 'TMP', 'HOME', 'USERPROFILE']) {
    if (process.env[key] !== undefined) result[key] = process.env[key];
  }
  return { ...result, ...extra };
}
function payload(host, event, options = {}) {
  const { tool, args = {}, cwd = exp, raw = {} } = options;
  if (host.name === 'antigravity') {
    return { hookEventName: event, cwd, workspacePaths: [cwd], ...(tool ? { toolCall: { name: tool, args } } : {}), ...raw };
  }
  return {
    hook_event_name: event, cwd, harness: host.name === 'grok' ? 'grok' : 'claude-code',
    ...(tool ? { tool_name: tool, tool_input: args } : {}), ...raw,
  };
}
function run(host, input) {
  const result = spawnSync(process.execPath, [path.join(ROOT, 'hooks', 'adapters', host.file)], {
    input: typeof input === 'string' ? input : JSON.stringify(input),
    encoding: 'utf8', env: env(), timeout: 15000, windowsHide: true,
  });
  assert.equal(result.error, undefined, result.error?.message);
  return result;
}
function output(result) {
  const text = result.stdout.trim();
  return text ? JSON.parse(text.split('\n').at(-1)) : {};
}
function message(result) {
  const value = output(result);
  return [value.reason, value.message, value.systemMessage,
    value.hookSpecificOutput?.additionalContext,
    value.injectSteps?.[0]?.systemMessage?.systemMessage].filter(Boolean).join(' ');
}
function assertDeny(host, result) {
  if (host.kind === 'claude') {
    assert.equal(result.status, 2, result.stderr);
    assert.ok(result.stderr.trim());
  } else {
    assert.equal(result.status, 0, result.stderr);
    assert.equal(output(result).decision, 'deny');
    assert.ok(message(result).trim());
  }
}

test('generated Tier 1 configs contain four events and shared adapters', () => {
  const agy = JSON.parse(fs.readFileSync(path.join(ROOT, 'hooks.json'), 'utf8'));
  const claude = JSON.parse(fs.readFileSync(path.join(ROOT, 'hooks', 'hooks.json'), 'utf8'));
  const runtime = JSON.parse(fs.readFileSync(path.join(ROOT, 'hooks', 'runtime.json'), 'utf8'));
  assert.deepEqual(Object.keys(agy).sort(), ['hooks-post-tool-use', 'hooks-pre-tool-use', 'hooks-session-start', 'hooks-stop']);
  assert.deepEqual(Object.keys(claude.hooks).sort(), [...UNIVERSAL_EVENTS].sort());
  assert.equal(runtime.cli.module, 'lib.exp_contract.hook_guard');
  assert.equal(runtime.cli.subcommand, 'guard');
  assert.equal(runtime.timeout_ms, 1500);
  assert.ok(JSON.stringify(agy).includes('antigravity.mjs'));
  assert.ok(JSON.stringify(claude).includes('claude-or-grok.mjs'));
  assert.match(claude.hooks.PreToolUse[0].matcher, /\bapply_patch\b/);
  assert.match(claude.hooks.PostToolUse[0].matcher, /\bapply_patch\b/);
  for (const host of hosts) assert.ok(fs.existsSync(path.join(ROOT, 'hooks', 'adapters', host.file)));
  assert.ok(!fs.existsSync(path.join(ROOT, 'harnesses')));
});

test('platform normalization preserves schema and canonical tool names', () => {
  const value = normalizeInput({ hook_event_name: 'PreToolUse', tool_name: 'Write', tool_input: { file_path: 'notes.txt' }, cwd: plain });
  assert.equal(value.schema_version, 1);
  assert.equal(value.tool_name, 'write_file');
  assert.equal(value.file_path, 'notes.txt');
  assert.equal(normalizeInput({ hookEventName: 'Unknown' }), null);
});

for (const host of hosts) {
  test(`${host.name}: plain workspace allows all four events`, () => {
    for (const event of UNIVERSAL_EVENTS) {
      const result = run(host, payload(host, event, { cwd: plain }));
      assert.equal(result.status, 0, result.stderr);
      if (host.kind === 'claude') assert.equal(result.stdout.trim(), '');
    }
  });
  test(`${host.name}: experiment SessionStart and Stop inject diagnostics`, () => {
    const start = run(host, payload(host, 'SessionStart'));
    assert.equal(start.status, 0, start.stderr);
    assert.match(message(start), /exp-contract/);
    const stop = run(host, payload(host, 'Stop'));
    assert.equal(stop.status, 0, stop.stderr);
    assert.match(message(stop), /archived-run|漂移/);
    assert.doesNotMatch(message(stop), /approval|审批/);
  });
  test(`${host.name}: plain workspace allows SwanLab command strings`, () => {
    for (const command of ['swanlab sync ./swanlog', 'swanlab-sync', 'exp-contract sync push']) {
      const result = run(host, payload(host, 'PreToolUse', {
        cwd: plain, tool: host.name === 'antigravity' ? 'run_command' : 'Bash', args: { command },
      }));
      assert.equal(result.status, 0, result.stderr);
    }
  });
  test(`${host.name}: official read and contract sync commands are allowed`, () => {
    for (const command of [
      'exp-contract sync push', 'swanlab ping', 'swanlab verify',
      'swanlab api run summary user/proj/r1',
      'swanlab api run metrics user/proj/r1 --keys loss --save outputs/official/r1/metrics.json',
    ]) {
      const result = run(host, payload(host, 'PreToolUse', {
        tool: host.name === 'antigravity' ? 'run_command' : 'Bash', args: { command },
      }));
      assert.equal(result.status, 0, `${command}: ${result.stderr}`);
      if (host.kind !== 'claude') assert.notEqual(output(result).decision, 'deny');
    }
  });
  test(`${host.name}: bare sync and untracked saves are denied`, () => {
    for (const command of [
      'swanlab sync ./swanlog',
      'swanlab api run metrics user/proj/r1 --keys loss --save',
      'swanlab api run metrics user/proj/r1 --keys loss --save root_dump.json',
    ]) {
      assertDeny(host, run(host, payload(host, 'PreToolUse', {
        tool: host.name === 'antigravity' ? 'run_command' : 'Bash', args: { command },
      })));
    }
  });
  test(`${host.name}: protected contract writes are denied`, () => {
    for (const file_path of ['canonical/CANONICAL.json', 'runs/index.jsonl',
      'prereg/sft/v1/prereg.frozen.json', 'sync/receipts.jsonl',
      'outputs/official/r1/manifest.json']) {
      assertDeny(host, run(host, payload(host, 'PreToolUse', {
        tool: host.name === 'antigravity' ? 'write_file' : 'Write', args: { file_path, content: '{}' },
      })));
    }
    assertDeny(host, run(host, payload(host, 'PreToolUse', { tool: host.name === 'antigravity' ? 'run_command' : 'Bash', args: { command: 'echo {} > runs/index.jsonl' } })));
  });
  test(`${host.name}: apply_patch target extraction reaches Core`, () => {
    const args = { patch: '*** Begin Patch\n*** Add File: canonical/CANONICAL.json\n+{}\n*** End Patch' };
    assertDeny(host, run(host, payload(host, 'PreToolUse', { tool: 'apply_patch', args })));
  });
  test(`${host.name}: PostToolUse reports frozen hash drift`, () => {
    const tool = host.name === 'antigravity' ? 'write_file' : 'Write';
    const result = run(host, payload(host, 'PostToolUse', { tool, args: { file_path: path.join(preregDir, 'prereg.frozen.json') } }));
    assert.equal(result.status, 0, result.stderr);
    if (host.name !== 'antigravity') assert.match(message(result), /drift|漂移/);
  });
  test(`${host.name}: malformed JSON fails open with diagnostic`, () => {
    const result = run(host, '{"hook_event_name":"SessionStart", broken');
    assert.equal(result.status, 0, result.stderr);
    assert.match(message(result), /Hook diagnostic/);
  });
}
