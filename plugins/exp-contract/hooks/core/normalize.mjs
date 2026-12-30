/**
 * Host-neutral Hook request normalization. This module performs structural
 * translation only; policy and document routing belong to the Core CLI.
 */

import path from 'node:path';

export const UNIVERSAL_EVENTS = Object.freeze([
  'SessionStart',
  'PreToolUse',
  'PostToolUse',
  'Stop',
]);

// Grok real payloads carry both hookEventName (snake_case) and
// hook_event_name (PascalCase); map both forms to canonical event names.
const EVENT_ALIASES = new Map([
  ['SessionStart', 'SessionStart'], ['session_start', 'SessionStart'],
  ['PreToolUse', 'PreToolUse'], ['pre_tool_use', 'PreToolUse'],
  ['PostToolUse', 'PostToolUse'], ['post_tool_use', 'PostToolUse'],
  ['Stop', 'Stop'], ['stop', 'Stop'],
]);
const HARNESSES = new Set(['antigravity', 'claude-code', 'grok']);
const TOOL_ALIASES = new Map([
  ['write', 'write_file'], ['Write', 'write_file'], ['write_file', 'write_file'],
  ['file.write', 'write_file'], ['create_file', 'write_file'],
  ['edit', 'edit_file'], ['Edit', 'edit_file'], ['edit_file', 'edit_file'],
  ['MultiEdit', 'edit_file'], ['replace_file_content', 'edit_file'],
  ['search_replace', 'edit_file'], ['StrReplace', 'edit_file'],
  ['EditNotebook', 'edit_file'], ['NotebookEdit', 'edit_file'], ['apply_patch', 'edit_file'],
  ['bash', 'run_command'], ['Bash', 'run_command'], ['shell', 'run_command'],
  ['run_terminal_cmd', 'run_command'], ['run_terminal_command', 'run_command'],
  ['execute', 'run_command'], ['run_command', 'run_command'],
  ['read', 'read_file'], ['Read', 'read_file'], ['read_file', 'read_file'],
  ['glob', 'find_files'], ['Grep', 'search_files'], ['grep', 'search_files'],
]);
const PATH_KEYS = [
  'path', 'file_path', 'filePath', 'FilePath', 'TargetFile', 'AbsolutePath',
  'target_file', 'Path', 'file', 'target', 'notebook_path',
];

function asObject(value) {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return { ...value };
  }
  return {};
}

function firstString(...values) {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

function inferHarness(raw) {
  if (typeof raw.harness === 'string' && HARNESSES.has(raw.harness)) return raw.harness;
  if (typeof raw.tool_args === 'object' || typeof raw.workspace_root === 'string') return 'grok';
  if ((typeof raw.hookEventName === 'string' && raw.hookEventName.includes('_'))
    || typeof raw.stopHookActive === 'boolean') {
    return 'grok';
  }
  if (typeof raw.hook_event_name === 'string' || typeof raw.tool_name === 'string') {
    return 'claude-code';
  }
  if (typeof raw.hookEventName === 'string' || typeof raw.toolName === 'string') {
    return 'antigravity';
  }
  return typeof raw.harness === 'string' && HARNESSES.has(raw.harness) ? raw.harness : '';
}

function canonicalEvent(value) {
  if (typeof value !== 'string') return null;
  return EVENT_ALIASES.get(value.trim()) ?? null;
}

/** Best-effort event extraction from malformed JSON for diagnostic routing. */
export function detectEventHint(rawText) {
  if (typeof rawText !== 'string') return null;
  const pattern = /"(?:hookEventName|hook_event_name|event)"\s*:\s*"([^"]+)"/g;
  for (const match of rawText.matchAll(pattern)) {
    const event = canonicalEvent(match[1]);
    if (event) return event;
  }
  return null;
}

function extractEvent(raw) {
  for (const value of [raw.hook_event_name, raw.hookEventName, raw.event]) {
    const event = canonicalEvent(value);
    if (event) return event;
  }
  return null;
}

function deriveDocTarget(filePath, workspaceRoot) {
  if (!filePath) return '';
  const useWin32 = /^[A-Za-z]:[\\/]/.test(filePath)
    || /^[A-Za-z]:[\\/]/.test(workspaceRoot)
    || filePath.startsWith('\\\\')
    || workspaceRoot.startsWith('\\\\');
  const api = useWin32 ? path.win32 : path.posix;
  const normalizedFile = useWin32 ? filePath.replaceAll('/', '\\') : filePath;
  const normalizedRoot = useWin32 ? workspaceRoot.replaceAll('/', '\\') : workspaceRoot;
  let relative;
  if (api.isAbsolute(normalizedFile)) {
    if (!normalizedRoot) return '';
    relative = api.relative(api.resolve(normalizedRoot), api.resolve(normalizedFile));
  } else {
    relative = normalizedFile;
    if (normalizedRoot && api.isAbsolute(normalizedRoot)) {
      // A relative tool path is already relative to the workspace.
      relative = normalizedFile;
    }
  }
  if (!relative || relative === '.') return '';
  if (api.isAbsolute(relative) || relative === '..' || relative.startsWith(`..${api.sep}`)) {
    return '';
  }
  const posix = relative.replaceAll('\\', '/').replace(/^\.\//, '');
  return posix.includes('\0') ? '' : posix;
}

/**
 * Normalize a host payload to schema_version 1. Non-object payloads and events
 * outside the four-event whitelist return null.
 */
export function normalizeInput(raw, harnessHint) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const event = extractEvent(raw);
  if (!event) return null;

  const toolCall = asObject(raw.toolCall);
  const rawToolName = firstString(
    toolCall.name, raw.tool_name, raw.toolName, raw.tool?.name, raw.name,
  );
  const toolName = TOOL_ALIASES.get(rawToolName) ?? rawToolName;
  const toolArgs = asObject(
    toolCall.args !== undefined ? toolCall.args
      : raw.tool_input ?? raw.toolInput ?? raw.tool_args ?? raw.toolArgs ?? raw.args,
  );

  let filePath = firstString(raw.file_path, raw.filePath);
  if (!filePath) {
    for (const key of PATH_KEYS) {
      filePath = firstString(toolArgs[key]);
      if (filePath) break;
    }
  }
  const workspaceRoot = firstString(
    raw.workspace_root, raw.workspaceRoot, raw.cwd, raw.project_dir, raw.projectDir,
    Array.isArray(raw.workspacePaths) ? raw.workspacePaths[0] : '',
    Array.isArray(raw.workspace_paths) ? raw.workspace_paths[0] : '',
  );
  const requestedHarness = firstString(harnessHint, raw.harness);
  const normalized = {
    schema_version: 1,
    event,
    harness: HARNESSES.has(requestedHarness) ? requestedHarness : inferHarness(raw),
    tool_name: toolName,
    tool_args: toolArgs,
    file_path: filePath,
    workspace_root: workspaceRoot,
    session_id: firstString(raw.session_id, raw.sessionId, raw.sessionID),
  };
  const docTarget = deriveDocTarget(filePath, workspaceRoot);
  if (docTarget) normalized.doc_target = docTarget;
  // Optional Stop metadata kept only when the host actually provided it.
  if (typeof raw.reason === 'string') normalized.stop_reason = raw.reason;
  if (typeof raw.stop_hook_active === 'boolean') normalized.stop_hook_active = raw.stop_hook_active;
  else if (typeof raw.stopHookActive === 'boolean') normalized.stop_hook_active = raw.stopHookActive;
  return normalized;
}

export default normalizeInput;
