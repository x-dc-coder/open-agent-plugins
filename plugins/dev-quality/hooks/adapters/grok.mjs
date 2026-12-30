#!/usr/bin/env node
/** Grok protocol adapter: stdin -> normalize -> Core -> JSON decision. */

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import { detectEventHint, normalizeInput } from '../core/normalize.mjs';
import { contextText, failOpen, invokeCoreGuard } from '../core/runner.mjs';

const DEFAULT_CONTEXT_LIMIT = 9500;
const SAFE_DENY = 'Blocked by hook policy.';
const SILENT_STOP_REASONS = new Set(['channel_closed', 'shutdown']);

function contextLimit() {
  return DEFAULT_CONTEXT_LIMIT;
}

function emit(payload) {
  process.stdout.write(`${JSON.stringify(payload)}\n`);
}

function diagnostic(detail, event) {
  const message = detail.startsWith('Hook diagnostic: ') ? detail : failOpen(detail).message;
  if (event === 'PreToolUse') {
    emit({
      decision: 'allow',
      hookSpecificOutput: { hookEventName: 'PreToolUse', additionalContext: message },
    });
    return;
  }
  if (event === 'PostToolUse' || event === 'Stop') {
    // PostToolUse/Stop only accept decision: "block"; omit decision on allow.
    emit({ hookSpecificOutput: { hookEventName: event, additionalContext: message } });
    return;
  }
  // SessionStart (and malformed input without a known event) is passive.
  emit({ systemMessage: message });
}

function emitDecision(result, event) {
  if (!result || !['allow', 'deny', 'continue'].includes(result.decision)) {
    diagnostic('invalid core decision.', event);
    return;
  }
  const limit = contextLimit();
  const text = (contextText(result.context) || result.message || '').slice(0, limit);
  if (result.decision === 'deny') {
    const reason = result.message || SAFE_DENY;
    if (event === 'SessionStart') {
      emit({ systemMessage: reason });
      return;
    }
    // PostToolUse and Stop block via decision: "block"; PreToolUse uses "deny".
    emit({ decision: event === 'PreToolUse' ? 'deny' : 'block', reason });
    return;
  }
  const context = result.decision === 'continue' ? (text || 'Hook requests continuation.') : text;
  if (event === 'SessionStart') {
    if (context) emit({ systemMessage: context });
    return;
  }
  if (!context) {
    if (event === 'PreToolUse') emit({ decision: 'allow' });
    return;
  }
  if (event === 'PreToolUse') {
    emit({
      decision: 'allow',
      hookSpecificOutput: { hookEventName: 'PreToolUse', additionalContext: context },
    });
    return;
  }
  // PostToolUse and Stop must never emit decision: "allow".
  emit({ hookSpecificOutput: { hookEventName: event, additionalContext: context } });
}

export function runGrok(rawText, options = {}) {
  let raw;
  try { raw = JSON.parse(rawText); } catch {
    diagnostic('invalid JSON input.', detectEventHint(rawText));
    return 0;
  }
  let normalized;
  try { normalized = normalizeInput(raw, 'grok'); } catch {
    diagnostic('input normalization failed.', detectEventHint(rawText));
    return 0;
  }
  // Non-whitelisted events stay silent.
  if (!normalized) return 0;
  // Grok fires Stop on session teardown or re-entry; these observations must not loop.
  if (normalized.event === 'Stop' && (normalized.stop_hook_active === true
    || (typeof raw?.reason === 'string' && SILENT_STOP_REASONS.has(raw.reason)))) {
    return 0;
  }
  const guard = options.invokeCoreGuard ?? invokeCoreGuard;
  emitDecision(guard(normalized), normalized.event);
  return 0;
}

function main() {
  let rawText = '';
  try { rawText = fs.readFileSync(0, 'utf8'); } catch { /* fail-open below */ }
  return runGrok(rawText);
}

const isEntrypoint = process.argv[1]
  && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isEntrypoint) {
  try {
    main();
  } catch {
    diagnostic('unexpected adapter error.', null);
  } finally {
    process.exitCode = 0;
  }
}
