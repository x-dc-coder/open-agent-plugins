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
const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dev-quality-tier1-'));
const workspace = path.join(tempRoot, 'workspace');
fs.mkdirSync(workspace, { recursive: true });
after(() => fs.rmSync(tempRoot, { recursive: true, force: true }));

const adapters = [
  { name: 'antigravity', kind: 'agy', file: 'hooks/adapters/antigravity.mjs' },
  { name: 'claude-code', kind: 'claude', file: 'hooks/adapters/claude-code.mjs' },
  { name: 'grok', kind: 'grok', file: 'hooks/adapters/grok.mjs' },
  { name: 'claude-or-grok', kind: 'dispatcher', file: 'hooks/adapters/claude-or-grok.mjs' },
];

function childEnv(extra = {}) {
  const env = { PATH: path.dirname(process.execPath), PYTHONUTF8: '1' };
  const systemKeys = new Set([
    'systemroot', 'windir', 'comspec', 'systemdrive', 'patext',
    'temp', 'tmp', 'tmpdir', 'home', 'userprofile', 'localappdata',
  ]);
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined && systemKeys.has(key.toLowerCase())) env[key] = value;
  }
  return { ...env, ...extra };
}

function run(adapter, payload, options = {}) {
  const result = spawnSync(process.execPath, [path.join(PLUGIN_ROOT, adapter.file)], {
    input: options.raw ?? JSON.stringify(payload), encoding: 'utf8', timeout: 10000,
    env: childEnv(options.env), windowsHide: true,
  });
  assert.equal(result.error, undefined, result.error?.message);
  return result;
}

function payload(adapter, event, extra = {}) {
  return adapter.kind === 'agy'
    ? { hookEventName: event, cwd: workspace, workspacePaths: [workspace], ...extra }
    : { hook_event_name: event, cwd: workspace,
      ...(adapter.kind === 'dispatcher' ? { harness: 'claude-code' } : {}), ...extra };
}

function writePayload(adapter, target, content) {
  fs.writeFileSync(target, content, 'utf8');
  return adapter.kind === 'agy'
    ? { toolCall: { name: 'write_file', args: { TargetFile: target, CodeContent: content } } }
    : { tool_name: 'Write', tool_input: { file_path: target, content } };
}

function parse(result) {
  const text = result.stdout.trim();
  return text ? JSON.parse(text) : {};
}

function assertSilent(adapter, result, event) {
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

test('generated hooks expose four events, safe matchers, timeout, and runtime contract', () => {
  const agy = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks.json'), 'utf8'));
  const claude = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/hooks.json'), 'utf8'));
  const runtime = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/runtime.json'), 'utf8'));
  assert.deepEqual(Object.keys(claude.hooks).sort(), ['PostToolUse', 'PreToolUse', 'SessionStart', 'Stop']);
  assert.deepEqual(Object.keys(agy).sort(), ['hooks-post-tool-use', 'hooks-pre-tool-use', 'hooks-session-start', 'hooks-stop']);
  assert.equal(runtime.cli.module, 'lib.cli');
  assert.equal(runtime.cli.subcommand, 'guard');
  assert.equal(runtime.timeout_ms, 1500);
  assert.deepEqual(runtime.cli.env, ['DEV_QUALITY_VERIFY_REMINDER']);
  for (const config of Object.values(claude.hooks)) assert.ok(config[0].hooks[0].timeout >= 5);
  for (const event of ['PreToolUse', 'PostToolUse']) {
    const matcher = claude.hooks[event][0].matcher;
    assert.match(matcher, /Write/);
    assert.match(matcher, /Edit/);
    assert.doesNotMatch(matcher, /Bash|run_terminal/);
  }
});

test('generated adapters keep imports self-contained', () => {
  for (const relative of ['core/normalize.mjs', 'core/runner.mjs', 'adapters/antigravity.mjs', 'adapters/claude-code.mjs', 'adapters/claude-or-grok.mjs', 'adapters/grok.mjs']) {
    const generated = fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks', relative), 'utf8');
    for (const match of generated.matchAll(/from\s+['"]([^'"]+)['"]/g)) {
      assert.ok(match[1].startsWith('.') || match[1].startsWith('node:'));
    }
  }
});

for (const adapter of adapters) {
  for (const event of ['SessionStart', 'PreToolUse', 'PostToolUse', 'Stop']) {
    test(`${adapter.name} allows ordinary ${event}`, () => {
      const target = path.join(workspace, 'note.md');
      const extra = ['PreToolUse', 'PostToolUse'].includes(event) ? writePayload(adapter, target, 'note') : {};
      assertSilent(adapter, run(adapter, payload(adapter, event, extra)), event);
    });
  }

  test(`${adapter.name} reports P0 test quality after write`, () => {
    const target = path.join(workspace, 'test_bad.py');
    const content = 'import os\ndef test_bad():\n env = os.environ.copy()\n';
    const result = run(adapter, payload(adapter, 'PostToolUse', writePayload(adapter, target, content)));
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') {
      assert.deepEqual(parse(result), {});
    } else {
      assert.match(result.stdout, /TEST_QUALITY_WARNING|测试质量/);
    }
  });

  test(`${adapter.name} Stop reminder is opt-in`, () => {
    assertSilent(adapter, run(adapter, payload(adapter, 'Stop')), 'Stop');
    const result = run(adapter, payload(adapter, 'Stop'), { env: { DEV_QUALITY_VERIFY_REMINDER: '1' } });
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') assert.equal(parse(result).decision, 'continue');
    else assert.match(result.stdout, /真实测试|核对结果|VERIFY_BEFORE_COMPLETION_REMINDER/);
  });

  test(`${adapter.name} malformed JSON fails open`, () => {
    const result = run(adapter, null, { raw: '{broken' });
    assert.equal(result.status, 0, result.stderr);
    if (adapter.kind === 'agy') assert.deepEqual(parse(result), {});
    else assert.match(result.stdout, /Hook diagnostic/);
  });
}
