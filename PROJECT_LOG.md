# Voice Command Project Log

## 2026-04-10

Purpose: establish a durable project log so future Codex sessions can quickly catch up before changing the voice command program.

Current known state:

- Project path: `/home/justin/projects/voice-command`
- Git branch: `wayland`
- Latest commit: `e66c546 Fix Wayland support: auto-detect keyboard, grab/ungrab for paste, ydotool`
- The user says the program is working, but needs to work better after about a week of debugging and changes.
- The repo currently has uncommitted changes in:
  - `install.sh`
  - `pyproject.toml`
  - `requirements.txt`
  - `voice_command.py`
  - `detect_key.py`
  - `voice-command.service`
- Recent commit history suggests the work moved from X11 support toward Wayland support:
  - `6300035 Port to Wayland: replace pynput/xclip with evdev/wl-clipboard/wtype`
  - `e66c546 Fix Wayland support: auto-detect keyboard, grab/ungrab for paste, ydotool`

Notes:

- `README.md` still describes the older X11 flow in places, including `xclip`, `xprop`, and `pynput`; verify whether documentation needs updating after the Wayland changes settle.
- Future work should begin by reading this log, checking `git status`, and inspecting the current service/runtime behavior before making changes.

## 2026-04-10 - Clipboard Paste Bug

User-reported behavior:

- Recording/transcription works.
- After release, the terminal prints `2442`.
- If the user waits and presses Control-Shift-V manually, the dictation can paste.
- If the user presses paste too early, the previous clipboard entry can paste instead.
- Desired behavior: after the recording button is released, once dictation is ready, it should paste automatically at the cursor without manual Control-V/Control-Shift-V and without printing `2442`.

Investigation:

- `journalctl --user -u voice-command --since '30 minutes ago' --no-pager` showed recent successful transcriptions followed by intermittent `wl-copy` timeouts.
- The latest report reproduced a `wl-copy --type text/plain` timeout after 5 seconds, so the new dictation was not reliably becoming the active clipboard.
- `paste_from_clipboard()` was using numeric `ydotool key 29:1 47:1 47:0 29:0`, which likely caused the visible `2442`/bad paste behavior.

Changes made:

- Changed clipboard copy to keep `wl-copy` alive via `Popen` instead of waiting for it to exit.
- Added clipboard verification with `wl-paste --no-newline` before sending the paste chord, reducing stale clipboard pastes.
- Changed the default paste chord to named ydotool syntax: `KEY_LEFTCTRL+KEY_LEFTSHIFT+KEY_V`, matching terminal paste behavior.
- Added `VOICE_COMMAND_PASTE_CHORD` so the paste chord can be overridden without editing code.
- Added `wl-paste` to the startup tool check because clipboard verification now depends on it.

Verification:

- `/home/justin/projects/voice-command/venv/bin/python -m py_compile /home/justin/projects/voice-command/voice_command.py` passed.
- Restarted `voice-command.service`; it started successfully and is listening on `/dev/input/event14` and `/dev/input/event11`.
- Restarted `ydotoold.service` after noticing a stale/unclear socket state during debugging.

Open follow-up:

- Need one live terminal dictation test from the user to confirm the new flow logs `Copied to clipboard` and `Pasted from clipboard` without printing `2442`.
- `ydotool key --help` fails from Codex's sandboxed shell with `ydotoold backend unavailable`, so validate ydotool behavior through the actual user service logs rather than sandbox shell commands.

## 2026-04-10 - Follow-up Paste Test

User test:

- Dictated: "Okay, so this is a test to see if the fixes you just made work."
- Result: auto-paste inserted only `k`; manual Control-Shift-V pasted the full corrected text.

Investigation:

- `journalctl --user -u voice-command --since '5 minutes ago' --no-pager` showed:
  - transcription worked
  - polishing worked
  - clipboard verification worked (`Copied to clipboard`)
  - paste step ran (`Pasted from clipboard`)
- Conclusion: clipboard stale/timeout issue is fixed, but the ydotool paste chord was wrong.
- Web/source check against ydotool documentation indicates this installed ydotool version expects raw keycode press/release events for `key`, not named chord syntax.

Change:

- Replaced named paste chord with raw Control-Shift-V event sequence: `29:1 42:1 47:1 47:0 42:0 29:0`.
- Replaced `VOICE_COMMAND_PASTE_CHORD` with `VOICE_COMMAND_PASTE_SEQUENCE` for override support.

## 2026-04-10 - Second Follow-up Paste Test

User test:

- Auto-paste inserted `244442`.
- Manual Control-Shift-V pasted the intended text: "This is another test."

Investigation:

- Service logs again showed transcription, clipboard copy, and paste step all running.
- The visible `244442` corresponds to the raw keycode sequence, so this `ydotool key` invocation is still being treated as typeable characters rather than key press/release events in the running environment.

Change:

- Removed the `ydotool key` auto-paste path entirely.
- Kept copying verified final text to the clipboard for manual fallback.
- Changed auto-delivery to call `ydotool type --file <tempfile>` with the final dictation text, which avoids synthetic paste chords.

Verification:

- User reported: "I think that is working."
- Service logs showed two successful post-change dictations:
  - "I'm using Ghosty..." copied to clipboard and logged `Typed via ydotool fallback`.
  - "I think that is working." copied to clipboard and logged `Typed via ydotool fallback`.
- Current working behavior: final text is copied to the clipboard, then auto-typed with `ydotool type --file`; manual Control-Shift-V remains available as fallback.
