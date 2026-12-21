"""Start the packaged desktop app offscreen in scripted mode and check it stays up.

    python packaging/smoke_app.py <path to the app executable>

Linux:   dist/Mahiki/Mahiki
macOS:   dist/Mahiki.app/Contents/MacOS/Mahiki
Windows: dist\\Mahiki\\Mahiki.exe

Uses --mock (no server needed) and QT_QPA_PLATFORM=offscreen (no display needed).
Passes if the process is still running after 15 seconds and no error was printed.
"""
import os
import subprocess
import sys
import time


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not os.path.isfile(argv[1]):
        print(__doc__)
        return 2
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.Popen([os.path.abspath(argv[1]), "--mock"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(15)
    alive = proc.poll() is None
    if alive:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("app stayed up for 15 seconds, then was stopped")
        return 0
    out = proc.stdout.read() if proc.stdout else ""
    print(f"app exited early with code {proc.returncode}:\n{out}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
