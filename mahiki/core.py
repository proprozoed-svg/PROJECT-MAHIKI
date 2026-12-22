"""MAHIKI Core: one chat message in, a plan run step by step, checked result, one reply out.

Core is the only part that speaks to the user. Specialists return summaries, Core applies
writes through the gateway, the evaluator decides pass or fail, and Core writes the words.
"""
from __future__ import annotations

import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field

from .adapters import ModelAdapter
from .context import ChatSession
from .contracts import Acceptance, ContractError, SpecialistResult, TaskRequest
from .evaluator import Verdict, judge
from .gateway import Denied, ToolGateway
from .memory import UNSURE_BELOW_DEFAULT, Entry, Memory, parse_entry_id, safe_field, safe_text
from .skills import SkillRegistry
from .specialists import SPECIALISTS, Specialist
from .store import TaskStore

CODE_WORDS = re.compile(r"\b(code|function|python|script|program|class|bug|fix)\b", re.IGNORECASE)
CODER_OUTPUT = "solution.py"
MAX_FLAGGED = 10  # unsure facts remembered for follow-up answers in this session


def _day(created: float) -> str:
    """Date only, for prompts. Full provenance comes from 'why did you remember'."""
    if not created:
        return "on an unknown date"
    return time.strftime("%Y-%m-%d", time.gmtime(created))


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
        unsure_below: float = UNSURE_BELOW_DEFAULT,
    ) -> None:
        if not 0.0 <= unsure_below <= 1.0:
            raise ValueError(f"unsure_below must be from 0 to 1, got {unsure_below!r}")
        self.memory = memory
        self.unsure_below = unsure_below  # config: recalled facts under this confidence are flagged, not stated
        self.last_unsure: list[Entry] = []  # low-confidence facts used for the last answer, shown with their source
        self.flagged_ids: list[int] = []  # unsure facts from earlier turns, by id; re-read before each use
        self.store = store
        self.gateway = gateway
        self.models = models  # one model for all, or a map by specialist name
        self.specialists = specialists or SPECIALISTS
        self.rules = rules  # loaded once per session; put first in every prompt
        self.session = session
        self.skills = skills
        self.last_recalled: list = []  # facts used for the previous answer, for 'why did you remember'

    def _extra(self, text: str) -> str:
        """Per-task context: stored facts, compacted chat history, and any skills the goal triggers."""
        parts = []
        self.last_unsure = []
        if self.memory is not None:
            hits = self.memory.recall(text)
            self.last_recalled = hits
            sure = [h for h in hits if not h.unsure(self.unsure_below)]
            self.last_unsure = [h for h in hits if h.unsure(self.unsure_below)]
            if sure:
                lines = [
                    f"- {safe_text(h.text)} (source: {safe_field(h.source)}, saved {_day(h.created)},"
                    f" confidence {h.confidence:.0%})"
                    for h in sure
                ]
                parts.append("Known facts (accepted, use only if relevant):\n" + "\n".join(lines))
            if self.last_unsure:
                lines = [
                    f"- {safe_text(h.text)} (source: {safe_field(h.source)}, confidence {h.confidence:.0%})"
                    for h in self.last_unsure
                ]
                parts.append(
                    "Unsure facts (below the confidence bar): do not state these as fact. "
                    "Say you are not sure and name the source.\n" + "\n".join(lines)
                )
            if not sure:
                parts.append("Known facts: none match. If the answer needs a fact you do not have, say you do not know.")
        if self.session is not None:
            parts.append(self.session.render())  # empty string when there is no history yet
        if self.skills is not None:
            for skill in self.skills.select(text):
                parts.append(f"Skill {skill.name}:\n{self.skills.body(skill)}")
        return "\n\n".join(p for p in parts if p)

    REMEMBER = re.compile(r"^remember\s*[:,]?\s+(.+)$", re.IGNORECASE | re.DOTALL)

    def _remember_command(self, text: str) -> Reply | None:
        """'remember <fact>' is your own statement, so it is accepted at once. Nothing else is saved automatically."""
        match = self.REMEMBER.match(text)
        if not match or self.memory is None:
            return None
        entry = self.memory.write(match.group(1), source="user", author="user")
        return Reply("", "memory", "done", f"Saved. I will use it when it is relevant (#{entry.id}).")

    # Only the explicit question about memory. Any other sentence goes to the model as usual.
    WHY = re.compile(
        r"^(?:why (?:did|do) you remember|where did you (?:get|learn) (?:that|this|it))"
        r"\s*(?:(?:that|this|it)\s*)?(?:#(\d+))?\s*[?.!]*$",
        re.IGNORECASE,
    )

    def _why_command(self, text: str) -> Reply | None:
        """'why did you remember ...' shows where each stored fact came from. Nothing is sent to a model."""
        match = self.WHY.match(text.strip())
        if not match or self.memory is None:
            return None
        digits = match.group(1)
        if digits is not None:
            entry_id = parse_entry_id(digits)
            entry = self.memory.provenance(entry_id) if entry_id is not None else None
            lines = [entry.why()] if entry else [f"There is no stored fact #{digits[:20]}."]
        elif self.last_recalled:
            # Read each fact again: one deleted since the last answer must not be explained.
            current = [self.memory.provenance(h.id) for h in self.last_recalled]
            lines = [e.why() for e in current if e is not None]
            if not lines:
                lines = ["The fact I used for my last answer was deleted since."]
        else:
            lines = ["I did not use any stored fact for my last answer."]
        return Reply("", "memory", "done", "\n".join(lines))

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
        saved = self._remember_command(text)
        if saved is not None:
            return saved
        explained = self._why_command(text)
        if explained is not None:
            return explained

        name = self.route(text)
        task_id, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
        self.store.create_task(task_id, trace_id, text, name)
        request = self.request_for(task_id, trace_id, name, text)
        apply_step = "Apply writes through the gateway" if name == "coder" else "No writes needed"
        titles = ["Read the goal", f"{name} specialist drafts output", apply_step, "Run checks", "Send reply"]
        self.store.save_plan(task_id, titles)
        self.store.set_state(task_id, "running")

        self._mark(task_id, 0, "done")
        self._mark(task_id, 1, "running")
        result: SpecialistResult | None = None
        error = ""
        try:
            result = self.specialists[name].run(request, self.model_for(name), self.rules, self._extra(text))
        except ContractError as exc:
            error = f"bad output: {exc}"
        except Exception as exc:  # a model failure must never crash Core
            error = f"model error: {type(exc).__name__}"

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
        words = self._with_unsure_note(words)
        if self.session is not None:
            self.session.add("user", text)
            self.session.add("assistant", words)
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

    def _with_unsure_note(self, words: str) -> str:
        """Local, no model call. The note goes first, so the warning is read before any answer that repeats the fact.

        Facts from earlier turns are kept by id and re-read each time, so a deleted, raised or duplicate fact
        never gets a stale note.
        """
        current = list(self.last_unsure)
        current_ids = {h.id for h in current}
        repeated: list[Entry] = []
        kept: list[int] = []
        if self.memory is not None:
            for entry_id in self.flagged_ids:
                if entry_id in current_ids:
                    continue
                fresh = self.memory.still_unsure(entry_id, self.unsure_below)
                if fresh is None:
                    continue
                kept.append(entry_id)
                if fresh.text.lower() in words.lower():
                    repeated.append(fresh)
        self.flagged_ids = (kept + [h.id for h in current])[-MAX_FLAGGED:]
        shown = current + repeated
        if not shown:
            return words
        lines = [
            f"Not sure about this part. I only have {safe_text(h.text)} (from {safe_field(h.source)}, "
            f"confidence {h.confidence:.0%}, below my {self.unsure_below:.0%} bar). "
            "Please check it before you rely on it."
            for h in shown
        ]
        return "\n".join(part for part in [*lines, words] if part)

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
