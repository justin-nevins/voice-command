#!/usr/bin/env python3
"""Voice-to-text dictation for Wayland. Page Up = dictate, Page Down = summarize, End = prompt builder."""

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import requests
import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
import evdev
from evdev import ecodes

# Config
SAMPLE_RATE = 16000
POLISH_TIMEOUT = 3  # seconds

# Key mappings (evdev keycodes)
DICTATE_KEY = ecodes.KEY_PAGEUP
SUMMARIZE_KEY = ecodes.KEY_PAGEDOWN
PROMPT_KEY = ecodes.KEY_END

KEY_NAMES = {
    DICTATE_KEY: "Page Up (dictate)",
    SUMMARIZE_KEY: "Page Down (summarize)",
    PROMPT_KEY: "End (prompt)",
}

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
audio_data = []
model = None
active_mode = "dictate"  # "dictate", "summarize", or "prompt"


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


def load_model():
    global model
    print("Loading Whisper model...", flush=True)
    model = WhisperModel("small", device="cpu", compute_type="int8")
    print("Ready! Page Up = dictate, Page Down = summarize, End = prompt builder.", flush=True)


def start_recording():
    global recording, audio_data
    audio_data = []
    recording = True
    print("🎤 Recording...", flush=True)

    def callback(indata, frames, time, status):
        if recording:
            audio_data.append(indata.copy())

    stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype=np.float32,
        callback=callback,
        device=None
    )
    stream.start()

    while recording:
        sd.sleep(100)

    stream.stop()
    stream.close()


def stop_recording():
    global recording
    recording = False


def type_text(text: str, keyboard_dev=None):
    """Type text into the focused window using wl-clipboard + wtype (Wayland-native)."""
    # Ungrab keyboard so simulated keypresses reach the desktop
    if keyboard_dev:
        try:
            keyboard_dev.ungrab()
        except Exception:
            pass

    try:
        # Copy text to clipboard
        proc = subprocess.Popen(
            ["wl-copy", "--"],
            stdin=subprocess.PIPE
        )
        proc.communicate(input=text.encode("utf-8"), timeout=2)

        # Small delay for clipboard to settle
        time.sleep(0.1)

        # Paste via ydotool (simulates Ctrl+V at kernel level)
        subprocess.run(
            ["ydotool", "key", "ctrl+v"],
            timeout=2, stderr=subprocess.DEVNULL
        )
        print("📋 Pasted", flush=True)

    except Exception as e:
        print(f"⚠️ Paste failed: {e}", flush=True)

    # Re-grab keyboard
    if keyboard_dev:
        time.sleep(0.1)
        try:
            keyboard_dev.grab()
        except Exception:
            pass


keyboard_device_ref = None  # set in main()

def transcribe_and_type():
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

    segments, _ = model.transcribe(wav_path, language="en")
    text = " ".join(seg.text.strip() for seg in segments).strip()

    Path(wav_path).unlink()

    if text:
        print(f"📝 Raw: {text}", flush=True)
        if active_mode == "summarize":
            print("🧠 Summarize mode", flush=True)
            final = summarize_text(text)
        elif active_mode == "prompt":
            print("🛠️ Prompt builder mode", flush=True)
            final = build_prompt(text)
        else:
            final = polish_text(text)
        print(f"📝 Final: {final}", flush=True)
        type_text(final, keyboard_dev=keyboard_device_ref)
    else:
        print("(No speech detected)", flush=True)


def find_keyboard_device():
    """Find the keyboard input device for evdev."""
    devices = [evdev.InputDevice(path) for path in evdev.list_devices()]
    keyboards = []
    for dev in devices:
        caps = dev.capabilities(verbose=False)
        if ecodes.EV_KEY in caps:
            keys = caps[ecodes.EV_KEY]
            if ecodes.KEY_A in keys and ecodes.KEY_Z in keys:
                keyboards.append(dev)

    if not keyboards:
        print("No keyboard device found!", flush=True)
        print("Make sure you're in the 'input' group: sudo usermod -aG input $USER", flush=True)
        print("Then log out and back in (or use: newgrp input)", flush=True)
        sys.exit(1)

    if len(keyboards) > 1:
        import select
        print("Multiple keyboards found. Press any key to auto-detect...", flush=True)
        while True:
            r, _, _ = select.select([kb.fd for kb in keyboards], [], [], 10)
            if not r:
                detected_path = keyboards[0].path
                break
            for kb in keyboards:
                if kb.fd in r:
                    detected_path = kb.path
                    break
            else:
                continue
            break

        # Close all devices and reopen the detected one fresh
        for kb in keyboards:
            kb.close()
        return evdev.InputDevice(detected_path)

    return keyboards[0]


def main():
    if not GROQ_API_KEY:
        print("Error: GROQ_API_KEY environment variable is not set.")
        print()
        print("Get a free API key at https://console.groq.com/keys")
        print("Then run:  export GROQ_API_KEY=your_key_here")
        sys.exit(1)

    # Check for Wayland tools
    for tool in ["wl-copy", "wl-paste", "wtype"]:
        if not any((Path(d) / tool).exists() for d in os.environ.get("PATH", "").split(":")):
            print(f"Error: {tool} not found. Install: sudo apt install wl-clipboard wtype")
            sys.exit(1)

    load_model()

    global keyboard_device_ref
    keyboard_dev = find_keyboard_device()
    keyboard_device_ref = keyboard_dev
    print(f"Keyboard: {keyboard_dev.name}", flush=True)

    # Grab the keyboard so we can intercept hotkeys without them reaching the desktop.
    # We re-emit all non-hotkey events through a virtual keyboard (UInput) so normal
    # typing is unaffected.
    global recording, active_mode

    hotkeys = {DICTATE_KEY, SUMMARIZE_KEY, PROMPT_KEY}
    held_key = None

    ui = evdev.UInput.from_device(keyboard_dev, name="voice-command-passthrough")
    keyboard_dev.grab()

    try:
        for event in keyboard_dev.read_loop():
            # Pass through everything except our hotkeys
            if event.type != ecodes.EV_KEY:
                ui.write_event(event)
                ui.syn()
                continue

            if event.code not in hotkeys:
                ui.write_event(event)
                ui.syn()
                continue

            # Ignore key repeat events (value=2)
            if event.value == 2:
                continue

            if event.value == 1 and not recording:  # Key down
                held_key = event.code
                if event.code == SUMMARIZE_KEY:
                    active_mode = "summarize"
                elif event.code == PROMPT_KEY:
                    active_mode = "prompt"
                else:
                    active_mode = "dictate"
                threading.Thread(target=start_recording, daemon=True).start()

            elif event.value == 0 and recording and event.code == held_key:  # Key up
                held_key = None
                stop_recording()
                threading.Thread(target=transcribe_and_type, daemon=True).start()

    except KeyboardInterrupt:
        print("\nBye!")
    except PermissionError:
        print("Permission denied reading keyboard device.", flush=True)
        print("Add yourself to the input group: sudo usermod -aG input $USER", flush=True)
        print("Then: newgrp input", flush=True)
        sys.exit(1)
    finally:
        try:
            keyboard_dev.ungrab()
        except Exception:
            pass
        ui.close()


if __name__ == "__main__":
    main()
