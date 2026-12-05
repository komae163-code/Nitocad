"""
NitoCAD automation: a durable workflow engine for multi-step engineering work.

  workflow.py   validates a workflow definition (versioned JSON): tasks, dependencies, retry policy, requirements
  store.py      SQLite persistence (survives a restart); the audit log and the evidence table are append-only
  registry.py   the task types an executor can be registered for, and the error types an executor may raise
  engine.py     scheduler + workers: dependency order, parallel branches, retries, timeouts, approvals, cancel
  builtins.py   ASSERT (deterministic checks that produce evidence) and adapters to the assembly / generation code
  templates.py  ready-made workflow definitions

Two states are kept apart on purpose. A TASK finishing means the work ran. A REQUIREMENT passing means
deterministic evidence says so. "10 of 10 tasks completed" never turns into "validated"; see Engine.validation().
"""
from .engine import Engine
from .errors import AutomationError, DefinitionError, LimitError, NotFound
from .registry import Registry, TaskContext, TaskFailure, TaskResult
from .store import Store
from .workflow import WorkflowDef, parse_definition

__all__ = ["Engine", "Store", "Registry", "TaskContext", "TaskFailure", "TaskResult", "WorkflowDef",
           "parse_definition", "AutomationError", "DefinitionError", "LimitError", "NotFound"]
