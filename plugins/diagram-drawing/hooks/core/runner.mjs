/**
 * Zero-dependency Core CLI bridge for the three Harness adapters.
 * The generated hooks/runtime.json is authoritative; a deliberately small YAML
 * reader supports legacy sidecars without evaluating YAML or loading packages.
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const DEFAULT_TIMEOUT_MS = 1500;
const MIN_TIMEOUT_MS = 200;
const MAX_TIMEOUT_MS = 5000;
const DIAGNOSTIC_PREFIX = 'Hook diagnostic: ';

export function failOpen(detail) {
  const safeDetail = typeof detail === 'string' && detail.length > 0
    ? detail.replace(/[\r\n]+/g, ' ').slice(0, 240)
    : 'core guard unavailable.';
  return { decision: 'continue', message: `${DIAGNOSTIC_PREFIX}${safeDetail}`, code: 'HOOK_FAIL_OPEN' };
}

/** Walk upward from the calling module to find a plugin root. */
export function findPluginRoot(startPath = fileURLToPath(import.meta.url)) {
  let current = path.dirname(path.resolve(startPath));
  for (;;) {
    if (path.basename(current) === 'hooks' && fs.existsSync(path.join(current, 'runtime.json'))) {
      return path.dirname(current);
    }
    if (fs.existsSync(path.join(current, 'hooks.yaml'))
      || fs.existsSync(path.join(current, 'hooks.runtime.json'))
      || fs.existsSync(path.join(current, 'plugin.json'))) {
      return current;
    }
    const parent = path.dirname(current);
    if (parent === current) return null;
    current = parent;
  }
}

function unquoteScalar(value) {
  const trimmed = value.trim();
  const withoutComment = trimmed.replace(/\s+#.*$/, '').trim();
  if (withoutComment.startsWith('"') && withoutComment.endsWith('"')) {
    try { return JSON.parse(withoutComment); } catch { return ''; }
  }
  if (withoutComment.startsWith("'") && withoutComment.endsWith("'")) {
    return withoutComment.slice(1, -1).replaceAll("''", "'");
  }
  return withoutComment;
}

function parseSimpleYaml(text) {
  // Supports only the runtime schema: scalar mappings and a cli.env string list.
  // Unsupported YAML constructs are rejected instead of being interpreted.
  const root = {};
  const stack = [{ indent: -1, value: root }];
  for (const rawLine of text.split(/\r?\n/)) {
    if (!rawLine.trim() || /^\s*#/.test(rawLine) || rawLine.trim() === '---') continue;
    if (/\t/.test(rawLine.match(/^\s*/)[0])) throw new Error('Unsupported YAML indentation.');
    const indent = rawLine.match(/^ */)[0].length;
    const line = rawLine.trim();
    if (/^-[ ]+/.test(line)) {
      const parent = stack.at(-1).value;
      if (!Array.isArray(parent) || typeof line.slice(2).trim() !== 'string') {
        throw new Error('Unsupported YAML list.');
      }
      parent.push(unquoteScalar(line.slice(2)));
      continue;
    }
    const match = /^([A-Za-z_][A-Za-z0-9_-]*):(?:\s+(.*))?$/.exec(line);
    if (!match) throw new Error('Unsupported YAML syntax.');
    while (stack.length > 1 && stack.at(-1).indent >= indent) stack.pop();
    const parent = stack.at(-1).value;
    if (!parent || typeof parent !== 'object' || Array.isArray(parent)) {
      throw new Error('Unsupported YAML nesting.');
    }
    if (Object.hasOwn(parent, match[1])) throw new Error('Duplicate YAML key.');
    if (match[2] === undefined || match[2] === '') {
      const child = match[1] === 'env' ? [] : {};
      parent[match[1]] = child;
      stack.push({ indent, value: child });
    } else {
      if (/^(?:!!|[&*{])/.test(match[2])
        || (match[1] !== 'env' && match[2].startsWith('['))) {
        throw new Error('Unsupported YAML value.');
      }
      const scalar = unquoteScalar(match[2]);
      parent[match[1]] = typeof scalar === 'string' && /^-?(?:0|[1-9]\d*)(?:\.\d+)?$/.test(scalar)
        ? Number(scalar) : scalar;
    }
  }
  const cli = root.cli && typeof root.cli === 'object' ? root.cli : {};
  if (cli.env !== undefined) {
    if (!Array.isArray(cli.env)) {
      // Accept an inline JSON array; no comma-splitting or shell expansion.
      if (typeof cli.env !== 'string' || !cli.env.trim().startsWith('[')) {
        throw new Error('cli.env must be a list.');
      }
      root.cli.env = JSON.parse(cli.env);
    }
    if (!root.cli.env.every((name) => typeof name === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(name))) {
      throw new Error('Invalid environment variable name.');
    }
  }
  return root;
}

export function loadHookConfig(pluginRoot) {
  if (!pluginRoot) throw new Error('Plugin root was not found.');
  const runtimePath = path.join(pluginRoot, 'hooks', 'runtime.json');
  if (fs.existsSync(runtimePath)) {
    const config = JSON.parse(fs.readFileSync(runtimePath, 'utf8'));
    if (!config || typeof config !== 'object' || Array.isArray(config)) {
      throw new Error('Invalid runtime configuration.');
    }
    return config;
  }
  const yamlPath = path.join(pluginRoot, 'hooks.yaml');
  if (!fs.existsSync(yamlPath)) return {};
  return parseSimpleYaml(fs.readFileSync(yamlPath, 'utf8'));
}

const BASE_ENV_KEYS = new Set([
  'PATH',
  'PATHEXT',
  'SystemRoot',
  'SYSTEMDRIVE',
  'ComSpec',
  'WINDIR',
  'TEMP',
  'TMP',
  'TMPDIR',
  'HOME',
  'USERPROFILE',
  'LOCALAPPDATA',
  'LANG',
  'LC_ALL',
]);

function executableExists(candidate, platform = process.platform) {
  try {
    if (platform === 'win32') {
      const normalized = candidate.replaceAll('/', '\\').toLowerCase();
      if (normalized.includes('\\microsoft\\windowsapps\\')) return false;
    }
    const stat = fs.statSync(candidate);
    return stat.isFile() && (platform !== 'win32' || stat.size > 0);
  } catch {
    return false;
  }
}

export function resolvePythonBin(pluginRoot, platform = process.platform) {
  if (!pluginRoot) return null;
  const venvPython = platform === 'win32'
    ? path.join(pluginRoot, '.venv', 'Scripts', 'python.exe')
    : path.join(pluginRoot, '.venv', 'bin', 'python');
  // System fallback is considered only when the plugin venv is absent.
  const venvRoot = path.join(pluginRoot, '.venv');
  if (!fs.existsSync(venvRoot)) {
    for (const candidate of platform === 'win32'
      ? ['python.exe', 'python3.exe']
      : ['python3', 'python']) {
      for (const directory of (process.env.PATH ?? '').split(path.delimiter)) {
        if (!directory) continue;
        const resolved = path.join(directory.replace(/^"|"$/g, ''), candidate);
        if (executableExists(resolved, platform)) return resolved;
      }
    }
    return null;
  }
  return executableExists(venvPython, platform) ? venvPython : null;
}

function clampTimeout(value) {
  const numeric = typeof value === 'number' ? value : Number(value);
  return Math.min(MAX_TIMEOUT_MS, Math.max(MIN_TIMEOUT_MS,
    Number.isFinite(numeric) ? numeric : DEFAULT_TIMEOUT_MS));
}

function parseEnvelope(stdout) {
  let parsed;
  try { parsed = JSON.parse(stdout); } catch { throw new Error('Invalid core JSON.'); }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('Invalid core envelope.');
  }
  if (Object.hasOwn(parsed, 'status')) {
    if (parsed.status === 'error') throw new Error('Core guard returned an error.');
    if (parsed.status !== 'ok' || !parsed.data || typeof parsed.data !== 'object') {
      throw new Error('Invalid core envelope status.');
    }
    parsed = parsed.data;
  }
  if (!['allow', 'deny', 'continue'].includes(parsed.decision)) {
    throw new Error('Invalid core decision.');
  }
  return {
    decision: parsed.decision,
    ...(typeof parsed.message === 'string' ? { message: parsed.message } : {}),
    ...(parsed.context !== undefined ? { context: parsed.context } : {}),
    ...(typeof parsed.code === 'string' ? { code: parsed.code } : {}),
  };
}

function contextText(context) {
  if (typeof context === 'string') return context;
  if (Array.isArray(context)) {
    return context.map((item) => typeof item === 'string' ? item
      : item && typeof item === 'object' ? JSON.stringify(item) : '').filter(Boolean).join('\n');
  }
  return '';
}

/**
 * Invoke the Core guard. processEnv names are allowlisted by config.cli.env;
 * values are passed directly to the child and never copied into diagnostics.
 * options.spawnSync exists solely for deterministic unit tests.
 */
export function invokeCoreGuard(normalized, options = {}) {
  try {
    if (!normalized || normalized.schema_version !== 1 || typeof normalized.event !== 'string') {
      return failOpen('invalid normalized request.');
    }
    const pluginRoot = options.pluginRoot ?? findPluginRoot();
    const config = options.config ?? loadHookConfig(pluginRoot);
    const cli = config?.cli ?? {};
    const moduleName = firstNonEmptyString(cli.module, cli.module_name);
    const subcommand = firstNonEmptyString(cli.subcommand, cli.sub_command) || 'guard';
    if (!moduleName) return failOpen('Core CLI module is not configured.');
    const pythonBin = resolvePythonBin(pluginRoot, options.platform);
    if (!pythonBin) return failOpen('Python interpreter was not found.');
    const timeoutMs = clampTimeout(options.timeoutMs ?? config.timeout_ms);
    const env = {
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
    };
    const baseLower = new Set([...BASE_ENV_KEYS].map((key) => key.toLowerCase()));
    const platform = options.platform ?? process.platform;
    for (const [key, value] of Object.entries(process.env)) {
      if (value === undefined) continue;
      if (platform === 'win32' ? baseLower.has(key.toLowerCase()) : BASE_ENV_KEYS.has(key)) {
        env[key] = value;
      }
    }
    const names = Array.isArray(cli.env) ? cli.env : [];
    for (const name of names) {
      if (typeof name === 'string' && /^[A-Za-z_][A-Za-z0-9_]*$/.test(name)
        && Object.hasOwn(process.env, name)) {
        env[name] = process.env[name];
      }
    }
    const spawn = options.spawnSync ?? spawnSync;
    const result = spawn(pythonBin,
      ['-m', moduleName, subcommand, '--event', normalized.event, '--json'],
      {
        input: JSON.stringify(normalized),
        encoding: 'utf8',
        timeout: timeoutMs,
        shell: false,
        windowsHide: true,
        env,
        cwd: pluginRoot,
      },
    );
    if (result.error) {
      return failOpen(result.error.code === 'ETIMEDOUT' ? 'Core guard timed out.' : 'Core guard execution failed.');
    }
    if (result.status !== 0 || typeof result.stdout !== 'string') {
      return failOpen('Core guard exited unsuccessfully.');
    }
    try { return parseEnvelope(result.stdout); } catch { return failOpen('Core guard returned invalid output.'); }
  } catch {
    // Never include exception text: it may contain environment values or paths.
    return failOpen('Core guard invocation failed.');
  }
}

function firstNonEmptyString(...values) {
  return values.find((value) => typeof value === 'string' && value.trim())?.trim() ?? '';
}

export { contextText };
