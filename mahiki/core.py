"""MAHIKI Core: one chat message in, a plan run step by step, checked result, one reply out.

Core is the only part that speaks to the user. Specialists return summaries, Core applies
writes through the gateway, the evaluator decides pass or fail, and Core writes the words.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from .adapters import ModelAdapter
from .context import ChatSession
from .contracts import Acceptance, ContractError, SpecialistResult, TaskRequest, ToolRequest
from .evaluator import Verdict, judge
from .gateway import Denied, NeedsApproval, ToolGateway
from . import remote
from .memory import Memory, MemoryFull
from .skills import SkillRegistry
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
    plan: tuple[str, ...] = field(default_factory=tuple)  # "[done] Run checks" style lines


class Core:
    def __init__(
        self,
        store: TaskStore,
        gateway: ToolGateway,
        models: ModelAdapter | Mapping[str, ModelAdapter],
        specialists: dict[str, Specialist] | None = None,
        rules: str = "",
        session: ChatSession | None = None,
        skills: SkillRegistry | None = None,
        memory: Memory | None = None,
        remote_folder=None,
        remote_gate=None,
        on_forget: Callable[[str, int], None] | None = None,
    ) -> None:
        self.remote_folder = remote_folder  # the user's folder: cloud calls are scoped to it, or refused
        self.remote_gate = remote_gate  # built by the workspace with the user's policy and safe mode
        self.memory = memory
        # Called with (event, fact number) around a delete. The "started" call may raise, and then nothing is deleted.
        self.on_forget = on_forget or (lambda event, item: None)
        self.store = store
        self.gateway = gateway
        self.models = models  # one model for all, or a map by specialist name
        self.specialists = specialists or SPECIALISTS
        self.rules = rules  # loaded once per session; put first in every prompt
        self.session = session
        self.skills = skills

    def _extra(self, text: str, session: ChatSession | None = None) -> str:
        """Per-task context: stored facts, compacted chat history, and any skills the goal triggers."""
        parts = []
        if self.memory is not None:
            hits = self.memory.recall(text)
            if hits:
                lines = [
                    f"- {h.text} (source: {h.source}{', STALE: check before relying on it' if h.stale else ''})"
                    for h in hits
                ]
                parts.append("Known facts (accepted, use only if relevant):\n" + "\n".join(lines))
            else:
                parts.append("Known facts: none match. If the answer needs a fact you do not have, say you do not know.")
        if session is not None:
            parts.append(session.render())  # empty string when there is no history yet
        if self.skills is not None:
            for skill in self.skills.select(text):
                body = self.skills.body(skill)
                if body:  # None: the file changed after approval, or fails the scan. It does not load.
                    parts.append(f"Skill {skill.name}:\n{body}")
        return "\n\n".join(p for p in parts if p)

    REMEMBER = re.compile(r"^remember\s*[:,]?\s+(.+)$", re.IGNORECASE | re.DOTALL)

    FORGET = re.compile(r"^forget\s+#?(\d{1,12})\s*$", re.IGNORECASE)  # bounded: a huge id must not overflow the database

    def _remember_command(self, text: str) -> Reply | None:
        """'remember <fact>' and 'forget #<id>' are your own commands. Nothing else touches memory."""
        if self.memory is None:
            return None
        match = self.REMEMBER.match(text)
        if match:
            try:
                entry = self.memory.write(match.group(1), source="user", author="user")
            except MemoryFull as exc:
                return Reply("", "memory", "rejected", str(exc))
            return Reply("", "memory", "done", f"Saved. I will use it when it is relevant (#{entry.id}).")
        match = self.FORGET.match(text)
        if match:
            item = int(match.group(1))
            gone = self.memory.exists(item)
            if gone:
                self.on_forget("memory_forget_started", item)  # first: no line, no delete
                self.memory.forget(item)
                self.on_forget("memory_forgotten", item)
            words = "Forgotten. It is gone from memory." if gone else "No fact with that number."
            return Reply("", "memory", "done" if gone else "rejected", words)
        return None

    DELETE = re.compile(r"^delete\s+(.+)$", re.IGNORECASE | re.DOTALL)
    DELETE_ALLOWED = frozenset({"fs.delete"})

    def _delete_command(self, text: str) -> Reply | None:
        """'delete <path>' is a tier-3 action. It goes only through the gateway, which asks you first.

        The first send creates a pending approval and nothing is deleted. After you approve that
        exact action, sending the command again runs it once. Deny, or no answer, blocks it.
        """
        match = self.DELETE.match(text)
        if match is None:
            return None
        path = match.group(1).strip()
        task_id, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
        self.store.create_task(task_id, trace_id, "", "gateway")  # message text is not kept here
        self.store.save_plan(task_id, ["Read the request", "Ask the gateway to delete (tier 3)", "Reply"])
        self.store.set_state(task_id, "running")
        self._mark(task_id, 0, "done")
        self._mark(task_id, 1, "running")
        try:
            self.gateway.call(task_id, "fs.delete", {"path": path}, self.DELETE_ALLOWED)
        except NeedsApproval:
            self._mark(task_id, 1, "done")
            self._mark(task_id, 2, "done")
            self.store.set_state(task_id, "needs_approval", "waiting for the user's approval")
            words = (
                f"Waiting for your approval to delete {path!r}. Approve this exact delete in pending approvals, "
                "then send the command again."
            )
            return Reply(task_id, "gateway", "needs_approval", words, plan=self._plan_lines(task_id))
        except Denied as exc:
            self._mark(task_id, 1, "failed")
            self._mark(task_id, 2, "done")
            self.store.set_state(task_id, "rejected", str(exc))
            return Reply(task_id, "gateway", "rejected", f"Not deleted. Reason: {exc}", plan=self._plan_lines(task_id))
        except OSError as exc:
            self._mark(task_id, 1, "failed")
            self._mark(task_id, 2, "done")
            self.store.set_state(task_id, "failed", type(exc).__name__)
            return Reply(task_id, "gateway", "failed", f"Not deleted: {type(exc).__name__}", plan=self._plan_lines(task_id))
        self._mark(task_id, 1, "done")
        self._mark(task_id, 2, "done")
        self.store.set_state(task_id, "done")
        return Reply(task_id, "gateway", "done", f"Deleted {path!r} from your sandbox.", plan=self._plan_lines(task_id))

    def _tool_request(self, task_id: str, request: TaskRequest, ask: ToolRequest) -> Reply:
        """A specialist asked for a tool. The gateway decides: this task's allow-list, the hooks, then approval."""
        self._mark(task_id, 0, "done")
        self._mark(task_id, 1, "done")
        self._mark(task_id, 2, "skipped")
        self._mark(task_id, 3, "skipped")
        try:
            self.gateway.call(task_id, ask.tool, dict(ask.args), request.tools_requestable)
        except NeedsApproval:
            self._mark(task_id, 4, "done")
            self.store.set_state(task_id, "needs_approval", "waiting for the user's approval")
            words = (
                f"Waiting for your approval: {ask.tool} {ask.args['path']!r}. Approve this exact action in "
                "pending approvals, then send the request again."
            )
            return Reply(task_id, request.to, "needs_approval", words, plan=self._plan_lines(task_id))
        except Denied as exc:
            self._mark(task_id, 4, "done")
            self.store.set_state(task_id, "rejected", str(exc))
            return Reply(task_id, request.to, "rejected", f"Not done. Reason: {exc}", plan=self._plan_lines(task_id))
        except OSError as exc:
            self._mark(task_id, 4, "done")
            self.store.set_state(task_id, "failed", type(exc).__name__)
            return Reply(task_id, request.to, "failed", f"Not done: {type(exc).__name__}", plan=self._plan_lines(task_id))
        self._mark(task_id, 2, "done")
        self._mark(task_id, 3, "done")
        self._mark(task_id, 4, "done")
        self.store.set_state(task_id, "done")
        return Reply(task_id, request.to, "done", f"Done: {ask.tool} {ask.args['path']!r}.", plan=self._plan_lines(task_id))

    def _plan_lines(self, task_id: str) -> tuple[str, ...]:
        return tuple(f"[{s['state']}] {s['title']}" for s in self.store.get_plan(task_id))

    def model_for(self, name: str) -> ModelAdapter:
        if isinstance(self.models, Mapping):
            return self.models[name]
        return self.models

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
                tools_requestable=frozenset({"fs.delete"}),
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

    def handle(self, message: str, session: ChatSession | None = None) -> Reply:
        with remote.scope(self.remote_folder, self.remote_gate):  # every model call in this turn runs under this user's gate
            return self._handle(message, session)

    def _handle(self, message: str, session: ChatSession | None = None) -> Reply:
        session = session if session is not None else self.session
        text = (message or "").strip()
        if not text:
            return Reply("", "", "rejected", "Say something and I will help.")
        saved = self._remember_command(text)
        if saved is not None:
            return saved
        deleted = self._delete_command(text)
        if deleted is not None:
            return deleted

        name = self.route(text)
        task_id, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
        self.store.create_task(task_id, trace_id, "", name)  # message text is not kept here: conversations hold it
        request = self.request_for(task_id, trace_id, name, text)
        apply_step = "Apply writes through the gateway" if name == "coder" else "No writes needed"
        titles = ["Read the goal", f"{name} specialist drafts output", apply_step, "Run checks", "Send reply"]
        self.store.save_plan(task_id, titles)
        self.store.set_state(task_id, "running")

        self._mark(task_id, 0, "done")
        self._mark(task_id, 1, "running")
        result: SpecialistResult | None = None
        error = ""
        model = self.model_for(name)
        try:
            result = self.specialists[name].run(request, model, self.rules, self._extra(text, session))
        except ContractError as exc:
            error = f"bad output: {exc}"
        except Exception as exc:  # a model failure must never crash Core
            error = f"model error: {type(exc).__name__}"

        if result is not None and result.tool_request is not None:
            return self._tool_request(task_id, request, result.tool_request)

        write_errors: list[str] = []
        if result is None or result.status != "ok":
            self._mark(task_id, 1, "failed")
            self._mark(task_id, 2, "skipped")
            self._mark(task_id, 3, "skipped")
        else:
            self._mark(task_id, 1, "done")
            if name == "coder":
                self._mark(task_id, 2, "running")
                self.store.set_state(task_id, "evaluating")
                write_errors = self._apply(task_id, request, result)
                self._mark(task_id, 2, "failed" if write_errors else "done")
            else:
                self._mark(task_id, 2, "done")
            self._mark(task_id, 3, "running")

        verdict = judge(result, error, request, self.gateway.sandbox, write_errors)
        if result is not None and result.status == "ok":
            self._mark(task_id, 3, "done" if verdict.passed else "failed")
        state = "done" if verdict.passed else "failed"
        self.store.set_state(task_id, state, "; ".join(verdict.reasons))
        self._mark(task_id, 4, "done")
        words = self._words(name, result, verdict)
        if getattr(model, "last_route", None) == "cloud":
            # The local model did not answer, so the cloud did. Say so, every time; it is not silent.
            words += " (Answered by the cloud model, because the local model was not available.)"
        if session is not None:
            session.add("user", text)
            session.add("assistant", words)
        return Reply(
            task_id=task_id,
            specialist=name,
            state=state,
            text=words,
            checks=tuple(f"{c.ref} {'pass' if c.passed else 'fail'}: {c.name}" for c in verdict.checks),
            plan=tuple(f"[{s['state']}] {s['title']}" for s in self.store.get_plan(task_id)),
        )

    def recover(self) -> list[str]:
        """On start, mark unfinished tasks. Re-running them is Phase 3 work, not this slice."""
        ids = []
        for task in self.store.unfinished():
            self.store.set_state(task["id"], "interrupted", "found unfinished on restart; not re-run")
            ids.append(task["id"])
        return ids

    def _mark(self, task_id: str, idx: int, state: str) -> None:
        self.store.set_step(task_id, idx, state)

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
