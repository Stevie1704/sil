# AGENTS.md

Guidance for coding agents working in this repository.

## Start here

- Bringing software into a Run as a Participant: `docs/agent-guide.md`. In this checkout `sil docs` has no packaged docs; read `docs/` directly.
- Deciding where a change goes: `docs/architecture.md`.

## Architecture guardrails

- Keep the kernel lightweight and vECU-level agnostic: global Virtual time, Participant scheduling, typed Message routing and deterministic Recording.
- Keep ECU-specific behavior, AUTOSAR/BSW semantics and bus or middleware protocol logic at the edge, never in the kernel.
- Keep reusable integration SDKs and local vECU runtimes optional and outside the kernel; ECU-specific configuration and mappings belong to the vECU.
- Extend the kernel or its contracts only for a concrete consumer need that an edge adapter cannot satisfy; follow the consumer capability gate (#118) and record the architecture decision before changing a contract.

See `docs/architecture.md` for ownership boundaries.

## Build and test

- `make venv`: create `.venv` and install the Python package with dev deps.
- `make build`: build the kernel (`sil-run`) into `build/`.
- `make test`: run the C++ unit tests and the full pytest suite.
- Determinism gate, as CI runs it after `make build`: `PYTHONPATH=python/src .venv/bin/python tools/determinism_gate.py`.

`make help` lists the other targets.

## Known traps

Before you debug a Docker proof, a link error or a flaky test, read
`docs/agents/traps.md`. It lists environment traps with their symptom and fix.

## Agent skills

### Issue tracker

Issues live as GitHub issues in `Stevie1704/sil`, managed via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

The default five-role vocabulary, with each label string equal to its role name. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
