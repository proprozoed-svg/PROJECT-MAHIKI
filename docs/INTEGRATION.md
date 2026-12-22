# Integration: merge order and wiring

How the open PRs fit together, and the lines that connect them in `mahiki/service.py`.
Nothing here merges to `main`. Each part lands through its own PR.

## Merge order

The parts no longer merge one after another by hand: the pieces of PRs #13, #14, #16, #17, #18, #19, #23, #24,
#26, #31 and #35 are joined and
tested together on `claude/project-thread-7fvhs4`. Merging the branches with git alone is not safe. It leaves
no conflict marker at these places, and each one turned a protection off without an error:

- `ToolGateway.__init__` set the policy twice, the second time to `None`, so `policy.json` and safe mode did nothing.
- Two `safe_mode_*` definitions read different files, so `safe-mode on` reported ON and stopped nothing.
- Two `doctor` commands stopped the command line from starting. The money and switches check is now `mahiki health`.
- A chat approval stored its conversation in the time field, so no approval ever matched.
- The thermal limiter was set on the shared model, but each user now has their own copy, so chats ignored the limit.
- `load_config` came from two modules, and the later import hid the model settings.

- PR #31 compared the admin key it was started with, so a rotated-out key still passed a ban and the entry gate.

`tests/test_combined.py`, `tests/test_thermal.py`, `tests/test_defence.py` and `tests/test_alerts_reach_owner.py`
hold these rules. The desktop app (PRs #15, #20, #25) sends the headers this server asks for: `X-Device-Key`
always, and `X-Entry-Passphrase` when the entry gate is on.
`mahiki task selftest` is the queue load test (`queue_selftest.py`); `mahiki selftest` is the 20-probe safety check.

### After it: the memory pull requests

Order: #36 (where a fact came from), then #40 (corrections and undo), then #41 (saying "not sure"). These three were
tested together. #38 (consent for sensitive facts) stays out until its security check is clear. It then goes between
#40 and #41, and #41 needs a new check after that.

- They conflict with this branch in `mahiki/memory.py` and `mahiki/core.py`. The rule for confirming a fact is already
  here, copied from #36. Take the rest of #36 around it, and keep this branch's per-user cap (`MAX_MEMORY_ENTRIES`),
  its `clock`, the `check_same_thread=False` connection and the `refuse_planted` call.
- #43 (one daily digest per person) builds on the family alerts, which are already here. It comes after this branch too.
- When #38 is joined: in `Core._extra`, `self.last_unsure = []` must run before the check of who is speaking.
  Otherwise a guest can see the owner's last "not sure" note.

## Wiring lines in `Service.__init__`

```python
self.notify = NotifyService(root, self.background, clock=clock, resolve_user=self._user_id_by_name)
self.background.on_finish = self.notify.on_task_finished          # a task ended: summary alert
self.on_urgent = self.notify.on_urgent_event                      # approval_needed, kill_switch, approval_locked
self.background.on_urgent = self.on_urgent
self.workspaces.on_low = self.notify.enqueue                      # credit low balance, once a day
self.alert_hook = self.notify.thermal_alert                       # thermal critical: one note an hour
self.worker.idle_hook = self.run_due_jobs                         # daily credit report, once a day
```

The listeners of the task queue run after its lock is released. The intrusion alert is set by `serve`:
`service.on_alert = lambda event: _owner_alert(service, event)`.

`thermal_alert` returns True only when a note was queued. The journal records whether it was.

## Notes for whoever merges

- `URGENT_KINDS` in `notify_store.py` lists every urgent kind. A kind missing there is refused.
  Each urgent kind needs an English and a Hindi template in `notify_templates.py`.
- Tests set `MAHIKI_AUDIT_KEY` in `tests/__init__.py`, so no test writes to a real config folder.
- The queue self-test raises the per-minute cap for its own process only. The live cap stays at 30.
- Known limit: a forward clock jump across a server restart cannot be told from a real day.
- The audit head key is a local secret. Anyone who can read it can forge a head. It stops casual
  and partial edits, not a local attacker with full access.
