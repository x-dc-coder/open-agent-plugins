#!/usr/bin/env node
/** Antigravity protocol adapter: stdin -> normalize -> Core -> protojson. */

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import { detectEventHint, normalizeInput } from '../core/normalize.mjs';
import { contextText, failOpen, invokeCoreGuard } from '../core/runner.mjs';

const SAFE_DENY = 'Blocked by hook policy.';

function emit(payload) {
  process.stdout.write(`${JSON.stringify(payload)}\n`);
}

function diagnostic(detail, event) {
  const message = `${detail}`.startsWith('Hook diagnostic: ')
    ? detail : failOpen(detail).message;
  if (event === 'SessionStart') {
    emit({ injectSteps: [{ systemMessage: { systemMessage: message } }] });
  } else if (event === 'Stop') {
    emit({ decision: 'continue', reason: message });
  } else if (event === 'PreToolUse') {
    // Antigravity PreToolUse only supports allow/deny/overwrite; never emit continue.
    emit({ decision: 'allow' });
  } else {
    emit({});
  }
}

function emitDecision(result, event) {
  if (!result || !['allow', 'deny', 'continue'].includes(result.decision)) {
    diagnostic('invalid core decision.', event);
    return;
  }
  const text = contextText(result.context) || result.message || '';
  if (result.decision === 'deny') {
    emit({ decision: 'deny', reason: result.message || SAFE_DENY });
    return;
  }
  if (result.decision === 'continue') {
    if (event === 'SessionStart') {
      emit({ injectSteps: [{ systemMessage: { systemMessage: text || 'Hook requests continuation.' } }] });
    } else if (event === 'Stop') {
      // Antigravity supports reactive wakeup for background tasks; blocking Stop on
      // ACTIVE_TASKS_REMAIN forces polling instead of letting the turn yield cleanly.
      if (result.code === 'ACTIVE_TASKS_REMAIN') {
        emit({});
      } else {
        emit({ decision: 'continue', reason: text || 'Hook requests continuation.' });
      }
    } else if (event === 'PreToolUse') {
      // PreToolUse cannot carry context and only accepts allow/deny/overwrite.
      emit({ decision: 'allow' });
    } else {
      // PostToolUse must preserve real tool output.
      emit({});
    }
    return;
  }
  if (event === 'PreToolUse') {
    emit({ decision: 'allow' });
  } else if (event === 'SessionStart' && text) {
    emit({ injectSteps: [{ systemMessage: { systemMessage: text } }] });
  } else {
    emit({});
  }
}

function main() {
  let rawText = '';
  try { rawText = fs.readFileSync(0, 'utf8'); } catch { /* fail-open below */ }
  let raw;
  try { raw = JSON.parse(rawText); } catch {
    diagnostic('invalid JSON input.', detectEventHint(rawText));
    return;
  }
  let normalized;
  try { normalized = normalizeInput(raw, 'antigravity'); } catch {
    diagnostic('input normalization failed.', detectEventHint(rawText));
    return;
  }
  if (!normalized) { emit({}); return; }
  // Prevent Stop re-entry loops when the host already re-invoked Stop.
  if (normalized.event === 'Stop' && normalized.stop_hook_active === true) {
    emit({});
    return;
  }
  emitDecision(invokeCoreGuard(normalized), normalized.event);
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
