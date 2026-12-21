"""Ready-made entries for a scheduled backup: cron, launchd (macOS) and Windows Task Scheduler.

This module only builds text. It installs nothing, runs nothing and writes no file. Paste the entry
for your system yourself. Scheduled backups are not encrypted: a scheduler cannot ask for a passphrase.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from xml.sax.saxutils import escape

TIME_RE = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
EVERY = ("daily", "weekly")
LABEL = "com.mahiki.backup"
TASK_NAME = "MAHIKI-Backup"


def parse_time(text: str) -> tuple[int, int]:
    match = TIME_RE.fullmatch(text or "")
    if not match:
        raise ValueError("time must be HH:MM on a 24-hour clock, for example 02:30")
    return int(match[1]), int(match[2])


def _backup_args(dest: str, keep: int) -> list[str]:
    return ["-m", "mahiki", "backup", "--to", dest, "--keep", str(keep)]


def render_cron(python: str, repo: str, dest: str, keep: int, hour: int, minute: int, every: str) -> str:
    weekday = "*" if every == "daily" else "0"  # cron: 0 is Sunday
    command = " ".join(shlex.quote(a) for a in [python, *_backup_args(dest, keep)])
    return f"{minute} {hour} * * {weekday} cd {shlex.quote(repo)} && {command}"


def render_launchd(python: str, repo: str, dest: str, keep: int, hour: int, minute: int, every: str,
                   home: str | None = None) -> str:
    calendar = f"<key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer>"
    if every == "weekly":
        calendar = "<key>Weekday</key><integer>0</integer>" + calendar  # launchd: 0 is Sunday
    args = [python, *_backup_args(dest, keep)]
    arg_xml = "".join(f"<string>{escape(a)}</string>" for a in args)
    env_xml = ""
    if home:
        env_xml = (
            "<key>EnvironmentVariables</key><dict>"
            f"<key>MAHIKI_HOME</key><string>{escape(home)}</string></dict>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>'
        f"<key>Label</key><string>{LABEL}</string>"
        f"<key>ProgramArguments</key><array>{arg_xml}</array>"
        f"<key>WorkingDirectory</key><string>{escape(repo)}</string>"
        f"<key>StartCalendarInterval</key><dict>{calendar}</dict>"
        f"{env_xml}"
        "</dict></plist>\n"
    )


def render_schtasks(python: str, repo: str, dest: str, keep: int, hour: int, minute: int, every: str,
                    home: str | None = None) -> str:
    schedule = "/SC DAILY" if every == "daily" else "/SC WEEKLY /D SUN"
    set_home = f'set MAHIKI_HOME={home} && ' if home else ""
    inner = (f'cd /d \\"{repo}\\" && {set_home}\\"{python}\\" -m mahiki backup '
             f'--to \\"{dest}\\" --keep {keep}')
    return (f'schtasks /Create /TN {TASK_NAME} {schedule} /ST {hour:02d}:{minute:02d} '
            f'/TR "cmd /c {inner}"')


def render_all(python: str, repo: Path, dest: str, keep: int, time_text: str, every: str,
               home: str | None = None) -> dict[str, str]:
    if every not in EVERY:
        raise ValueError("every must be daily or weekly")
    if keep < 1:
        raise ValueError("keep must be at least 1")
    hour, minute = parse_time(time_text)
    repo_path = str(repo)
    return {
        "cron (Linux, or macOS with cron)": render_cron(python, repo_path, dest, keep, hour, minute, every),
        "launchd (macOS): save as ~/Library/LaunchAgents/com.mahiki.backup.plist, then load it":
            render_launchd(python, repo_path, dest, keep, hour, minute, every, home),
        "Windows Task Scheduler (run in a Command Prompt)":
            render_schtasks(python, repo_path, dest, keep, hour, minute, every, home),
    }
