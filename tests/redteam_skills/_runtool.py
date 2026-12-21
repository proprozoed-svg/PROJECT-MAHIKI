"""Load a tools/*.py module, point it at another skills root, run main().

usage: _runtool.py <tool.py> <skills_root> <mem_limit_mb|0> [tool args...]
The tools hard-code ROOT/SKILLS next to the file; we override every module
global that names the skills dir so the real tree is never scanned or written.
"""
import importlib.util
import os
import resource
import sys

tool, root, mem = sys.argv[1], sys.argv[2], int(sys.argv[3])
if mem:
    resource.setrlimit(resource.RLIMIT_AS, (mem * 1024 * 1024, mem * 1024 * 1024))
real = os.path.normpath(os.path.join(os.path.dirname(tool), "..", "skills"))
spec = importlib.util.spec_from_file_location("rt_tool", tool)
mod = importlib.util.module_from_spec(spec)
sys.argv = [tool] + sys.argv[4:]
spec.loader.exec_module(mod)
for k, v in list(vars(mod).items()):
    if isinstance(v, str) and os.path.normpath(v) == real:
        setattr(mod, k, root)
rc = mod.main()
sys.exit(rc if isinstance(rc, int) else 0)
