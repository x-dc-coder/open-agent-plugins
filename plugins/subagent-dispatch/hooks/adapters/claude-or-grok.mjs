#!/usr/bin/env node
/**
 * Shared Claude Code / Grok Hook dispatcher for Tier 1 hooks/hooks.json.
 * Detects Grok before Claude Code because Grok can expose CLAUDE_PLUGIN_ROOT
 * for plugin compatibility while still expecting Grok JSON decisions.
 */

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import { runClaudeCode } from './claude-code.mjs';
import { runGrok } from './grok.mjs';

export function detectHost(rawText, env = process.env) {
  try {
    const parsed = JSON.parse(rawText);
    if (parsed && typeof parsed === 'object') {
      if (parsed.harness === 'grok') return 'grok';
      if (parsed.harness === 'claude-code' || parsed.harness === 'claude') return 'claude-code';
      if (typeof parsed.is_grok === 'boolean') return parsed.is_grok ? 'grok' : 'claude-code';
      if (typeof parsed.hookEventName === 'string'
        && (/^[a-z]+(?:_[a-z]+)+$/.test(parsed.hookEventName) || parsed.hookEventName === 'stop')) {
        return 'grok';
      }
    }
  } catch {
    // Malformed JSON falls back to environment detection.
  }
  if (env.GROK_HOOK_EVENT || env.GROK_WORKSPACE_ROOT
    || env.GROK_SESSION_ID || env.GROK_PLUGIN_ROOT || env.GROK_CLI || env.GROK_HOME) {
    return 'grok';
  }
  if (env.CLAUDE_PLUGIN_ROOT || env.CLAUDECODE || env.CLAUDE_CODE_SESSION) {
    return 'claude-code';
  }
  return 'claude-code';
}

function main() {
  let rawText = '';
  try { rawText = fs.readFileSync(0, 'utf8'); } catch { /* delegated fail-open */ }
  const host = detectHost(rawText);
  const code = host === 'grok' ? runGrok(rawText) : runClaudeCode(rawText);
  process.exitCode = Number.isInteger(code) ? code : 0;
}

const isEntrypoint = process.argv[1]
  && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isEntrypoint) {
  try {
    main();
  } catch {
    if (detectHost('', process.env) === 'grok') {
      // Grok passive events reject unknown fields; stay silent on dispatcher failure.
      process.exitCode = 0;
    } else {
      process.stdout.write(`${JSON.stringify({
        hookSpecificOutput: {
          hookEventName: 'SessionStart',
          additionalContext: 'Hook diagnostic: unexpected dispatcher error.',
        },
      })}\n`);
      process.exitCode = 0;
    }
  }
}
