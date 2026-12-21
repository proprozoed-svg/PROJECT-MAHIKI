"""MAHIKI Core: one chat message in, one specialist picked, checked result, one reply out.

Core is the only part that speaks to the user. Specialists return data, Core applies
writes through the gateway, the evaluator decides pass or fail, and Core writes the words.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from .adapters import ModelAdapter
from .contracts import Acceptance, ContractError, SpecialistResult, TaskRequest
from .evaluator import Verdict, judge
from .gateway import Denied, ToolGateway
from .specialists import SPECIALISTS, Specialist
from .store import TaskStore

CODE_WORDS = re.compile(r"\b(code|function|python|script|program|class|bug|fix)\b", re.IGNORECASE)
CODER_OUTPUT = "solution.py"


@dataclass(frozen=True)
class Reply:
    task_id: str
    specialist: str
    state: str  # done | failed | rejected
    text: str
    checks: tuple[str, ...] = ()


class Core:
    def __init__(
        self,
        store: TaskStore,
        gateway: ToolGateway,
        model: ModelAdapter,
        specialists: dict[str, Specialist] | None = None,
    ) -> None:
        self.store = store
        self.gateway = gateway
        self.model = model
        self.specialists = specialists or SPECIALISTS

    @staticmethod
    def route(message: str) -> str:
        return "coder" if CODE_WORDS.search(message) else "study"

    @staticmethod
    def request_for(task_id: str, trace_id: str, name: str, goal: str) -> TaskRequest:
        if name == "coder":
            return TaskRequest(
                task_id=task_id,
                trace_id=trace_id,
                to="coder",
                goal=goal,
                output_path=CODER_OUTPUT,
                acceptance=(
                    Acceptance("schema", ref="result.v1"),
                    Acceptance("command", run=f"python -I -m py_compile {CODER_OUTPUT}"),
                ),
                tools_allowed=frozenset({"fs.write"}),
                max_tokens=2000,
            )
        return TaskRequest(
            task_id=task_id,
            trace_id=trace_id,
            to="study",
            goal=goal,
            output_path="",
            acceptance=(Acceptance("schema", ref="result.v1"),),
            tools_allowed=frozenset(),
            max_tokens=1200,
        )

    def handle(self, message: str) -> Reply:
        text = (message or "").strip()
        if not text:
            return Reply("", "", "rejected", "Say something and I will help.")

        name = self.route(text)
        task_id, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
        self.store.create_task(task_id, trace_id, text, name)
        request = self.request_for(task_id, trace_id, name, text)
        self.store.set_state(task_id, "running")

        result: SpecialistResult | None = None
        error = ""
        try:
            result = self.specialists[name].run(request, self.model)
        except ContractError as exc:
            error = f"bad output: {exc}"
        except Exception as exc:  # a model failure must never crash Core
            error = f"model error: {type(exc).__name__}"

        write_errors: list[str] = []
        if result is not None and result.status == "ok":
            self.store.set_state(task_id, "evaluating")
            write_errors = self._apply(task_id, request, result)

        verdict = judge(result, error, request, self.gateway.sandbox, write_errors)
        state = "done" if verdict.passed else "failed"
        self.store.set_state(task_id, state, "; ".join(verdict.reasons))
        return Reply(
            task_id=task_id,
            specialist=name,
            state=state,
            text=self._words(name, result, verdict),
            checks=tuple(f"{c.ref} {'pass' if c.passed else 'fail'}: {c.name}" for c in verdict.checks),
        )

    def recover(self) -> list[str]:
        """On start, mark unfinished tasks. Re-running them is Phase 3 work, not this slice."""
        ids = []
        for task in self.store.unfinished():
            self.store.set_state(task["id"], "interrupted", "found unfinished on restart; not re-run")
            ids.append(task["id"])
        return ids

    def _apply(self, task_id: str, request: TaskRequest, result: SpecialistResult) -> list[str]:
        errors: list[str] = []
        for art in result.artifacts:
            key = f"write:{art.path}"
            if self.store.has_step(task_id, key):
                continue  # already applied: a retry must not repeat the side effect
            try:
                self.gateway.call(task_id, "fs.write", {"path": art.path, "content": art.content}, request.tools_allowed)
            except Denied as exc:
                errors.append(f"{art.path}: {exc}")
                continue
            except OSError as exc:
                errors.append(f"{art.path}: {type(exc).__name__}")
                continue
            self.store.record_step(task_id, key, {"path": art.path})
        return errors

    @staticmethod
    def _words(name: str, result: SpecialistResult | None, verdict: Verdict) -> str:
        if verdict.passed:
            if name == "coder":
                return (
                    f"Done. I wrote {CODER_OUTPUT} and it compiles. "
                    "A compile check proves the syntax is valid, not that it does what you asked."
                )
            claims = [c.text for c in result.claims] if result else []
            return "\n".join(claims)
        return "I could not finish this one, so I did not mark it done. Reason: " + "; ".join(verdict.reasons)
