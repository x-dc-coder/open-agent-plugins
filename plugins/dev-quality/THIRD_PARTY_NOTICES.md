# Third-Party Notices

This plugin has no third-party runtime dependencies. Its Core CLI (`lib/cli.py`)
and read-only test-quality auditor (`lib/audit.py`, `lib/guard.py`) use only
the Python standard library (Python >= 3.11).

## Upstream Skills

- [`obra/superpowers`](https://github.com/obra/superpowers) (MIT License,
  commit `522986dabe61efd8bee711a6ffe30df679cf6195`):
  - `skills/test-driven-development/SKILL.md` and
    `skills/test-driven-development/references/writing-good-tests.md`
    (adapted with local anti-bloat and environment-isolation guardrails).
  - `skills/verification-before-completion/SKILL.md`
    (adapted with local debugging and review handoff notes).

## Development Dependencies

- `pytest` (MIT License): Used only for running unit tests and not bundled for
  runtime execution.
