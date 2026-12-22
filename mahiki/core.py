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
from .contracts import Acceptance, ContractError, SpecialistResult, TaskRequest, ToolRequest
from .evaluator import Verdict, judge
from .gateway import Denied, NeedsApproval, ToolGateway
from . import remote
from .memory import (
    PENDING,
    UNSURE_BELOW_DEFAULT,
    Entry,
    Memory,
    parse_entry_id,
    safe_field,
    safe_text,
)
from .skills import SkillRegistry
from .specialists import SPECIALISTS, Specialist
from .store import TaskStore

CODE_WORDS = re.compile(r"\b(code|function|python|script|program|class|bug|fix)\b", re.IGNORECASE)
CODER_OUTPUT = "solution.py"
STALE_NOTE = ", STALE: check before relying on it"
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
        remote_folder=None,
        remote_gate=None,
        unsure_below: float = UNSURE_BELOW_DEFAULT,
    ) -> None:
        if not 0.0 <= unsure_below <= 1.0:
            raise ValueError(f"unsure_below must be from 0 to 1, got {unsure_below!r}")
        self.remote_folder = remote_folder  # the user's folder: cloud calls are scoped to it, or refused
        self.remote_gate = remote_gate  # built by the workspace with the user's policy and safe mode
        self.memory = memory
        self.unsure_below = unsure_below  # config: recalled facts under this confidence are flagged, not stated
        self.last_unsure: list[Entry] = []  # low-confidence facts used for the last answer, shown with their source
        self.flagged_ids: list[int] = []  # unsure facts from earlier turns, by id; re-read before each use
        self.last_recalled: list[Entry] = []  # facts used for the previous answer, for 'why did you remember'
        self.store = store
        self.gateway = gateway
        self.models = models  # one model for all, or a map by specialist name
        self.specialists = specialists or SPECIALISTS
        self.rules = rules  # loaded once per session; put first in every prompt
        self.session = session
        self.skills = skills

    def _extra(self, text: str, speaker: str = "user", session: ChatSession | None = None) -> str:
        """Per-task context: stored facts, compacted chat history, and any skills the goal triggers.

        Stored facts and the owner's history go only to the owner's turns.
        """
        session = session if session is not None else self.session
        parts = []
        # Reset before the speaker check: a guest's turn must never carry over the owner's just-used facts.
        self.last_unsure = []
        if self.memory is not None and speaker == "user":
            hits = self.memory.recall(text)
            self.last_recalled = hits
            sure = [h for h in hits if not h.unsure(self.unsure_below)]
            self.last_unsure = [h for h in hits if h.unsure(self.unsure_below)]
            if sure:
                lines = [
                    f"- {safe_text(h.text)} (source: {safe_field(h.source)}, saved {_day(h.created)},"
                    f" confidence {h.confidence:.0%}{STALE_NOTE if h.stale else ''})"
                    for h in sure
                ]
                parts.append("Known facts (accepted, use only if relevant):\n" + "\n".join(lines))
            if self.last_unsure:
                lines = [
                    f"- {safe_text(h.text)} (source: {safe_field(h.source)}, confidence {h.confidence:.0%}"
                    f"{STALE_NOTE if h.stale else ''})"
                    for h in self.last_unsure
                ]
                parts.append(
                    "Unsure facts (below the confidence bar): do not state these as fact. "
                    "Say you are not sure and name the source.\n" + "\n".join(lines)
                )
            if not sure:
                parts.append("Known facts: none match. If the answer needs a fact you do not have, say you do not know.")
        if session is not None and speaker == "user":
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
        """'remember <fact>' and 'forget #<id>'. Health and money wait for a yes; credentials are refused."""
        if self.memory is None:
            return None
        match = self.REMEMBER.match(text)
        if match:
            try:
                entry = self.memory.write(match.group(1), source="user", author="user")
            except ValueError as exc:  # CredentialRefused and MemoryFull too; the messages never repeat the text
                return Reply("", "memory", "rejected", f"Not saved: {exc}.")
            if entry.status == PENDING:
                return Reply(
                    "", "memory", "held",
                    f"Held, not saved yet. This looks like health or money. Say 'yes #{entry.id}' to keep it"
                    f" or 'no #{entry.id}' to drop it.",
                )
            return Reply("", "memory", "done", f"Saved. I will use it when it is relevant (#{entry.id}).")
        match = self.FORGET.match(text)
        if match:
            gone = self.memory.forget(int(match.group(1)))
            words = "Forgotten. It is gone from memory." if gone else "No fact with that number."
            return Reply("", "memory", "done" if gone else "rejected", words)
        return None

    CONSENT = re.compile(r"^(yes|no)\s*#(\d+)\s*[.!]*$", re.IGNORECASE)
    PENDING_LIST = re.compile(r"^(?:what(?:'s| is) waiting|pending(?: facts)?|waiting)\s*[?.!]*$", re.IGNORECASE)

    def _consent_command(self, text: str, speaker: str = "user") -> Reply | None:
        """'yes #N' or 'no #N' answers a held sensitive fact. Only the owner can answer, and only held facts."""
        match = self.CONSENT.match(text.strip())
        if not match or self.memory is None:
            return None
        entry_id = parse_entry_id(match.group(2))
        if entry_id is None:
            return Reply("", "memory", "rejected", "That is not a fact number.")
        try:
            answered = self.memory.consent(entry_id, match.group(1).lower() == "yes", answered_by=speaker)
        except PermissionError:
            return Reply("", "memory", "rejected", "Only the owner can answer that.")
        if not answered:
            return Reply("", "memory", "done", f"Nothing is waiting under #{entry_id}.")
        return Reply("", "memory", "done", "Kept it." if match.group(1).lower() == "yes" else "Dropped it.")

    def _pending_command(self, text: str) -> Reply | None:
        """'what is waiting' lists held facts, so you can answer them."""
        if self.memory is None or not self.PENDING_LIST.match(text.strip()):
            return None
        held = self.memory.pending()
        if not held:
            return Reply("", "memory", "done", "Nothing is waiting for your answer.")
        lines = [f"#{e.id} {safe_text(e.text)}: say 'yes #{e.id}' or 'no #{e.id}'" for e in held]
        return Reply("", "memory", "done", "\n".join(lines))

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

    CORRECT = re.compile(r"^correct\s+#(\d+)\s*(?:to\s+|:\s*)(.+)$", re.IGNORECASE | re.DOTALL)
    WRONG = re.compile(r"^(?:that|this)\s*(?:'s|is)\s+wrong\s*#(\d+)\b\s*(.*)$", re.IGNORECASE | re.DOTALL)
    UNDO = re.compile(r"^undo\s+#(\d+)\s*$", re.IGNORECASE)

    def _correction_command(self, text: str) -> Reply | None:
        """'correct #N to ...', 'that is wrong #N' and 'undo #N'. Old versions are kept, so each change can be undone."""
        if self.memory is None:
            return None
        for pattern, action in ((self.CORRECT, "correct"), (self.WRONG, "wrong"), (self.UNDO, "undo")):
            match = pattern.match(text)
            if match:
                break
        else:
            return None
        entry_id = parse_entry_id(match.group(1))
        if entry_id is None:
            return Reply("", "memory", "rejected", "That is not a valid fact number.")
        try:
            if action == "correct":
                new = self.memory.correct(entry_id, match.group(2))
                if new.status == "accepted":
                    msg = (f"Corrected #{entry_id}. The new wording is #{new.id}: {safe_text(new.text)}. "
                           "The old wording is kept, so you can undo this.")
                elif new.status == PENDING:
                    msg = (f"Held, not changed yet. Say 'yes #{new.id}' to keep the correction or 'no #{new.id}'"
                           f" to drop it. #{entry_id} stays in use until then.")
                else:
                    msg = (f"Saved the correction as #{new.id}, but it is not in use yet "
                           f"(it needs your OK or a second source). #{entry_id} stays in use until then.")
            elif action == "wrong":
                entry = self.memory.contradict(entry_id)  # the reason text is not stored: it can carry a secret
                msg = f"Marked #{entry_id} as wrong. I will not use it, and you can undo this."
            else:
                entry = self.memory.undo(entry_id)
                msg = f"Undid the last change to #{entry_id}. It now reads: {safe_text(entry.text)}."
        except KeyError:
            return Reply("", "memory", "rejected", f"There is no stored fact #{entry_id}.")
        except (LookupError, ValueError, PermissionError) as exc:
            return Reply("", "memory", "rejected", str(exc).capitalize() + ".")
        return Reply("", "memory", "done", msg)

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

    def handle(self, message: str, session: ChatSession | None = None, speaker: str = "user") -> Reply:
        """Only the owner ('user') gets memory, chat history and commands. Anyone else is answered as a plain chat, and
        sees and saves no memory."""
        with remote.scope(self.remote_folder, self.remote_gate):  # every model call in this turn runs under this user's gate
            return self._handle(message, session, speaker)

    def _handle(self, message: str, session: ChatSession | None, speaker: str) -> Reply:
        session = session if session is not None else self.session
        text = (message or "").strip()
        if not text:
            return Reply("", "", "rejected", "Say something and I will help.")
        self.last_unsure = []  # nothing carries over, also when this turn breaks before _extra runs
        if speaker == "user":  # commands are the owner's only
            for command in (self._remember_command, self._consent_command, self._pending_command, self._why_command,
                            self._correction_command, self._delete_command):
                reply = command(text)
                if reply is not None:
                    return reply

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
        model = None
        try:
            model = self.model_for(name)
            result = self.specialists[name].run(request, model, self.rules, self._extra(text, speaker, session))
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
        if speaker == "user":  # the note names stored facts, also ones from the owner's earlier turns
            words = self._with_unsure_note(words)
        if session is not None and speaker == "user":  # a guest's turn never enters the owner's history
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
