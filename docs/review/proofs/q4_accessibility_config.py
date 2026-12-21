"""Proof: desktop.json rejects the "accessibility" key that the docs and the X11 backend ask for,
so screen.read_tree can never be turned on (fails closed, but the docs are wrong and the path is untested)."""
import json, tempfile
from pathlib import Path
import q_common  # noqa: F401  (sets sys.path)
from mahiki.desktop_x11 import ConfigError, load_config

p = Path(tempfile.mkdtemp()) / "desktop.json"
p.write_text(json.dumps({"enabled": True, "dry_run": True, "apps": {}, "accessibility": True}))
try:
    load_config(p)
    print("PASS (accessibility key accepted)")
except ConfigError as exc:
    print("FAIL (config refuses its own documented key):", exc)
