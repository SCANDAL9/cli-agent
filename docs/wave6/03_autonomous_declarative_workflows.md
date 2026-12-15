# Wave 6.3: Autonomous Declarative Workflows Engine

## 1. Context & Motivation

Current agent execution operates either in free-form ad-hoc prompting (where the agent chooses arbitrary tools without rigid structure) or hardcoded multi-agent DAGs (`team.py`). While powerful, developers and engineering teams require **repeatable, deterministic, multi-stage engineering pipelines**:

- **Reproducibility**: Routine processes (e.g. Test-Driven Development, Security Vulnerability Remediation, Architecture Refactoring, Dependency Upgrades, Release Preparation) must follow strict standards every single time.
- **Fail-Safe Gates & Rollback**: If an implementation step breaks syntax, fails types, or causes regression tests to fail, the agent should not blindly continue; it must execute an automated rollback to a clean checkpoint or enter a self-healing loop.
- **Auditability**: Every stage in a workflow must emit structured logs, status transitions, and machine-readable artifacts into the event bus and persistent session history.

---

## 2. Declarative Schema Specification

Workflows are defined as declarative YAML or TOML files stored in `.cli-agent/workflows/*.yaml` or provided as built-in recipes:

```yaml
id: strict-tdd-feature
name: "Strict TDD Feature Development"
description: "Implements a feature enforcing failing test creation before code modifications"
version: "1.0.0"

inputs:
  feature_description:
    type: string
    description: "Specification of the feature or bugfix to implement"
  target_module:
    type: string
    description: "Primary module file path under src/"

checkpoints:
  enabled: true
  git_tag_prefix: "cli-agent-wf-"

steps:
  - id: analyze_impact
    name: "Analyze AST Impact and References"
    action: tool
    tool_name: analyze_symbol_impact
    params:
      symbol_name: "{{ target_module }}"

  - id: write_red_test
    name: "Author Reproduction Unit Test"
    action: agent_prompt
    prompt: |
      Author a pytest unit test in tests/ reproducing or testing {{ feature_description }}.
      Run pytest. Verify that the test FAILS (Red). Do not implement the solution yet.
    verify_gate:
      type: command_exit_code
      command: "pytest tests/ -k {{ target_module }}"
      expected_exit_code: 1  # MUST fail to establish the red test baseline

  - id: implement_solution
    name: "Apply Minimal Code Patch"
    action: agent_prompt
    prompt: |
      Implement the minimum necessary code in {{ target_module }} to make the test pass.

  - id: verify_green
    name: "Verify Tests Pass (Green)"
    action: verify_gate
    verify_gate:
      type: command_exit_code
      command: "pytest tests/ -k {{ target_module }}"
      expected_exit_code: 0

  - id: lint_and_types
    name: "Enforce Code Quality & Formatting"
    action: shell
    command: "ruff check --fix src/ tests/ && mypy --strict {{ target_module }}"
    on_failure:
      action: self_heal
      max_retries: 3
```

---

## 3. Workflow Engine Runtime Architecture

```
                  ┌───────────────────────────────┐
                  │    User: /workflow run ...    │
                  └───────────────┬───────────────┘
                                  │
                                  ▼
                     ┌────────────────────────┐
                     │   WorkflowEngine       │
                     │  • Schema Validator    │
                     │  • Variable Interpolator│
                     │  • Checkpoint Manager  │
                     └────────────┬───────────┘
                                  │
          ┌───────────────────────┴───────────────────────┐
          │                                               │
          ▼                                               ▼
┌──────────────────┐                            ┌──────────────────┐
│   Step Runner    │                            │   Verify Gate    │
│ • Tool dispatch  │                            │ • Pytest runner  │
│ • Agent LLM call │ ──[ passes output to ]──>  │ • Ruff/Mypy exec │
│ • Shell command  │                            │ • Exit code eval │
└──────────────────┘                            └────────┬─────────┘
                                                         │
                                        ┌────────────────┴────────────────┐
                                     SUCCESS                            FAILURE
                                        │                                 │
                                        ▼                                 ▼
                                  Next Step in DAG               Rollback to Checkpoint
                                                                 or Trigger Healing Loop
```

### 3.1. Engine Components (`src/cli_agent/workflows/`)

1. **`models.py`**: Pydantic / dataclass definitions representing `WorkflowDefinition`, `WorkflowStep`, `VerifyGate`, `WorkflowState`, and `StepResult`.
2. **`loader.py`**: Discovers, validates, and loads workflows from user workspaces (`.cli-agent/workflows/`), user home configs, and built-in bundled packages.
3. **`checkpoint.py`**: Manages Git temporary branches, stashes, and commit tags so any interrupted or broken workflow step can be rolled back cleanly in <50ms without data loss.
4. **`runner.py`**: Executes steps sequentially or via DAG dependency resolution, publishing real-time step progress to the `EventBus` and rendering interactive terminal progress cards.

---

## 4. Built-in Production Recipes

1. **`strict-tdd`**: Enforces red-to-green test cycles with automatic AST verification.
2. **`code-health`**: Runs `rg` secret scanning, `ruff` format and lint fixes, and LSP diagnostics across the repository.
3. **`security-audit`**: Deep scans for dangerous command calls, unquoted subshells, and insecure credential management.
4. **`dependency-audit`**: Inspects virtual environment packages, identifies unused dependencies, and checks for known security advisories.

---

## 5. REPL & TUI Integration

- `/workflow list`: Displays available workflows with descriptions and inputs.
- `/workflow describe <id>`: Visualizes the workflow step DAG and verify gates.
- `/workflow run <id> [key=value]`: Initiates the workflow runtime with live status indicators.
- `/workflow abort`: Safely halts execution and rolls back to the initial pre-workflow git checkpoint.
