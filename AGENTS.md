# mcp-hangar -- Python Core Platform

> The MCP gateway that refuses pinned tools when they change, holds the calls you choose for approval, and controls server egress on Kubernetes. A DDD/CQRS core, published to PyPI as `mcp-hangar`.

## Quick Reference

| Property        | Value                                               |
| --------------- | --------------------------------------------------- |
| Language        | Python 3.11+                                        |
| Package manager | uv                                                  |
| Architecture    | DDD + CQRS; event sourcing for the auth stores      |
| License         | MIT                                                 |
| Entry point     | `mcp-hangar serve` or `python -m mcp_hangar.server` |

## Commands

```bash
# Setup
uv sync
git config blame.ignoreRevsFile .git-blame-ignore-revs  # skip bulk reformats in git blame

# Test
uv run pytest tests/ -x -q
uv run pytest tests/ -x -q -n auto --dist loadfile -m "not benchmark"  # parallel, as CI runs it
uv run pytest tests/unit/              # unit only
uv run pytest tests/integration/       # integration (in-process, no container runtime)
uv run pytest -m benchmark             # benchmarks

# Lint & type check
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/ # CI check (read-only)
uv run ruff format src/ tests/         # apply formatting
uv run mypy src/

# Run
mcp-hangar serve --http --port 8000
mcp-hangar serve                       # stdio mode (MCP protocol)
mcp-hangar init                        # setup wizard
mcp-hangar add <provider>              # install from registry

# Build
uv build
```

## Source Layout

```
mcp-hangar/
├── src/mcp_hangar/
│   ├── domain/                  # DDD core: model/, contracts/ (DIP interfaces), value_objects/, events/, exceptions.py, services/, policies/, security/, discovery/, repository.py
│   ├── application/             # CQRS: commands/, queries/, event_handlers/, ports/, read_models/, discovery/, sagas/
│   │   └── sagas/mcp_server_failover_saga.py  # Deprecated, unreachable (#2092); group rotation handles failover
│   ├── infrastructure/          # Adapters: command_bus, query_bus, event_bus, saga_manager, single_flight, persistence/ (SQLite/Postgres, UoW, upcasters), discovery/, launchers/ (shell=False), identity/, observability/, truncation/
│   ├── server/                  # Delivery layer: api/ (FastAPI + ws/), cli/ (Typer), tools/batch/, config.py
│   │   └── bootstrap/           # Explicit composition root: cqrs.py, event_handlers.py, composition.py, workers.py
│   ├── auth/                    # First-class package with its own commands/, queries/, infrastructure/ (RBAC/OPA/SQLite/Postgres), api/, cli.py, bootstrap.py
│   ├── approvals/               # Approval gate workflow
│   ├── compliance/              # Compliance reporting
│   ├── observability/           # Metrics, tracing conventions (also metrics.py)
│   ├── bootstrap/runtime.py     # Runtime protocols + config composition
│   ├── lock_hierarchy.py        # Deadlock prevention (TrackedLock)
│   └── facade.py                # High-level API hiding internal complexity
├── tests/
│   ├── unit/                    # Fast, isolated tests (includes @pytest.mark.security)
│   ├── integration/             # In-process end-to-end (no container runtime)
│   ├── live/                    # Black-box tiers (t0/t1/t2) against a running gateway
│   ├── acceptance/              # Deployment acceptance (kubectl + bash, not pytest)
│   ├── benchmark/               # pytest-benchmark performance tests
│   ├── conformance/baseline.yml # Expected failures for the official MCP suite
│   └── mock_provider.py         # JSON-RPC mock MCP provider
├── docs/internal/
│   ├── PRODUCT_ARCHITECTURE.md  # Feature boundaries, cut list
│   ├── LIVE_VERIFICATION.md     # What must be verified over a real transport
│   └── ADR_AGENTS.md            # How agents work with ADRs
└── pyproject.toml, Makefile, Dockerfile
```

## Architecture

### McpServer State Machine

```
COLD --> INITIALIZING --> READY --> DEGRADED --> DEAD
  ^                        |  ^        |
  |                        |  |        |
  +--- StopMcpServer ------+  +--------+
                               recovery
```

States are managed by the `McpServer` aggregate root. Transitions emit domain events. The circuit breaker tracks consecutive failures.

### CQRS Flow

```
CLI/API request
    |
    v
CommandBus.dispatch(command)  -->  CommandHandler.handle()
    |                                    |
    v                                    v
Middleware pipeline              McpServer aggregate mutates
(validation, tracing)            Events collected on aggregate
    |                                    |
    v                                    v
                                 EventBus.publish(events)
                                    |
                          +---------+---------+
                          |         |         |
                     Logging   Metrics    Audit
                     handler   handler    handler
```

### Event Sourcing

The `McpServer` aggregate is not event-sourced: its state lives in memory and its events go to the event bus and, when an event store is configured, to it. Event sourcing is used where state is rebuilt from a stream: the auth stores (`auth/infrastructure/event_sourced_store.py`, snapshot every 50 events) and the `event_sourced_api_key` / `event_sourced_role_assignment` aggregates. Event upcasting (`infrastructure/persistence/event_upcaster.py` and `upcasters/`) handles schema evolution without migration scripts.

### Lock Hierarchy (Deadlock Prevention)

```python
PROVIDER = 10 < EVENT_BUS = 20 < EVENT_STORE = 30 < SAGA_MANAGER = 40 < STDIO_CLIENT = 50
```

Always acquire locks in ascending order. `TrackedLock` enforces this at runtime.

## Conventions

- **Ruff** for linting and formatting (120-char lines, Python 3.11 target).
- **Async-first:** asyncio mode auto, ASGI context vars for identity.
- **Domain contracts own everything:** infrastructure implements `domain/contracts/` interfaces.
- **Explicit event publishing:** handlers call `event_bus.publish()` after persistence.
- **Value objects are frozen dataclasses:** immutable, validated at construction.
- **Single-flight for cold starts:** parallel tool calls to a cold provider start it once.
- **Hot-loading:** `RuntimeMcpServerStore` for dynamically loaded providers (separate from static config).
- **No DI framework:** explicit wiring in `server/bootstrap/` modules.
- **Optional modules:** `auth`, `compliance`, and `approvals` are first-class packages under `src/mcp_hangar/` (`auth` has its own commands/queries/handlers/infrastructure); bootstrap wraps them in `try/except ImportError` for graceful degradation.

## Git Workflow for Agents

Read `https://github.com/mcp-hangar/docs/blob/main/development/GIT_FLOW.md` for the full flow. Hard rules for agent-authored PRs:

- **One PR, one goal, one Conventional Commit scope.** No mixed-scope changes.
- **Branch:** `<type>/<scope>-<slug>` where `<type>` is one of `feat|fix|perf|refactor|docs|test|build|ci|chore|revert|security`. Agent prefix `copilot/<task>-<slug>` is also valid.
- **PR title:** Conventional Commit subject (squash-merge propagates it). Example: `feat(core): add capability validation cache`.
- **CC scopes** (enforced by `.github/workflows/pr-title.yml`): `core`, `cli`, `ci`, `operator`, `helm`, `ui`, `observability`, `security`, `docs`, `deps`, `deps-dev`, `release`, `infra`, `tests`, `repo`.
- **PR body:** follow `.github/PULL_REQUEST_TEMPLATE.md` and fill every section, including Agent metadata.
- **Soft LOC limit:** `<=400` lines changed (excluding tests). Larger changes require decomposition; open a parent issue first.
- **Issue first:** open or claim an `agent_task` issue before pushing the first commit. Link via `Closes #N` (or `Refs #N` for child PRs of an epic).
- **Forbidden paths for agent-authored PRs** (must be human-authored -- see `.github/CODEOWNERS`):
  - `src/mcp_hangar/server/api/middleware*`
  - `AGENTS.md`, `CLAUDE.md`, `.github/CODEOWNERS`, `.github/workflows/*`, `.github/scripts/*`
  - `pyproject.toml` version field
  - ADRs in `mcp-hangar/docs` (`adr/`); agents may draft ADR content in issue comments per `docs/internal/ADR_AGENTS.md` but never author the PR
- **CHANGELOG:** every non-trivial PR adds one new file `changelog.d/<id>-<slug>.<kind>.md` (`added`, `changed`, `deprecated`, `removed`, `fixed`, or `security`). Never edit `CHANGELOG.md` directly; it is assembled at release time. See `changelog.d/README.md`. Trivial = `chore(deps)`, `ci`, `style`, `test`, pure `docs`.
- **UPGRADE:** any change a reader must act on adds one new file `upgrade.d/<id>-<slug>.md` starting with `### <headline>` followed by the body. Never edit `UPGRADE.md` directly. See `upgrade.d/README.md`.
- **Never `!` or `BREAKING CHANGE:` in a commit.** `3.x` is reserved for a business milestone, so release-please must never compute a major. Breaking caller changes ship as a **minor** with an `upgrade.d/` note naming the old and new form (as 2.2.0 and 2.3.0 did). Major bumps are a human decision, not a commit footer.
- **Squash-merge default.** Do not request merge commits.
- **Required status checks:** all checks defined in the repository ruleset must pass before merge (notably `required-check`, `check` changelog, `pr-title`, `branch-name`, `pr-body`, `lint`, `decision-coverage`, unit and integration suites across supported Python versions, `build`, and `Live tier 0`).

## Testing

- **Stack:** `pytest`, `pytest-asyncio`, `pytest-cov`, `pytest-benchmark`, `pytest-timeout`.
- **Markers:** `benchmark`, `security`, `live`, `t0`/`t1`/`t2` -- all registered in `pyproject.toml`.
- **No opt-in flags:** a test that only runs behind a flag nobody passes does not run. The `--run-containers` / `--run-slow` tiers and their testcontainers fixtures were deleted for that reason; anything needing a real runtime belongs in `tests/live/`.
- **A control is tested through the path production takes:** a test asserting that a security or governance control fires (gate, policy, scope check, suspension, approval) must reach it through `bootstrap()` or the served ASGI/stdio app, not by constructing the component directly. Direct construction is fine for pure unit logic, but does not count as coverage of the control. The recurring defect family "mechanism present, path absent" comes from testing objects built through paths production never takes. Follow `tests/unit/test_security_predicates_are_reachable.py`: a real request down each served path with a spy that fails when a registered predicate does not run.
- **Mock provider:** `tests/mock_provider.py` implements the JSON-RPC MCP protocol.
- **Acceptance:** `tests/acceptance/ha_two_gateways.sh` is run by hand against a cluster you own (it kills a pod) after applying the manifests beside it. Not pytest on purpose -- it verifies the shipped deployment artifact.
- **Security tests:** live in `tests/unit/` marked `@pytest.mark.security` rather than in a separate directory.

## Complexity Hotspots

Line counts are approximate (`wc -l`); they drift, the files do not move often.

| File                             | Lines        | Why it matters                                                               |
| -------------------------------- | ------------ | ---------------------------------------------------------------------------- |
| `server/tools/batch/executor.py` | ~3500        | Batch execution: gates, concurrency, approvals, cancellation                 |
| `domain/model/mcp_server.py`     | ~3300        | Main aggregate: state machine, health, circuit breaker                       |
| `server/config.py`               | ~2900        | Config loading: servers, groups, policies, pins                              |
| `domain/events/`                 | ~2600 in all | ~105 event definitions, one module per area (low complexity, good reference) |
| `metrics.py`                     | ~2300        | Every Prometheus metric and its recording helper                             |
| `domain/exceptions.py`           | ~1100        | The exception hierarchy (~55 types)                                          |

## What to Do

- **No unsolicited autonomous PRs:** do not open a PR unless a human maintainer has approved or triaged the linked issue (or the author has prior merged history); every AI-assisted PR must be reviewed and owned by a human.
- **Read on demand:** check `docs/internal/PRODUCT_ARCHITECTURE.md` before adding features, `docs/internal/LIVE_VERIFICATION.md` before transport/runtime changes, and `docs/internal/ADR_AGENTS.md` before architectural work.
- **Work contract-first:** define interfaces and primitives in `domain/contracts/` and `domain/value_objects/`, implement adapters in `infrastructure/`, and wire explicitly in `server/bootstrap/` (`cqrs.py`, `event_handlers.py`).
- **Fail closed on the call path:** every policy, pin, approval, or egress control must execute on the real served path (`bootstrap()`, ASGI/stdio) with a reachability test (`tests/unit/test_security_predicates_are_reachable.py`).
- **Keep hotspots from growing:** when touching `batch/executor.py`, `mcp_server.py`, `server/config.py`, or `metrics.py`, extract cohesive services, policies, or value objects instead of growing monolith methods.
- **Preserve runtime invariants:** publish events after persistence and outside locks, acquire `TrackedLock` in ascending order, evolve auth streams via `infrastructure/persistence/upcasters/`, and keep `auth`/`compliance`/`approvals` optional behind `ImportError` guards.
- **Verify at CI parity:** run targeted `pytest`, `ruff check`, `ruff format --check`, `mypy src/`, and the parallel `pytest` suite; add a `changelog.d/` fragment (and `upgrade.d/` when callers must adapt).
- **Ask first when blocked:** stop and escalate if a change touches forbidden paths, exceeds ~400 non-test LOC, or trips unrelated tests.

## What NOT to Do

- Do not use `shell=True` in subprocess calls (security)
- Do not change lock acquisition order (deadlock)
- Do not call `_get_or_create_event_handler()` under external lock
- Do not start background workers during bootstrap
- Do not add tools that a broader scope removed (policy composition)
- Do not let automated discovery override static config (static always wins)
- Do not store raw API keys -- hash-only storage, return key once at creation
- Do not use emoji in code, comments, commit messages, or documentation
- Do not rename or remove existing trace attributes
