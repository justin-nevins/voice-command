#!/usr/bin/env python3
"""Voice-to-text dictation for Wayland."""

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from dotenv import load_dotenv
load_dotenv(Path(__file__).parent / ".env")

import requests
import numpy as np
import sounddevice as sd
import evdev
from evdev import ecodes

# Config
SAMPLE_RATE = 16000
POLISH_TIMEOUT = 3  # seconds
WHISPER_MODEL_SIZE = "small"
OUTPUT_MODE = os.environ.get("VOICE_COMMAND_OUTPUT_MODE", "clipboard").lower()
CLIPBOARD_VERIFY_TIMEOUT = 2.0
YDOTOOL_KEY_DELAY_MS = os.environ.get("VOICE_COMMAND_YDOTOOL_KEY_DELAY_MS", "1")
PASTE_SHORTCUT = os.environ.get("VOICE_COMMAND_PASTE_SHORTCUT", "ctrl+v")
TERMINAL_PASTE_SHORTCUT = os.environ.get("VOICE_COMMAND_TERMINAL_PASTE_SHORTCUT", "ctrl+shift+v")
TERMINAL_CLASS_PATTERNS = tuple(
    p.strip().lower()
    for p in os.environ.get(
        "VOICE_COMMAND_TERMINAL_CLASSES",
        "wezterm,ghostty,kitty,alacritty,xterm,konsole,urxvt,terminator,tilix,foot,gnome-terminal,contour,tabby,hyper,st-256color",
    ).split(",")
    if p.strip()
)
AUTO_PASTE = os.environ.get("VOICE_COMMAND_AUTO_PASTE", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}

def _detect_wayland() -> bool:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    sock = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
    if runtime and (Path(runtime) / sock).exists():
        return True
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"

IS_WAYLAND = _detect_wayland()

# Groq config
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = "llama-3.1-8b-instant"
GROQ_MODEL_LARGE = "llama-3.3-70b-versatile"

# Filler words to remove locally (fast, no API needed)
FILLER_WORDS = {
    "um", "uh", "er", "ah", "like", "you know", "i mean", "sort of",
    "kind of", "basically", "actually", "literally", "right", "okay so",
    "so yeah", "yeah so", "i guess", "well"
}

# State
recording = False
active_mode = "dictate"  # "dictate", "summarize", or "prompt"
recording_stop_event = None
state_lock = threading.Lock()
typing_lock = threading.Lock()
last_type_time = 0.0
target_window_id = ""  # X11 window id captured at PTT press, used to retarget paste


def parse_hotkey(name: str, default_code: int) -> int:
    """Resolve an evdev key name or numeric code from the environment."""
    raw_value = os.environ.get(name, "").strip()
    if not raw_value:
        return default_code

    normalized = raw_value.upper()
    if normalized.isdigit():
        return int(normalized)
    if not normalized.startswith("KEY_"):
        normalized = f"KEY_{normalized}"

    code = getattr(ecodes, normalized, None)
    if code is None:
        print(
            f"Warning: {name}={raw_value!r} is not a known evdev key; using {ecodes.KEY[default_code]}.",
            flush=True,
        )
        return default_code
    return code


# Key mappings (evdev keycodes)
# Default to right-side modifier/menu keys so dictation doesn't move the cursor in documents.
DICTATE_KEY = parse_hotkey("VOICE_COMMAND_DICTATE_KEY", ecodes.KEY_RIGHTALT)
SUMMARIZE_KEY = parse_hotkey("VOICE_COMMAND_SUMMARIZE_KEY", ecodes.KEY_RIGHTCTRL)
PROMPT_KEY = parse_hotkey("VOICE_COMMAND_PROMPT_KEY", ecodes.KEY_MENU)

KEY_NAMES = {
    DICTATE_KEY: f"{ecodes.KEY[DICTATE_KEY]} (dictate)",
    SUMMARIZE_KEY: f"{ecodes.KEY[SUMMARIZE_KEY]} (summarize)",
    PROMPT_KEY: f"{ecodes.KEY[PROMPT_KEY]} (prompt)",
}


def local_preprocess(text: str) -> str:
    """Fast local cleanup before sending to Groq."""
    if not text:
        return text

    # Remove filler words (case insensitive)
    result = text
    for filler in sorted(FILLER_WORDS, key=len, reverse=True):
        pattern = re.compile(r'\b' + re.escape(filler) + r'\b', re.IGNORECASE)
        result = pattern.sub('', result)

    # Clean up multiple spaces
    result = re.sub(r'\s+', ' ', result).strip()

    # Clean up punctuation issues
    result = re.sub(r'\s+([.,!?])', r'\1', result)
    result = re.sub(r'([.,!?])\1+', r'\1', result)

    # Capitalize first letter
    if result:
        result = result[0].upper() + result[1:]

    return result


def polish_text(text: str) -> str:
    """Clean up transcribed text using Groq. Falls back to local preprocessing."""
    preprocessed = local_preprocess(text)

    if len(preprocessed.split()) < 5:
        return preprocessed

    try:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": "Fix grammar and punctuation only. Never change the meaning, add words, remove words, or rephrase. Keep the speaker's exact wording. Output only the corrected text."
                    },
                    {"role": "user", "content": f"Rewrite this with correct grammar: {preprocessed}"}
                ],
                "temperature": 0.0,
                "max_tokens": 200,
            },
            timeout=POLISH_TIMEOUT,
        )
        if response.status_code == 200:
            result = response.json()["choices"][0]["message"]["content"].strip()
            if result and len(result) < len(preprocessed) * 2:
                if not result.startswith("```") and not result.startswith("1.") and not result.startswith("-"):
                    lower_result = result.lower()
                    response_starts = ["i'd", "i can", "i will", "i would", "i'm happy", "sure,", "of course", "certainly"]
                    is_response = any(lower_result.startswith(rs) for rs in response_starts)
                    if not is_response:
                        print(f"✨ Polished", flush=True)
                        return result
            print(f"⚠️ Groq output suspicious, using local", flush=True)
    except requests.Timeout:
        print(f"⏱️ Groq timeout", flush=True)
    except Exception as e:
        print(f"⚠️ Groq error: {e}", flush=True)

    return preprocessed


def summarize_text(text: str) -> str:
    """Summarize spoken thoughts into clear, concise text using Groq."""
    preprocessed = local_preprocess(text)

    try:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": GROQ_MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a concise summarizer. The user spoke their thoughts aloud "
                            "and you need to distill them into clear, well-written text. "
                            "Preserve the core meaning and intent but make it concise and articulate. "
                            "Remove rambling, repetition, and filler. Output ONLY the summarized text, "
                            "nothing else. Do not add introductions or commentary."
                        ),
                    },
                    {"role": "user", "content": f"Summarize this spoken text:\n\n{preprocessed}"},
                ],
                "temperature": 0.3,
                "max_tokens": 300,
            },
            timeout=5,
        )
        if response.status_code == 200:
            result = response.json()["choices"][0]["message"]["content"].strip()
            if result:
                print(f"✨ Summarized", flush=True)
                return result
        print(f"⚠️ Groq summary failed, using polish", flush=True)
    except requests.Timeout:
        print(f"⏱️ Groq timeout on summary", flush=True)
    except Exception as e:
        print(f"⚠️ Groq error: {e}", flush=True)

    return polish_text(text)


def build_prompt(text: str) -> str:
    """Turn spoken intent into a well-structured Claude prompt using Groq 70B."""
    preprocessed = local_preprocess(text)

    try:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": GROQ_MODEL_LARGE,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a prompt engineer. The user will describe what they want to accomplish "
                            "by speaking aloud. Turn their spoken intent into a well-structured prompt "
                            "optimized for Claude (Anthropic).\n\n"
                            "Follow these principles:\n"
                            "- Use direct, imperative language (\"Write...\", \"Create...\", \"Analyze...\")\n"
                            "- Be specific about the task, constraints, and expected output format\n"
                            "- Include relevant context the user implied but didn't state explicitly\n"
                            "- Use XML tags like <context>, <requirements>, <output_format> when the "
                            "prompt benefits from clear structure\n"
                            "- Add constraints that prevent common failure modes (e.g. \"Do not include...\", "
                            "\"Keep it under...\", \"Focus only on...\")\n"
                            "- If the user's intent implies a role, set it at the top "
                            "(e.g. \"You are a senior backend engineer...\")\n\n"
                            "Output ONLY the prompt. No commentary, no explanation, no preamble."
                        ),
                    },
                    {"role": "user", "content": f"Turn this into a Claude prompt:\n\n{preprocessed}"},
                ],
                "temperature": 0.4,
                "max_tokens": 1500,
            },
            timeout=10,
        )
        if response.status_code == 200:
            result = response.json()["choices"][0]["message"]["content"].strip()
            if result:
                print(f"✨ Prompt built", flush=True)
                return result
        print(f"⚠️ Groq prompt build failed, using polish", flush=True)
    except requests.Timeout:
        print(f"⏱️ Groq timeout on prompt build", flush=True)
    except Exception as e:
        print(f"⚠️ Groq error: {e}", flush=True)

    return polish_text(text)


whisper_model = None

def load_model():
    """Load faster-whisper model into memory."""
    global whisper_model
    from faster_whisper import WhisperModel
    print(f"Loading faster-whisper ({WHISPER_MODEL_SIZE})...", flush=True)
    whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
    print("Whisper model loaded.", flush=True)
    print(
        "Ready! Hold the configured hotkeys to dictate, summarize, or build a prompt.",
        flush=True,
    )


def start_recording(stop_event: threading.Event, mode: str):
    global recording
    audio_data = []
    print("🎤 Recording...", flush=True)

    def callback(indata, frames, time, status):
        if not stop_event.is_set():
            audio_data.append(indata.copy())
        if status:
            print(f"Audio status: {status}", flush=True)

    try:
        stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype=np.float32,
            callback=callback,
            device=None,
        )
        stream.start()
    except Exception as e:
        with state_lock:
            recording = False
        print(f"Audio input failed: {e}", flush=True)
        return

    while not stop_event.is_set():
        sd.sleep(100)

    stream.stop()
    stream.close()
    with state_lock:
        recording = False
    threading.Thread(
        target=transcribe_and_type,
        args=(audio_data, mode),
        daemon=True,
    ).start()


def stop_recording():
    global recording_stop_event
    if recording_stop_event is not None:
        recording_stop_event.set()


def type_text(text: str, keyboard_dev=None):
    """Deliver dictated text using the configured output mode."""
    global last_type_time
    with typing_lock:
        now = time.monotonic()
        if now - last_type_time < 0.75:
            print("Skipping duplicate type within cooldown window", flush=True)
            return
        last_type_time = now

        if OUTPUT_MODE == "clipboard":
            deliver_via_clipboard(text)
            return

        try:
            subprocess.run(
                ["wtype", "--", text],
                check=True,
                timeout=max(5, len(text) // 20 + 2),
                stderr=subprocess.PIPE,
            )
            print("Typed text", flush=True)
        except subprocess.CalledProcessError as e:
            stderr = e.stderr.decode("utf-8", errors="ignore").strip()
            if "virtual keyboard protocol" in stderr:
                print("wtype unsupported by compositor, falling back to ydotool typing", flush=True)
                type_with_ydotool(text)
            else:
                print(f"⚠️ Typing failed: {stderr}", flush=True)
        except Exception as e:
            print(f"⚠️ Typing failed: {e}", flush=True)

def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard (Wayland or X11)."""
    return _copy_wayland(text) if IS_WAYLAND else _copy_x11(text)


def _copy_wayland(text: str) -> bool:
    try:
        proc = subprocess.Popen(
            ["wl-copy", "--type", "text/plain"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()

        deadline = time.monotonic() + CLIPBOARD_VERIFY_TIMEOUT
        last_error = ""
        while time.monotonic() < deadline:
            if proc.poll() is not None and proc.returncode != 0:
                err = proc.stderr.read().decode("utf-8", errors="ignore").strip()
                print(f"⚠️ Clipboard copy failed: {err or f'exit {proc.returncode}'}", flush=True)
                return False

            result = subprocess.run(
                ["wl-paste", "--no-newline"],
                timeout=0.5,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.returncode == 0 and result.stdout.decode("utf-8", errors="replace") == text:
                print("Copied to clipboard", flush=True)
                return True
            last_error = result.stderr.decode("utf-8", errors="ignore").strip()
            time.sleep(0.05)

        if proc.poll() is not None and proc.returncode != 0:
            err = proc.stderr.read().decode("utf-8", errors="ignore").strip()
            print(f"⚠️ Clipboard copy failed: {err or f'exit {proc.returncode}'}", flush=True)
            return False

        print(f"⚠️ Clipboard did not verify before timeout: {last_error or 'clipboard still stale'}", flush=True)
        return False
    except Exception as e:
        print(f"⚠️ Clipboard copy failed: {e}", flush=True)
        return False


def _copy_x11(text: str) -> bool:
    # xclip -in keeps running to OWN the selection (X11 selections are owner-based),
    # so we can't subprocess.run() and wait for it. Spawn detached, write+close stdin,
    # then poll xclip -out to verify the selection took.
    try:
        proc = subprocess.Popen(
            ["xclip", "-selection", "clipboard", "-in"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()

        deadline = time.monotonic() + CLIPBOARD_VERIFY_TIMEOUT
        last_error = ""
        while time.monotonic() < deadline:
            result = subprocess.run(
                ["xclip", "-selection", "clipboard", "-out"],
                timeout=0.5,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.returncode == 0 and result.stdout.decode("utf-8", errors="replace") == text:
                print("Copied to clipboard", flush=True)
                return True
            last_error = result.stderr.decode("utf-8", errors="ignore").strip()
            time.sleep(0.05)

        print(f"⚠️ Clipboard did not verify before timeout: {last_error or 'clipboard still stale'}", flush=True)
        return False
    except Exception as e:
        print(f"⚠️ Clipboard copy failed: {e}", flush=True)
        return False


def send_notification(text: str):
    """Show a short desktop notification with clipboard status."""
    preview = text if len(text) <= 120 else text[:117] + "..."
    try:
        subprocess.run(
            ["notify-send", "-a", "Voice Command", "Copied to clipboard", preview],
            timeout=2,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def copy_and_notify(text: str):
    """Copy text for manual fallback after automatic delivery."""
    if copy_to_clipboard(text):
        send_notification(text)


def paste_clipboard() -> bool:
    """Paste the current clipboard into the focused app (Wayland or X11)."""
    if not AUTO_PASTE:
        print("Auto-paste disabled; leaving text on clipboard", flush=True)
        return False
    return _paste_wayland() if IS_WAYLAND else _paste_x11()


def _paste_wayland() -> bool:
    if not any((Path(d) / "wtype").exists() for d in os.environ.get("PATH", "").split(":")):
        print("wtype not available; leaving text on clipboard", flush=True)
        return False

    tokens = [token.strip().lower() for token in PASTE_SHORTCUT.split("+") if token.strip()]
    if not tokens:
        print("Invalid paste shortcut; leaving text on clipboard", flush=True)
        return False

    modifiers = {"shift", "capslock", "ctrl", "logo", "win", "alt", "altgr"}
    args = ["wtype"]
    for token in tokens[:-1]:
        if token not in modifiers:
            print(f"Unsupported paste modifier '{token}'; leaving text on clipboard", flush=True)
            return False
        args.extend(["-M", token])
    args.extend(["-k", tokens[-1]])
    for token in reversed(tokens[:-1]):
        args.extend(["-m", token])

    try:
        subprocess.run(
            args,
            check=True,
            timeout=2,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        print(f"Pasted from clipboard via {PASTE_SHORTCUT}", flush=True)
        return True
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or "").strip()
        print(f"⚠️ Auto-paste failed: {stderr or f'exit {e.returncode}'}", flush=True)
    except Exception as e:
        print(f"⚠️ Auto-paste failed: {e}", flush=True)
    return False


def _capture_active_window() -> str:
    """Snapshot the currently-focused X11 window so we can retarget paste later."""
    if IS_WAYLAND:
        return ""
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow"],
            timeout=0.5,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def _window_class(window_id: str) -> str:
    """Return the lowercased WM_CLASS of an X11 window, or '' if unknown."""
    if not window_id:
        return ""
    try:
        result = subprocess.run(
            ["xprop", "-id", window_id, "WM_CLASS"],
            timeout=0.5,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return result.stdout.lower()
    except Exception:
        pass
    return ""


def _is_terminal_window(window_id: str) -> bool:
    cls = _window_class(window_id)
    return any(p in cls for p in TERMINAL_CLASS_PATTERNS)


def _paste_x11() -> bool:
    if not any((Path(d) / "xdotool").exists() for d in os.environ.get("PATH", "").split(":")):
        print("xdotool not available; leaving text on clipboard", flush=True)
        return False

    shortcut = TERMINAL_PASTE_SHORTCUT if _is_terminal_window(target_window_id) else PASTE_SHORTCUT
    tokens = [token.strip() for token in shortcut.split("+") if token.strip()]
    if not tokens:
        print("Invalid paste shortcut; leaving text on clipboard", flush=True)
        return False
    chord = "+".join(tokens)

    # If we captured a window at PTT press, refocus it before sending the paste
    # chord so the keystroke can't land in whatever the user clicked into next.
    if target_window_id:
        args = ["xdotool", "windowactivate", "--sync", target_window_id,
                "key", "--clearmodifiers", chord]
    else:
        args = ["xdotool", "key", "--clearmodifiers", chord]

    try:
        subprocess.run(
            args,
            check=True,
            timeout=2,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        print(f"Pasted from clipboard via {PASTE_SHORTCUT}", flush=True)
        return True
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or "").strip()
        print(f"⚠️ Auto-paste failed: {stderr or f'exit {e.returncode}'}", flush=True)
    except Exception as e:
        print(f"⚠️ Auto-paste failed: {e}", flush=True)
    return False


def deliver_via_clipboard(text: str):
    """Copy text, then try a real paste shortcut without synthetic typing."""
    if copy_to_clipboard(text):
        if not paste_clipboard():
            send_notification(text)


def type_with_ydotool(text: str):
    """Fallback path for compositors that block wtype."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as f:
            f.write(text)
            temp_path = f.name

        result = subprocess.run(
            ["ydotool", "type", "--key-delay", YDOTOOL_KEY_DELAY_MS, "--file", temp_path],
            timeout=max(5, len(text) // 20 + 2),
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            print("Typed via ydotool fallback", flush=True)
            return True
        err = (result.stderr or result.stdout or "").strip()
        print(f"⚠️ ydotool typing failed: {err or f'exit {result.returncode}'}", flush=True)
    except Exception as e:
        print(f"⚠️ ydotool typing failed: {e}", flush=True)
    finally:
        if temp_path:
            Path(temp_path).unlink(missing_ok=True)
    return False


def transcribe_and_type(audio_data, mode: str):
    if not audio_data:
        print("No audio recorded", flush=True)
        return

    audio = np.concatenate(audio_data, axis=0).flatten()

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        wav_path = f.name
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes((audio * 32767).astype(np.int16).tobytes())

    try:
        segments, _ = whisper_model.transcribe(wav_path, beam_size=1, language="en")
        text = " ".join(seg.text.strip() for seg in segments).strip()
    except Exception as e:
        print(f"Whisper error: {e}", flush=True)
        text = ""

    Path(wav_path).unlink(missing_ok=True)

    if text:
        print(f"Raw: {text}", flush=True)
        if mode == "dictate":
            final = polish_text(text) if GROQ_API_KEY else local_preprocess(text)
        elif mode == "polish":
            print("Polish mode", flush=True)
            final = polish_text(text)
        elif mode == "summarize":
            print("Summarize mode", flush=True)
            final = summarize_text(text)
        elif mode == "prompt":
            print("Prompt builder mode", flush=True)
            final = build_prompt(text)
        else:
            final = local_preprocess(text)
        print(f"Final: {final}", flush=True)
        type_text(final)
    else:
        print("(No speech detected)", flush=True)


def find_keyboard_devices():
    """Find physical keyboard input devices for evdev."""
    devices = [evdev.InputDevice(path) for path in evdev.list_devices()]
    keyboards = []
    for dev in devices:
        caps = dev.capabilities(verbose=False)
        if ecodes.EV_KEY in caps:
            keys = caps[ecodes.EV_KEY]
            if (
                ecodes.KEY_A in keys
                and ecodes.KEY_Z in keys
                and "voice-command-passthrough" not in dev.name.lower()
                and "ydotoold virtual device" not in dev.name.lower()
            ):
                keyboards.append(dev)

    if not keyboards:
        print("No keyboard device found!", flush=True)
        print("Make sure you're in the 'input' group: sudo usermod -aG input $USER", flush=True)
        print("Then log out and back in (or use: newgrp input)", flush=True)
        sys.exit(1)

    return keyboards


def main():
    if not GROQ_API_KEY:
        print("Warning: GROQ_API_KEY not set. Polish, summarize, and prompt modes disabled.")
        print("Dictation will still work with local cleanup.")
        print()

    # Check for Wayland tools
    tools = ["wl-copy", "wl-paste"]
    if OUTPUT_MODE != "clipboard":
        tools.append("ydotool")
        tools.append("wtype")
    if any((Path(d) / "notify-send").exists() for d in os.environ.get("PATH", "").split(":")):
        pass
    for tool in tools:
        if not any((Path(d) / tool).exists() for d in os.environ.get("PATH", "").split(":")):
            print(f"Error: {tool} not found.", flush=True)
            sys.exit(1)

    load_model()
    print(f"Output mode: {OUTPUT_MODE}", flush=True)
    print("Hotkeys:", flush=True)
    print(f"  Dictate: {KEY_NAMES[DICTATE_KEY]}", flush=True)
    print(f"  Summarize: {KEY_NAMES[SUMMARIZE_KEY]}", flush=True)
    print(f"  Prompt: {KEY_NAMES[PROMPT_KEY]}", flush=True)

    keyboard_devs = find_keyboard_devices()
    print("Listening on keyboards:", flush=True)
    for dev in keyboard_devs:
        print(f"  {dev.path}: {dev.name}", flush=True)

    global recording, active_mode

    hotkeys = {DICTATE_KEY, SUMMARIZE_KEY, PROMPT_KEY}
    held_device = None
    held_key = None

    try:
        import select
        fd_to_dev = {dev.fd: dev for dev in keyboard_devs}
        while True:
            ready, _, _ = select.select(list(fd_to_dev), [], [])
            for fd in ready:
                dev = fd_to_dev[fd]
                for event in dev.read():
                    if event.type != ecodes.EV_KEY or event.code not in hotkeys:
                        continue

                    if event.value == 2:
                        continue

                    if event.value == 1:
                        with state_lock:
                            if recording:
                                continue
                            recording = True
                            held_device = dev.path
                            held_key = event.code
                            global target_window_id
                            target_window_id = _capture_active_window()
                            if event.code == SUMMARIZE_KEY:
                                active_mode = "summarize"
                            elif event.code == PROMPT_KEY:
                                active_mode = "prompt"
                            else:
                                active_mode = "dictate"
                            global recording_stop_event
                            recording_stop_event = threading.Event()
                            mode = active_mode
                        threading.Thread(
                            target=start_recording,
                            args=(recording_stop_event, mode),
                            daemon=True,
                        ).start()

                    elif (
                        event.value == 0
                        and recording
                        and event.code == held_key
                        and dev.path == held_device
                    ):
                        held_key = None
                        held_device = None
                        stop_recording()

    except KeyboardInterrupt:
        print("\nBye!")
    except PermissionError:
        print("Permission denied reading keyboard device.", flush=True)
        print("Add yourself to the input group: sudo usermod -aG input $USER", flush=True)
        print("Then: newgrp input", flush=True)
        sys.exit(1)
    finally:
        for dev in keyboard_devs:
            try:
                dev.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
