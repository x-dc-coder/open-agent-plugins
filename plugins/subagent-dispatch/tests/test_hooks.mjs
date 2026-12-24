/** End-to-end contract tests for generated Tier 1 adapters and the real Core. */
import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'subagent-tier1-'));
const workspace = path.join(tempRoot, 'workspace');
const work = path.join(workspace, '.work');
fs.mkdirSync(work, { recursive: true });
after(() => fs.rmSync(tempRoot, { recursive: true, force: true }));

const adapters = [
  { name: 'antigravity', kind: 'agy', file: 'hooks/adapters/antigravity.mjs' },
  { name: 'claude-code', kind: 'claude', file: 'hooks/adapters/claude-code.mjs' },
  { name: 'grok', kind: 'grok', file: 'hooks/adapters/grok.mjs' },
  { name: 'claude-or-grok', kind: 'dispatcher', file: 'hooks/adapters/claude-or-grok.mjs' },
];

function childEnv() {
  const env = { PATH: path.dirname(process.execPath), PYTHONUTF8: '1' };
  const systemKeys = new Set([
    'systemroot', 'windir', 'comspec', 'systemdrive', 'patext',
    'temp', 'tmp', 'tmpdir', 'home', 'userprofile', 'localappdata',
  ]);
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && systemKeys.has(key.toLowerCase())) env[key] = value;
  }
  return env;
}

function run(adapter, payload) {
  const result = spawnSync(process.execPath, [path.join(PLUGIN_ROOT, adapter.file)], {
    input: JSON.stringify(payload), encoding: 'utf8', timeout: 10000,
    env: childEnv(), windowsHide: true,
  });
  assert.equal(result.error, undefined, result.error?.message);
  return result;
}

function payload(adapter, event, extra = {}) {
  if (adapter.kind === 'agy') {
    return { hookEventName: event, cwd: workspace, workspacePaths: [workspace], ...extra };
  }
  return {
    hook_event_name: event, cwd: workspace,
    ...(adapter.kind === 'dispatcher' ? { harness: 'claude-code' } : {}),
    ...extra,
  };
}

function parse(result) {
  const text = result.stdout.trim();
  return text ? JSON.parse(text) : {};
}

function assertAllowed(adapter, result, event) {
  assert.equal(result.status, 0, result.stderr);
  if (adapter.kind === 'agy') {
    assert.deepEqual(parse(result), event === 'PreToolUse' ? { decision: 'allow' } : {});
  } else if (adapter.kind === 'claude' || adapter.kind === 'dispatcher') {
    assert.equal(result.stdout.trim(), '');
  } else if (adapter.kind === 'grok' && event !== 'PreToolUse') {
    assert.equal(result.stdout.trim(), '');
  } else {
    assert.equal(parse(result).decision, 'allow');
  }
}

test('generated hooks expose four events, matchers, timeout, and runtime contract', () => {
  const agy = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks.json'), 'utf8'));
  const claude = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/hooks.json'), 'utf8'));
  const runtime = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/runtime.json'), 'utf8'));
  assert.deepEqual(Object.keys(claude.hooks).sort(), ['PostToolUse', 'PreToolUse', 'SessionStart', 'Stop']);
  assert.deepEqual(Object.keys(agy).sort(), ['hooks-post-tool-use', 'hooks-pre-tool-use', 'hooks-session-start', 'hooks-stop']);
  assert.equal(runtime.cli.module, 'lib.cli');
  assert.equal(runtime.cli.subcommand, 'guard');
  assert.equal(runtime.timeout_ms, 1500);
  assert.deepEqual(runtime.cli.env, ['SUBAGENT_DISPATCH_WATCH_DIR']);
  for (const config of Object.values(claude.hooks)) {
    assert.ok(config[0].hooks[0].timeout >= 5);
  }
  for (const tool of ['Write', 'Edit', 'Bash', 'run_terminal_command', 'run_terminal_cmd']) {
    assert.match(claude.hooks.PreToolUse[0].matcher, new RegExp(tool));
  }
});

test('generated adapters keep their imports self-contained', () => {
  for (const relative of ['core/normalize.mjs', 'core/runner.mjs', 'adapters/antigravity.mjs', 'adapters/claude-code.mjs', 'adapters/claude-or-grok.mjs', 'adapters/grok.mjs']) {
    const generated = fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks', relative), 'utf8');
    for (const match of generated.matchAll(/from\s+['"]([^'"]+)['"]/g)) {
      assert.ok(match[1].startsWith('.') || match[1].startsWith('node:'));
    }
  }
});

for (const adapter of adapters) {
  const host = adapter.kind === 'dispatcher' ? 'claude' : adapter.kind;

  for (const event of ['SessionStart', 'Stop', 'PreToolUse']) {
    test(`${adapter.name} allows ${event}`, () => {
      const extra = event === 'PreToolUse'
        ? host === 'agy'
          ? { toolCall: { name: 'write_file', args: { TargetFile: path.join(workspace, 'note.md'), CodeContent: 'note' } } }
          : { tool_name: 'Write', tool_input: { file_path: path.join(workspace, 'note.md'), content: 'note' } }
        : {};
      assertAllowed(adapter, run(adapter, payload(adapter, event, extra)), event);
    });
  }

  test(`${adapter.name} denies direct overwrite of controlled handoff`, () => {
    const target = path.join(work, 'review.json');
    fs.writeFileSync(target, '{}', 'utf8');
    const extra = host === 'agy'
      ? { toolCall: { name: 'write_file', args: { TargetFile: target, CodeContent: '{}' } } }
      : { tool_name: 'Write', tool_input: { file_path: target, content: '{}' } };
    const result = run(adapter, payload(adapter, 'PreToolUse', extra));
    if (adapter.kind === 'claude' || adapter.kind === 'dispatcher') {
      assert.equal(result.status, 2);
      assert.match(result.stderr, /validate-handoff/);
    } else {
      assert.equal(result.status, 0, result.stderr);
      assert.equal(parse(result).decision, 'deny');
      assert.match(parse(result).reason, /validate-handoff/);
    }
  });

  test(`${adapter.name} reports invalid handoff after write`, () => {
    const target = path.join(work, 'review.json');
    fs.writeFileSync(target, '{"kind":"review_findings"}', 'utf8');
    const extra = host === 'agy'
      ? { toolCall: { name: 'write_file', args: { TargetFile: target, CodeContent: '{}' } } }
      : { tool_name: 'Write', tool_input: { file_path: target, content: '{}' } };
    const result = run(adapter, payload(adapter, 'PostToolUse', extra));
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') {
      assert.deepEqual(parse(result), {});
    } else {
      assert.match(result.stdout + result.stderr, /Schema|交接/);
    }
  });

  test(`${adapter.name} Stop audits active task`, () => {
    fs.writeFileSync(path.join(work, 'active.jsonl.status.json'), JSON.stringify({ exited: false, has_result: false }), 'utf8');
    fs.writeFileSync(path.join(work, 'active.jsonl'), '{"type":"system"}\n', 'utf8');
    const result = run(adapter, payload(adapter, 'Stop'));
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') {
      // Antigravity yields cleanly for reactive background-task wakeup instead of blocking Stop.
      assert.deepEqual(parse(result), {});
    } else {
      assert.match(result.stdout + result.stderr, /active=STARTING|活跃任务/);
    }
    fs.rmSync(path.join(work, 'active.jsonl.status.json'));
    fs.rmSync(path.join(work, 'active.jsonl'));
  });

  test(`${adapter.name} malformed JSON fails open`, () => {
    const result = spawnSync(process.execPath, [path.join(PLUGIN_ROOT, adapter.file)], {
      input: '{broken', encoding: 'utf8', timeout: 10000, env: childEnv(), windowsHide: true,
    });
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') {
      assert.deepEqual(parse(result), {});
    } else {
      assert.match(result.stdout + result.stderr, /Hook diagnostic/);
    }
  });
}
