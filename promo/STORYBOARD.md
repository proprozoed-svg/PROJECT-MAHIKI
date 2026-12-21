# Mahiki skills promo: storyboard

Status: PREVIEW. `site/index.html` is an animated HTML storyboard. It is not a final render.
Length: 26 s loop. Frame: 16:9. Dark theme. Lead with db-pentest and the cross-agent tools.

| Scene | Time | On screen | Voice-over / caption |
|---|---|---|---|
| 1 | 0-5 s | Title "Skills that check their own work", chip "11 of 11 gates pass" | Skills that check their own work. Built and tested on real code. |
| 2 | 5-11 s | db-pentest: 3 probes flip FAIL to PASS on PR #14 | Attack your own database before users do. 22 probes. Your checkout only. |
| 3 | 11-17 s | Terminal types `git -C repo reset --hard`, then "blocked: git-reset-hard" | agent-guard stops the command that wipes your work. |
| 4 | 17-22 s | Five agent chips: Claude Code, Codex, Cursor, Gemini CLI, Copilot | One rules file. Five coding agents. |
| 5 | 22-26 s | Install lines, branch names, "Not on PyPI yet" | Pick one. Run it on Monday. |

## Claims on screen, and where each comes from
- 11 of 11 gates: `gates/title_qa.md` (staged-3d-video pipeline run on `promo_title.json`).
- FAIL to PASS on PR #14 (redact-coverage, planted-trigger, file-perms): db-pentest baseline and with-fixes reports on claude/db-pentest-skill.
- 22 probes: db-pentest README table.
- git -C reset --hard blocked: agent-guard fix on claude/cross-agent-skills, 26 tests.
- Five agents: README support notes. Only Claude Code gets the automatic hook. The others follow SKILL.md by instruction.

## Final render (not done here)
- Blender is not installed here, so there is no 3D render. The staged pipeline's `blender_build.py` has not been run.
- For a real clip: record the terminal and install steps with a screen recorder, then cut scenes 1-5 in ffmpeg at 1920x1080, 30 fps, and add a voice-over.
- Or ask for a 3D title and hero, which needs Blender 3.6 or newer and a run of `blender -b -P blender_build.py`.
- The HTML page can also be screen-recorded as-is if a video file is enough.

## Not claimed
- agent-rules and agent-handoff have no measured before and after. They appear only as feature lines.
- The brag skill is not used. The two real "brag" skills found (Ni-Bu, mohitagw15856) log career wins and do not make videos.
