# Integration: merge order and wiring

How the open PRs fit together, and the lines that connect them in `mahiki/service.py`.
Nothing here merges to `main`. Each part lands through its own PR.

## Merge order

1. **PR #14** (`claude/backend-users-tasks`): users, tasks, the base this branch sits on.
2. **PR #16** (this branch): egress allow-list, skill approval and scanner, rate limits and caps,
   policy file, safe mode, credit ledger, cloud route, audit chain with a signed head, clock rules.
3. **PR #18** (`claude/notify`): family alerts (SMS, WhatsApp, calls). Its `queue_selftest` is the
   queue load test; `python -m mahiki task selftest` runs it. This branch's `selftest` is the 20-probe
   safety check (`python -m mahiki selftest`). Keep both names.
4. **PR #19** (`claude/thermal-limiter`): thermal limiter, model gate, route hint. Its queue locking
   (lease owner, kill-switch transaction, approval expiry) is the newer version and is kept.
5. **Backend branch** (`claude/backend-init-on-tasks`): emits `approval_locked` through
   `Service.on_urgent`. Not merged yet; merge after 4.

The reference integration (1 to 4 together, 866 tests) is `claude/integration-local`. It is local only.

## Wiring lines in `Service.__init__`

```python
self.notify = NotifyService(root, self.background, clock=clock, resolve_user=self._user_id_by_name)
self.background.on_finish = self.notify.on_task_finished          # a task ended: summary alert
self.on_urgent = self.notify.on_urgent_event                      # approval_needed, kill_switch, approval_locked
self.background.on_urgent = self.on_urgent
self.workspaces.on_low = self.notify.enqueue                      # credit low balance, once a day
self.alert_hook = self._thermal_alert                             # thermal critical: one note an hour
self.worker.idle_hook = self.run_due_jobs                         # daily credit report, once a day
```

`_thermal_alert` returns True only when a note was queued. The journal records whether it was.

## Notes for whoever merges

- `URGENT_KINDS` in `notify_store.py` lists every urgent kind. A kind missing there is refused.
  Each urgent kind needs an English and a Hindi template in `notify_templates.py`.
- Tests set `MAHIKI_AUDIT_KEY` in `tests/__init__.py`, so no test writes to a real config folder.
- The queue self-test raises the per-minute cap for its own process only. The live cap stays at 30.
- Known limit: a forward clock jump across a server restart cannot be told from a real day.
- The audit head key is a local secret. Anyone who can read it can forge a head. It stops casual
  and partial edits, not a local attacker with full access.
