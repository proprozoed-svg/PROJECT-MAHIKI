"""Shared setup for the queue proofs: a store, a fake workspace registry, a worker with a fake desktop."""
import sys, tempfile, threading
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from mahiki.background import BackgroundStore, BackgroundWorker, validate_new_task
from mahiki.desktop import DesktopTools, FakeBackend
from mahiki.journal import Journal


class FakeWorkspaces:
    def __init__(self, root):
        self.root = Path(root)
        self.journals = {}
        self.locks = {}

    def journal_for(self, uid):
        return self.journals.setdefault(uid, Journal(self.root / uid / "journal.jsonl"))

    def file_lock(self, uid):
        return self.locks.setdefault(uid, threading.Lock())


def setup(backend=None, desktop_dry_run=False):
    tmp = tempfile.mkdtemp()
    store = BackgroundStore(Path(tmp) / "bg.sqlite")
    ws = FakeWorkspaces(tmp)
    backend = backend or FakeBackend(["Editor - notes.txt"])
    worker = BackgroundWorker(store, ws, desktop=DesktopTools(backend, dry_run=desktop_dry_run))
    return store, ws, worker, backend


def new(store, owner, body):
    return store.create(owner, validate_new_task(body))
