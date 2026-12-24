/** End-to-end tests for generated Tier 1 hooks and the real Python Core guard. */

import { test, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { UNIVERSAL_EVENTS, normalizeInput } from '../hooks/core/normalize.mjs';
import { detectHost } from '../hooks/adapters/claude-or-grok.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = path.resolve(__dirname, '..');
const EVENTS = [...UNIVERSAL_EVENTS];
const ADAPTERS = [
  { name: 'antigravity', kind: 'agy', file: path.join(PLUGIN_ROOT, 'hooks/adapters/antigravity.mjs') },
  { name: 'claude-code', kind: 'claude', file: path.join(PLUGIN_ROOT, 'hooks/adapters/claude-code.mjs') },
  { name: 'grok', kind: 'grok', file: path.join(PLUGIN_ROOT, 'hooks/adapters/grok.mjs') },
  { name: 'claude-or-grok', kind: 'dispatcher', file: path.join(PLUGIN_ROOT, 'hooks/adapters/claude-or-grok.mjs') },
];

const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'diagram-tier1-hooks-'));
const workspace = path.join(tempRoot, 'workspace');
const fixturesDir = path.join(tempRoot, 'fixtures');
const fakeBinsDir = path.join(tempRoot, 'fake-bins');
const emptyBinsDir = path.join(tempRoot, 'empty-bins');
for (const directory of [workspace, fixturesDir, fakeBinsDir, emptyBinsDir]) {
  fs.mkdirSync(directory, { recursive: true });
}

const fixtures = {
  validMmd: path.join(fixturesDir, 'valid.mmd'),
  brokenMmd: path.join(fixturesDir, 'broken.mmd'),
  validPuml: path.join(fixturesDir, 'valid.puml'),
  brokenPuml: path.join(fixturesDir, 'broken.puml'),
  validD2: path.join(fixturesDir, 'valid.d2'),
  brokenD2: path.join(fixturesDir, 'broken.d2'),
};
fs.writeFileSync(fixtures.validMmd, 'flowchart TD\n  A[Start] --> B[End]\n', 'utf8');
fs.writeFileSync(fixtures.brokenMmd, 'this is not a Mermaid header\n', 'utf8');
fs.writeFileSync(fixtures.validPuml, '@startuml\nAlice -> Bob: hello\n@enduml\n', 'utf8');
fs.writeFileSync(fixtures.brokenPuml, '@startuml\nAlice -> Bob: hello\n', 'utf8');
fs.writeFileSync(fixtures.validD2, 'direction: right\nalice -> bob: hello\n', 'utf8');
fs.writeFileSync(fixtures.brokenD2, 'group: {\n  alice -> bob\n', 'utf8');

for (const command of ['uv', 'mmdc']) {
  if (process.platform === 'win32') {
    fs.writeFileSync(path.join(fakeBinsDir, `${command}.cmd`), `@echo off\r\necho ${command} 0.0.0\r\nexit /b 0\r\n`, 'utf8');
  } else {
    const target = path.join(fakeBinsDir, command);
    fs.writeFileSync(target, `#!/bin/sh\necho ${command} 0.0.0\nexit 0\n`, 'utf8');
    fs.chmodSync(target, 0o755);
  }
}

after(() => fs.rmSync(tempRoot, { recursive: true, force: true }));

function findPythonDirectory() {
  const candidates = process.platform === 'win32' ? ['python.exe', 'python3.exe'] : ['python3', 'python'];
  for (const directory of (process.env.PATH ?? '').split(path.delimiter)) {
    if (!directory) continue;
    for (const candidate of candidates) {
      const executable = path.join(directory.replace(/^"|"$/g, ''), candidate);
      try {
        if (fs.statSync(executable).isFile()) return path.dirname(executable);
      } catch {
        // Keep searching the explicitly discovered interpreter directories.
      }
    }
  }
  throw new Error('Python interpreter was not found for isolated hook tests.');
}

const pythonDirectory = findPythonDirectory();
const nodeDirectory = path.dirname(process.execPath);

function makeMinimalEnv(binDir, extra = {}) {
  const env = { ...extra };
  // Only test-controlled bins plus the directories needed to launch Node and Python.
  env.PATH = [binDir, nodeDirectory, pythonDirectory].filter(Boolean).join(path.delimiter);
  for (const key of [
    'SystemRoot', 'SYSTEMDRIVE', 'ComSpec', 'PATHEXT', 'windir',
    'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR',
  ]) {
    if (process.env[key] !== undefined) env[key] = process.env[key];
  }
  return env;
}

function runAdapter(adapter, input, env = null) {
  const result = spawnSync(process.execPath, [adapter.file], {
    input: typeof input === 'string' ? input : JSON.stringify(input),
    encoding: 'utf8',
    env: env ?? makeMinimalEnv(emptyBinsDir),
    timeout: 15000,
    windowsHide: true,
  });
  assert.equal(result.error, undefined, `${adapter.name} failed to spawn: ${result.error?.message}`);
  return result;
}

function parseJson(adapter, stdout) {
  const trimmed = stdout.trim();
  assert.notEqual(trimmed, '', `${adapter.name} expected JSON output`);
  assert.equal(trimmed.split('\n').length, 1, `${adapter.name} stdout must contain one JSON object`);
  return JSON.parse(trimmed);
}

function assertAllow(adapter, result, event = null) {
  const kind = adapter.kind === 'dispatcher' ? 'claude' : adapter.kind;
  assert.equal(result.status, 0, `${adapter.name} allow exit: ${result.stderr}`);
  if (kind === 'agy') {
    assert.deepEqual(parseJson(adapter, result.stdout), event === 'PreToolUse' ? { decision: 'allow' } : {});
  } else if (kind === 'claude') {
    assert.equal(result.stdout.trim(), '');
    assert.equal(result.stderr.trim(), '');
  } else if (event === 'PreToolUse') {
    assert.deepEqual(parseJson(adapter, result.stdout), { decision: 'allow' });
  } else {
    // SessionStart, PostToolUse and Stop allow paths are silent for Grok.
    assert.equal(result.stdout.trim(), '', `${adapter.name} ${event} allow must not emit stdout`);
    assert.equal(result.stderr.trim(), '');
  }
}

function assertDeny(adapter, result, expected) {
  const kind = adapter.kind === 'dispatcher' ? 'claude' : adapter.kind;
  if (kind === 'claude') {
    assert.equal(result.status, 2);
    assert.equal(result.stdout.trim(), '');
    assert.match(result.stderr, expected);
    return;
  }
  assert.equal(result.status, 0, `${adapter.name} deny exit: ${result.stderr}`);
  const parsed = parseJson(adapter, result.stdout);
  assert.equal(parsed.decision, 'deny');
  assert.equal(Object.hasOwn(parsed, 'hookSpecificOutput'), false, 'deny must not attach additionalContext');
  const reason = parsed.reason;
  assert.equal(typeof reason, 'string');
  assert.match(reason, expected);
}

function assertContinue(adapter, result, expected, event) {
  const kind = adapter.kind === 'dispatcher' ? 'claude' : adapter.kind;
  assert.equal(result.status, 0, `${adapter.name} continue exit: ${result.stderr}`);
  const parsed = parseJson(adapter, result.stdout);
  if (kind === 'agy') {
    if (event === 'SessionStart') {
      assert.deepEqual(Object.keys(parsed), ['injectSteps']);
      assert.match(parsed.injectSteps[0].systemMessage.systemMessage, expected);
    } else if (event === 'PreToolUse') {
      assert.deepEqual(parsed, { decision: 'allow' });
    } else {
      assert.equal(parsed.decision, 'continue');
      assert.match(parsed.reason, expected);
    }
    return;
  }
  if (kind === 'claude') {
    assert.deepEqual(Object.keys(parsed), ['hookSpecificOutput']);
    assert.equal(parsed.hookSpecificOutput.hookEventName, event);
    assert.match(parsed.hookSpecificOutput.additionalContext, expected);
    return;
  }
  if (event === 'SessionStart') {
    assert.deepEqual(Object.keys(parsed), ['systemMessage']);
    assert.match(parsed.systemMessage, expected);
    return;
  }
  if (event === 'PreToolUse') {
    assert.equal(parsed.decision, 'allow');
    assert.deepEqual(Object.keys(parsed.hookSpecificOutput).sort(), ['additionalContext', 'hookEventName']);
    assert.equal(parsed.hookSpecificOutput.hookEventName, event);
    assert.match(parsed.hookSpecificOutput.additionalContext, expected);
    return;
  }
  // PostToolUse and Stop continue through hookSpecificOutput without decision: "allow".
  assert.equal(Object.hasOwn(parsed, 'decision'), false);
  assert.deepEqual(Object.keys(parsed), ['hookSpecificOutput']);
  assert.equal(parsed.hookSpecificOutput.hookEventName, event);
  assert.match(parsed.hookSpecificOutput.additionalContext, expected);
}

function makePayload(kind, event, config = {}) {
  const { toolName, toolArgs = {}, filePath, content, cwd = workspace, flags = {} } = config;
  if (kind === 'agy') {
    const payload = { hookEventName: event, cwd, workspacePaths: [cwd], conversationId: 'test-conversation' };
    if (toolName) {
      payload.toolCall = { id: 'toolu_test', name: toolName, args: {} };
      if (filePath) payload.toolCall.args.TargetFile = filePath;
      if (content !== undefined) payload.toolCall.args.CodeContent = content;
      Object.assign(payload.toolCall.args, toolArgs);
    }
    return { ...payload, ...flags };
  }
  const payload = { hook_event_name: event, cwd, session_id: 'test-session' };
  if (toolName) {
    payload.tool_name = toolName;
    payload.tool_input = {};
    if (filePath) payload.tool_input.file_path = filePath;
    if (content !== undefined) payload.tool_input.content = content;
    Object.assign(payload.tool_input, toolArgs);
  }
  return { ...payload, ...flags };
}

function malformedInput(kind, event) {
  const eventKey = kind === 'agy' ? 'hookEventName' : 'hook_event_name';
  return `{"${eventKey}":"${event}", "broken": [1, 2`;
}

function runtimeSecret() {
  return ['s', 'k', '-', 'test', '1234567890', 'abcdef'].join('');
}

function runtimePersonalPath() {
  return ['', 'ho' + 'me', 'someone', 'notes.txt'].join('/');
}

function runtimeWslPath() {
  return ['', '', 'wsl.localhost', 'Ubuntu', 'project', 'notes.txt'].join('/');
}

function assertHostTimeoutBuffer(config) {
  const hooks = config.PreToolUse[0].hooks;
  assert.ok(hooks.length > 0);
  for (const hook of hooks) {
    assert.ok(Number.isFinite(hook.timeout) && hook.timeout >= 5, `outer timeout must be >= 5s: ${hook.timeout}`);
  }
}

function adapterHost(adapter) {
  if (adapter.kind === 'dispatcher') return 'claude-code';
  return adapter.kind === 'agy' ? 'antigravity' : adapter.kind;
}

// Byte-for-byte drift is gated by scripts/plugin-catalog.py --check;
// this suite verifies the generated hosts' runtime contracts instead.
test('generated Tier 1 configs expose only four universal events', () => {
  const agy = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks.json'), 'utf8'));
  const claude = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/hooks.json'), 'utf8'));
  const runtime = JSON.parse(fs.readFileSync(path.join(PLUGIN_ROOT, 'hooks/runtime.json'), 'utf8'));
  assert.deepEqual(Object.keys(agy).sort(), [
    'hooks-post-tool-use', 'hooks-pre-tool-use', 'hooks-session-start', 'hooks-stop',
  ]);
  assert.deepEqual(Object.keys(claude), ['hooks']);
  assert.deepEqual(Object.keys(claude.hooks).sort(), [...EVENTS].sort());
  const agyTools = new Set(agy['hooks-pre-tool-use'].PreToolUse[0].matcher.split('|'));
  for (const tool of ['write_file', 'edit_file', 'run_command']) {
    assert.ok(agyTools.has(tool), `antigravity matcher must include ${tool}`);
  }
  const claudeTools = new Set(claude.hooks.PostToolUse[0].matcher.split('|'));
  for (const tool of ['Write', 'write', 'Edit', 'Bash', 'run_terminal_command', 'run_terminal_cmd']) {
    assert.ok(claudeTools.has(tool), `claude matcher must include ${tool}`);
  }
  assertHostTimeoutBuffer(agy['hooks-pre-tool-use']);
  assertHostTimeoutBuffer(claude.hooks);
  assert.match(JSON.stringify(agy), /hooks\/adapters\/antigravity\.mjs/);
  assert.match(JSON.stringify(claude), /hooks\/adapters\/claude-or-grok\.mjs/);
  assert.deepEqual(runtime.events, EVENTS);
  assert.equal(runtime.cli.module, 'lib.cli');
  assert.equal(runtime.cli.subcommand, 'guard');
  assert.equal(runtime.timeout_ms, 1500);
});

test('normalization preserves schema and maps host tool aliases', () => {
  const normalized = normalizeInput({
    hook_event_name: 'PreToolUse',
    tool_name: 'Write',
    tool_input: { file_path: 'skills-output/drawing/example.mmd' },
    cwd: workspace,
  });
  assert.deepEqual(normalized, {
    schema_version: 1,
    event: 'PreToolUse',
    harness: 'claude-code',
    tool_name: 'write_file',
    tool_args: { file_path: 'skills-output/drawing/example.mmd' },
    file_path: 'skills-output/drawing/example.mmd',
    workspace_root: workspace,
    session_id: '',
    doc_target: 'skills-output/drawing/example.mmd',
  });
  for (const event of ['PreInvocation', 'PostInvocation', 'PreCompact', 'SubagentStop']) {
    assert.equal(normalizeInput({ hookEventName: event }), null);
  }
});

test('claude-or-grok detects explicit and environment host identity', () => {
  assert.equal(detectHost('{"harness":"grok"}', {}), 'grok');
  assert.equal(detectHost('{"harness":"claude-code"}', {}), 'claude-code');
  assert.equal(detectHost('{}', { GROK_SESSION_ID: 'session' }), 'grok');
  assert.equal(detectHost('{}', { CLAUDE_CODE_SESSION: 'session' }), 'claude-code');
  assert.equal(detectHost('{broken', { GROK_CLI: '1' }), 'grok');
});

for (const adapter of ADAPTERS) {
  const host = adapterHost(adapter);

  test(`${adapter.name} SessionStart invokes real Core and allows complete environment`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'SessionStart');
    const result = runAdapter(adapter, payload, makeMinimalEnv(fakeBinsDir));
    assertAllow(adapter, result, 'SessionStart');
  });

  test(`${adapter.name} SessionStart injects missing dependency context`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'SessionStart');
    const result = runAdapter(adapter, payload, makeMinimalEnv(emptyBinsDir));
    assertContinue(adapter, result, /uv/, 'SessionStart');
  });

  test(`${adapter.name} PreToolUse allows safe diagram output`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'skills-output/drawing/20261215/diagram-sequence/example.mmd',
      content: 'flowchart TD\n A --> B\n',
    });
    assertAllow(adapter, runAdapter(adapter, payload), 'PreToolUse');
  });

  test(`${adapter.name} PreToolUse allows explicit output and ordinary logo`, () => {
    for (const config of [
      { filePath: 'custom/example.mmd', toolArgs: { safe_path: 'custom/example.mmd' } },
      { filePath: 'docs/assets/logo.png' },
    ]) {
      const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write', ...config,
      });
      assertAllow(adapter, runAdapter(adapter, payload), 'PreToolUse');
    }
  });

  test(`${adapter.name} PreToolUse denies unsafe diagram output`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'diagrams/example.mmd',
      content: 'flowchart TD\n A --> B\n',
    });
    assertDeny(adapter, runAdapter(adapter, payload), /skills-output\/drawing/);
  });

  test(`${adapter.name} PreToolUse denies plaintext secrets without leaking values`, () => {
    const sensitiveValue = runtimeSecret();
    const tokenKeyword = ['to', 'ken'].join('');
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'skills-output/drawing/example.mmd',
      content: `${tokenKeyword} = "${sensitiveValue}"\nflowchart TD\n A --> B\n`,
    });
    const result = runAdapter(adapter, payload);
    assertDeny(adapter, result, /密钥|Token|secret/i);
    assert.equal(result.stdout.includes(sensitiveValue), false);
    assert.equal(result.stderr.includes(sensitiveValue), false);
  });

  test(`${adapter.name} PreToolUse scopes personal path checks to plugin and diagram targets`, () => {
    const home = os.homedir();
    const ordinaryPayload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: path.join(home, 'ArtifactDir', 'task.md'),
      content: `任务记录：${runtimePersonalPath()}\n`,
    });
    assertAllow(adapter, runAdapter(adapter, ordinaryPayload), 'PreToolUse');

    const workspace = path.join(home, 'business-workspace');
    const diagramPayload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: path.join(workspace, 'skills-output', 'drawing', '20261219-120000', 'diagram-sequence', 'a.mmd'),
      cwd: workspace,
      content: 'sequenceDiagram\nA->>B: hello\n',
    });
    assertAllow(adapter, runAdapter(adapter, diagramPayload), 'PreToolUse');
  });

  test(`${adapter.name} PreToolUse denies personal paths`, () => {
    for (const personalPath of [runtimePersonalPath(), runtimeWslPath()]) {
      const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
        filePath: 'skills-output/drawing/example.mmd',
        content: `notes from ${personalPath}\nflowchart TD\n A --> B\n`,
      });
      assertDeny(adapter, runAdapter(adapter, payload), /路径|path/i);
    }
  });

  test(`${adapter.name} PreToolUse denies personal paths in plugin source`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: path.join(PLUGIN_ROOT, 'lib', 'example.py'),
      content: `notes from ${runtimePersonalPath()}\n`,
    });
    assertDeny(adapter, runAdapter(adapter, payload), /路径|path/i);
  });

  test(`${adapter.name} PostToolUse validates real diagram files`, () => {
    for (const filePath of [fixtures.validMmd, fixtures.validPuml, fixtures.validD2]) {
      const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PostToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write', filePath,
      });
      assertAllow(adapter, runAdapter(adapter, payload), 'PostToolUse');
    }
  });

  test(`${adapter.name} PostToolUse injects syntax failure context`, () => {
    for (const filePath of [fixtures.brokenMmd, fixtures.brokenPuml, fixtures.brokenD2]) {
      const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PostToolUse', {
        toolName: adapter.kind === 'agy' ? 'write_file' : 'Write', filePath,
      });
      const result = runAdapter(adapter, payload);
      if (adapter.kind === 'agy') {
        assert.equal(result.status, 0);
        assert.deepEqual(parseJson(adapter, result.stdout), {});
      } else {
        assertContinue(adapter, result, new RegExp(path.basename(filePath).replace('.', '\\.')), 'PostToolUse');
      }
    }
  });

  test(`${adapter.name} Stop handles incomplete markers`, () => {
    const allowPayload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'Stop');
    assertAllow(adapter, runAdapter(adapter, allowPayload), 'Stop');
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'Stop', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      toolArgs: { incomplete: true },
    });
    assertContinue(adapter, runAdapter(adapter, payload), /diagram|图表/i, 'Stop');
  });

  for (const event of EVENTS) {
    test(`${adapter.name} malformed JSON fails open on ${event}`, () => {
      const result = runAdapter(adapter, malformedInput(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, event));
      if (adapter.kind === 'agy' && event === 'PreToolUse') {
        assert.equal(result.status, 0);
        assert.deepEqual(parseJson(adapter, result.stdout), { decision: 'allow' });
      } else if (adapter.kind === 'agy' && event === 'PostToolUse') {
        assert.equal(result.status, 0);
        assert.deepEqual(parseJson(adapter, result.stdout), {});
      } else {
        assertContinue(adapter, result, /Hook diagnostic:/, event);
      }
    });
  }

  test(`${adapter.name} ignores non-whitelist events`, () => {
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreInvocation');
    const result = runAdapter(adapter, payload);
    assert.equal(result.status, 0);
    if (adapter.kind === 'agy') assert.deepEqual(parseJson(adapter, result.stdout), {});
    else if (adapter.kind === 'claude' || adapter.kind === 'dispatcher') assert.equal(result.stdout.trim(), '');
    else assert.equal(result.stdout.trim(), '');
  });

  test(`${adapter.name} reaches Core with ${host} normalization`, () => {
    // The same invocation covers both plugin-venv and system-Python resolution.
    const payload = makePayload(adapter.kind === 'dispatcher' ? 'claude' : adapter.kind, 'PreToolUse', {
      toolName: adapter.kind === 'agy' ? 'write_file' : 'Write',
      filePath: 'diagrams/example.mmd',
      content: 'flowchart TD\nA-->B\n',
    });
    assertDeny(adapter, runAdapter(adapter, payload), /skills-output\/drawing/);
  });
}

test('dispatcher self-routes Grok deny without additionalContext', () => {
  const adapter = ADAPTERS.find((item) => item.kind === 'dispatcher');
  const payload = makePayload('claude', 'PreToolUse', {
    toolName: 'Write', filePath: 'diagrams/example.mmd', content: 'flowchart TD\n A-->B\n', flags: { harness: 'grok' },
  });
  const result = runAdapter(adapter, payload);
  assertDeny({ ...adapter, kind: 'grok' }, result, /skills-output\/drawing/);
});

test('claude-or-grok recognizes real Grok dual-key PreToolUse payload', () => {
  const adapter = ADAPTERS.find((item) => item.kind === 'dispatcher');
  const basePayload = {
    hookEventName: 'pre_tool_use',
    hook_event_name: 'PreToolUse',
    toolName: 'Write',
    cwd: workspace,
    session_id: 'test-session',
  };

  const denied = runAdapter(adapter, {
    ...basePayload,
    toolInput: { file_path: 'diagrams/example.mmd', content: 'flowchart TD\n A --> B\n' },
  });
  assertDeny({ ...adapter, kind: 'grok' }, denied, /skills-output\/drawing/);

  const allowed = runAdapter(adapter, {
    ...basePayload,
    toolInput: {
      file_path: 'skills-output/drawing/20261215/diagram-sequence/example.mmd',
      content: 'flowchart TD\n A --> B\n',
    },
  });
  assert.equal(allowed.status, 0, allowed.stderr);
  assert.deepEqual(parseJson(adapter, allowed.stdout), { decision: 'allow' });
});
