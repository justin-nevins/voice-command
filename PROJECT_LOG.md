# Voice Command Project Log

## 2026-09-22 - Doris speech inventory and Nanosamur.ai comparison

- Read-only investigation confirmed active local small/CPU/int8 dictation with Groq transcript cleanup; separate large-v3 local API and Deepgram Nova-3 recording transcriber also run on Doris. The hotkey service uses its own small model.
- Doris has Ryzen AI Max+ 395 / Radeon 8060S AMD graphics. Nanosamur.ai's supplied NVIDIA Compose evaluator is not a direct hardware fit; its default medium Whisper is not an established accuracy upgrade over the existing large-v3 option.
- Verified source boundaries: Community Edition lacks workflow execution/webhook delivery services. Current realtime source has a CPU path, but full-stack AMD operation remains untested.
- Commands/checks: systemd user state, process inventory, hardware/PCI inventory, Docker container listing, current Python source, local Whisper health/OpenAPI, pinned upstream Compose/docs/provider source review. No speech service changed and no audio benchmark ran.
- Detailed report: `/home/justin/projects/nexmem/docs/research/2026-09-22-doris-speech-nanosamurai.md`.
- Open: establish raw accuracy/latency baselines, verify large-v3 effective precision (startup environment names are ignored by installed server package), identify API consumers, and test whisper.cpp Vulkan compatibility before a full platform pilot.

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

## 2026-04-10 - Hotkey Relocation

User-reported behavior:

- Page Up / Page Down / End hotkeys interfere with document navigation because pressing them moves the cursor or scroll position before dictation starts.
- Preferred replacement cluster is right-side modifier keys, with `Fn` acceptable only if the system can actually see it as an input event.

Changes made:

- Replaced the default hotkeys in `voice_command.py` with less disruptive right-side keys:
  - dictate: `KEY_RIGHTALT`
  - summarize: `KEY_RIGHTCTRL`
  - prompt: `KEY_MENU`
- Added environment overrides:
  - `VOICE_COMMAND_DICTATE_KEY`
  - `VOICE_COMMAND_SUMMARIZE_KEY`
  - `VOICE_COMMAND_PROMPT_KEY`
- Added startup logging so the service prints the active hotkey bindings on launch.
- Updated `README.md` to document the new defaults and note that `Fn` often is not exposed to `evdev` on Linux.

Verification:

- `/home/justin/projects/voice-command/venv/bin/python -m py_compile /home/justin/projects/voice-command/voice_command.py /home/justin/projects/voice-command/detect_key.py` passed.

Open follow-up:

- Need one live test to confirm `Right Alt`, `Right Ctrl`, and `Menu/Application` do not trigger unwanted UI behavior in the user's current apps.
- If the user still wants `Fn`, run `detect_key.py` and confirm whether that keyboard firmware exposes an `evdev` key event for it.

## 2026-04-10 - Hotkey Test Status

User test results:

- `Right Alt` dictate hotkey is working and is the primary path the user cares about.
- `Right Ctrl` summarize hotkey is functional.
- `Menu/Application` prompt hotkey does not currently return output.

Decision:

- Do not investigate prompt mode yet. Leave the prompt-button issue for a later pass when the user has time to test further.

Open follow-up:

- When revisiting prompt mode, start by checking whether recording triggers on `KEY_MENU`, then inspect service logs for the prompt-builder path and any Groq/API timeout or output issues.

## 2026-04-21 - Clipboard Mode Delivery Fix

User-reported behavior:

- Dictation text is correct on the clipboard and manual `Ctrl+V` paste works.
- Auto-delivery produces corrupted gibberish in Telegram and Claude Code.

Investigation:

- `journalctl --user -u voice-command --since '2 hours ago' --no-pager` showed the long failing dictation was transcribed and polished correctly, then delivered as `Typed via ydotool fallback`, then copied cleanly to the clipboard.
- Current `VOICE_COMMAND_OUTPUT_MODE=clipboard` behavior was still auto-typing text with `ydotool` before copying to the clipboard, which explains why manual paste was correct while live typing was corrupted in some apps.
- Local `wtype` man page confirms it supports modifier/key sequences (`-M`, `-k`, `-m`), which is sufficient for a real paste chord like `Ctrl+V`.

Changes made:

- Changed clipboard mode to copy first, then attempt a real paste shortcut through `wtype` instead of synthetic text typing through `ydotool`.
- Added `VOICE_COMMAND_PASTE_SHORTCUT` with default `ctrl+v`.
- Added `VOICE_COMMAND_AUTO_PASTE` so clipboard copy can be left manual when desired.
- Limited mandatory startup tool checks so `ydotool` is only required for non-clipboard typing mode.

Verification:

- `/home/justin/projects/voice-command/venv/bin/python -m py_compile /home/justin/projects/voice-command/voice_command.py` passed.

Open follow-up:

- User should test the default `ctrl+v` auto-paste path in Telegram and Claude Code.
- If a specific app wants `Ctrl+Shift+V` instead, set `VOICE_COMMAND_PASTE_SHORTCUT=ctrl+shift+v`.
