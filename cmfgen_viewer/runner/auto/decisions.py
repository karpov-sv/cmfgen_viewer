"""Vocabulary shared by the policy registry, its remedies and the controller.

Rules return a Decision, possibly with RecoveryStep follow-ups, from a Context;
they raise Declined when a recognized problem's prerequisites are missing.
Remedy modules import these names from here, never from the registry in
policies.py, which imports every remedy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ...core.errors import RunnerError


@dataclass(frozen=True)
class RecoveryStep:
    name: str
    iterations: int
    validate: Callable
    native_options: dict = field(default_factory=dict)
    repeat_on_native_fallback: bool = False
    initialization_only: bool = False


@dataclass(frozen=True)
class Decision:
    kind: str  # continue, action, stop, converged
    reason: str
    policy_id: str = ''
    action: str = ''
    changes: dict = field(default_factory=dict)
    caches: tuple = ()
    steps: tuple = ()
    next_phase: str = 'iterate'
    evidence: dict = field(default_factory=dict)
    batch_iterations: int | None = None
    retain_failed_checkpoint: bool = False
    preserve_caches: bool = False
    reversible_trial: bool = False

    def summary(self):
        return {'policy_id': self.policy_id, 'kind': self.kind, 'reason': self.reason,
                'action': self.action, 'changes': self.changes, 'caches': list(self.caches),
                'next_phase': self.next_phase, 'evidence': self.evidence,
                'batch_iterations': self.batch_iterations,
                'retain_failed_checkpoint': self.retain_failed_checkpoint,
                'preserve_caches': self.preserve_caches,
                'reversible_trial': self.reversible_trial,
                'steps': [{'name': s.name, 'iterations': s.iterations,
                           'native_options': s.native_options,
                           **({'repeat_on_native_fallback': True} if s.repeat_on_native_fallback else {}),
                           **({'initialization_only': True} if s.initialization_only else {})}
                          for s in self.steps]}


@dataclass(frozen=True)
class Context:
    model: object
    when: str
    native_plan: dict
    native_result: dict
    before: dict
    evidence: dict
    history: list
    phase: str
    actions: list
    log: str
    original_controls: dict = field(default_factory=dict)
    remaining_iterations: int = 0
    remaining_attempts: int = 0
    prior_actions: list = field(default_factory=list)
    diagnostic_only: bool = False


@dataclass(frozen=True)
class Policy:
    id: str
    version: int
    when: str
    description: str
    evaluate: Callable
    max_applications: int | None = None


class Declined(Exception):
    """Recognized problem, but this remedy's prerequisites are not established."""


class TrialRejected(RunnerError):
    """Valid trial evidence disproves a performance adjustment; restore and continue."""


class VerificationPending(Exception):
    """A physically audited native fallback needs another verification batch."""
    def __init__(self, reason, checks):
        super().__init__(reason)
        self.checks = checks
