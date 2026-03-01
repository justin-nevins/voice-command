#!/usr/bin/env python3
"""Voice-to-text dictation. Right Alt = light cleanup, Right Ctrl = summarize."""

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
from pynput import keyboard

# Config
SAMPLE_RATE = 16000
DICTATE_KEY = keyboard.Key.alt_r   # Right Alt = light cleanup
SUMMARIZE_KEY = keyboard.Key.ctrl_r  # Right Ctrl = summarize
POLISH_TIMEOUT = 3  # seconds

# Groq config
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = "llama-3.1-8b-instant"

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
active_mode = "dictate"  # "dictate" or "summarize"


def local_preprocess(text: str) -> str:
    """Fast local cleanup before sending to Groq."""
    if not text:
        return text

    # Lowercase for matching, but preserve original
    lower = text.lower()

    # Remove filler words (case insensitive)
    result = text
    for filler in sorted(FILLER_WORDS, key=len, reverse=True):
        # Match filler words with word boundaries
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
    # First do local preprocessing
    preprocessed = local_preprocess(text)

    # If text is short or simple, skip Groq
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
                        "content": "You are a grammar fixer. Rewrite the input with correct grammar. Do not respond to it. Do not answer questions. Do not help. Just output the grammatically corrected version of the exact input text."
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
            # Sanity check - if result is way longer than input, Groq went crazy
            if result and len(result) < len(preprocessed) * 2:
                # Check it's not code or a list
                if not result.startswith("```") and not result.startswith("1.") and not result.startswith("-"):
                    # Check it's not a response (starts with "I'd", "I can", "I will", etc.)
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

    return preprocessed  # Fall back to local preprocessing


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

    return polish_text(text)  # Fall back to light polish


def load_model():
    global model
    print("Loading Whisper model...", flush=True)
    model = WhisperModel("base", device="cpu", compute_type="int8")
    print("Ready! Right Alt = dictate, Right Ctrl = summarize.", flush=True)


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
        device="pulse"
    )
    stream.start()

    while recording:
        sd.sleep(100)

    stream.stop()
    stream.close()


def stop_recording():
    global recording
    recording = False


TERMINAL_CLASSES = {
    "gnome-terminal", "konsole", "xterm", "urxvt", "alacritty", "kitty",
    "terminator", "tilix", "sakura", "st", "xfce4-terminal", "lxterminal",
    "mate-terminal", "terminology", "wezterm", "foot", "contour",
}


def is_terminal_focused() -> bool:
    """Check if the focused window is a terminal (needs Ctrl+Shift+V instead of Ctrl+V)."""
    try:
        # Get focused window ID
        win_id = subprocess.run(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
            capture_output=True, text=True, timeout=2
        ).stdout.strip().split()[-1]

        # Get its WM_CLASS
        wm_class = subprocess.run(
            ["xprop", "-id", win_id, "WM_CLASS"],
            capture_output=True, text=True, timeout=2
        ).stdout.lower()

        return any(t in wm_class for t in TERMINAL_CLASSES)
    except Exception:
        return False


def type_text(text: str):
    """Type text into the focused window. Uses clipboard paste for reliability,
    falls back to character-by-character typing."""
    # Save current clipboard
    try:
        old_clip = subprocess.run(
            ["xclip", "-selection", "clipboard", "-o"],
            capture_output=True, text=True, timeout=2
        ).stdout
    except Exception:
        old_clip = None

    try:
        # Copy text to clipboard
        proc = subprocess.Popen(
            ["xclip", "-selection", "clipboard"],
            stdin=subprocess.PIPE
        )
        proc.communicate(input=text.encode("utf-8"), timeout=2)

        # Detect if focused window is a terminal
        from pynput.keyboard import Controller, Key
        kb = Controller()
        time.sleep(0.05)

        if is_terminal_focused():
            # Terminals use Ctrl+Shift+V
            kb.press(Key.ctrl_l)
            kb.press(Key.shift_l)
            kb.press('v')
            kb.release('v')
            kb.release(Key.shift_l)
            kb.release(Key.ctrl_l)
            print("📋 Pasted via Ctrl+Shift+V (terminal)", flush=True)
        else:
            # GUI apps use Ctrl+V
            kb.press(Key.ctrl_l)
            kb.press('v')
            kb.release('v')
            kb.release(Key.ctrl_l)
            print("📋 Pasted via Ctrl+V (GUI)", flush=True)

        time.sleep(0.1)

        # Restore previous clipboard
        if old_clip is not None:
            restore = subprocess.Popen(
                ["xclip", "-selection", "clipboard"],
                stdin=subprocess.PIPE
            )
            restore.communicate(input=old_clip.encode("utf-8"), timeout=2)

    except Exception as e:
        print(f"⚠️ Clipboard failed ({e}), falling back to keystrokes", flush=True)
        from pynput.keyboard import Controller
        kb = Controller()
        for char in text:
            kb.type(char)
            time.sleep(0.01)


def transcribe_and_type():
    if not audio_data:
        print("No audio recorded", flush=True)
        return

    # Combine audio chunks
    audio = np.concatenate(audio_data, axis=0).flatten()

    # Save to temp wav file
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        wav_path = f.name
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes((audio * 32767).astype(np.int16).tobytes())

    # Transcribe
    segments, _ = model.transcribe(wav_path, language="en")
    text = " ".join(seg.text.strip() for seg in segments).strip()

    # Clean up
    Path(wav_path).unlink()

    if text:
        print(f"📝 Raw: {text}", flush=True)
        if active_mode == "summarize":
            print("🧠 Summarize mode", flush=True)
            final = summarize_text(text)
        else:
            final = local_preprocess(text)
        print(f"📝 Final: {final}", flush=True)
        type_text(final)
    else:
        print("(No speech detected)", flush=True)


def on_press(key):
    global recording, active_mode
    if not recording and key in (DICTATE_KEY, SUMMARIZE_KEY):
        active_mode = "summarize" if key == SUMMARIZE_KEY else "dictate"
        threading.Thread(target=start_recording, daemon=True).start()


def on_release(key):
    global recording
    if key in (DICTATE_KEY, SUMMARIZE_KEY) and recording:
        stop_recording()
        threading.Thread(target=transcribe_and_type, daemon=True).start()


def main():
    if not GROQ_API_KEY:
        print("Error: GROQ_API_KEY environment variable is not set.")
        print()
        print("Get a free API key at https://console.groq.com/keys")
        print("Then run:  export GROQ_API_KEY=your_key_here")
        sys.exit(1)

    load_model()

    with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        try:
            listener.join()
        except KeyboardInterrupt:
            print("\nBye!")


if __name__ == "__main__":
    main()
