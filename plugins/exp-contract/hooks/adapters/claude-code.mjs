#!/usr/bin/env node
/** Claude Code protocol adapter: stdin -> normalize -> Core -> exit protocol. */

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import { detectEventHint, normalizeInput } from '../core/normalize.mjs';
import { contextText, failOpen, invokeCoreGuard } from '../core/runner.mjs';

const SAFE_DENY = 'Blocked by hook policy.';
let denied = false;

function emitContext(event, text) {
  process.stdout.write(`${JSON.stringify({
    hookSpecificOutput: { hookEventName: event, additionalContext: text },
  })}\n`);
}

function diagnostic(detail, event) {
  const message = detail.startsWith('Hook diagnostic: ') ? detail : failOpen(detail).message;
  emitContext(event || 'SessionStart', message);
}

function emitDecision(result, event) {
  if (!result || !['allow', 'deny', 'continue'].includes(result.decision)) {
    diagnostic('invalid core decision.', event);
    return;
  }
  const text = contextText(result.context) || result.message || '';
  if (result.decision === 'deny') {
    denied = true;
    process.stderr.write(`${result.message || SAFE_DENY}\n`);
    process.exitCode = 2;
    return;
  }
  if (result.decision === 'continue') {
    emitContext(event, text || 'Hook requests continuation.');
  }
  // allow deliberately produces no stdout and exits 0.
}

export function runClaudeCode(rawText, options = {}) {
  denied = false;
  let raw;
  try { raw = JSON.parse(rawText); } catch {
    diagnostic('invalid JSON input.', detectEventHint(rawText));
    return 0;
  }
  let normalized;
  try { normalized = normalizeInput(raw, 'claude-code'); } catch {
    diagnostic('input normalization failed.', detectEventHint(rawText));
    return 0;
  }
  if (!normalized) return 0;
  // Prevent Stop re-entry loops when the host already re-invoked Stop.
  if (normalized.event === 'Stop' && normalized.stop_hook_active === true) return 0;
  const guard = options.invokeCoreGuard ?? invokeCoreGuard;
  emitDecision(guard(normalized), normalized.event);
  return denied ? 2 : 0;
}

function main() {
  let rawText = '';
  try { rawText = fs.readFileSync(0, 'utf8'); } catch { /* fail-open below */ }
  return runClaudeCode(rawText);
}

const isEntrypoint = process.argv[1]
  && path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url));
if (isEntrypoint) {
  try {
    main();
  } catch {
    if (!denied) diagnostic('unexpected adapter error.', null);
  } finally {
    if (!denied) process.exitCode = 0;
  }
}
