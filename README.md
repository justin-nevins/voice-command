# Voice Command

Push-to-talk voice dictation for Linux. Hold a key, speak, release — your words appear as text wherever your cursor is.

Uses local [Whisper](https://github.com/SYSTRAN/faster-whisper) for speech-to-text and [Groq](https://groq.com/) for grammar cleanup.

## How It Works

1. Hold **Right Alt** (dictate), **Right Ctrl** (summarize), or **Menu/Application** (prompt)
2. Speak into your microphone
3. Release the key
4. Text is transcribed locally by Whisper, cleaned up by Groq, copied to the clipboard, and then pasted into your active window

**Dictate mode** (Right Alt): Light grammar and filler word cleanup — good for typing messages, notes, code comments.

**Summarize mode** (Right Ctrl): Condenses rambling speech into concise text — good for turning thoughts into clear writing.

**Prompt mode** (Menu/Application): Turns spoken intent into a structured Claude prompt.

## Requirements

- Linux with X11 (Wayland not yet supported)
- Python 3.10+
- A working microphone
- A free [Groq API key](https://console.groq.com/keys)

### System Dependencies

| Package | What it's for |
|---------|--------------|
| `xclip` | Clipboard access for pasting text |
| `x11-utils` | Provides `xprop` for detecting terminal vs GUI windows |
| `portaudio19-dev` | Audio library required by the `sounddevice` Python package |

### Python Dependencies

| Package | What it's for |
|---------|--------------|
| `faster-whisper` | Local speech-to-text (runs Whisper tiny model on CPU) |
| `sounddevice` | Microphone audio capture |
| `numpy` | Audio data processing |
| `pynput` | Hotkey listening and keyboard simulation |
| `requests` | HTTP calls to Groq API |

## Quick Start

```bash
git clone https://github.com/YOUR_USERNAME/voice-command.git
cd voice-command
chmod +x install.sh
./install.sh
```

The installer will:
1. Check that Python 3.10+ is available
2. Check for system dependencies and offer to install any that are missing
3. Create a Python virtual environment
4. Install all Python packages
5. Prompt you for your Groq API key and save it to `~/.bashrc`

Then run:

```bash
source venv/bin/activate
voice-command
```

On the first run, the Whisper tiny model (~75MB) will be downloaded automatically. After that, startup is instant.

## Manual Setup

If you prefer to set things up yourself:

```bash
# System dependencies (Debian/Ubuntu)
sudo apt install xclip x11-utils portaudio19-dev

# Python environment
python3 -m venv venv
source venv/bin/activate
pip install -e .

# Set your Groq API key
export GROQ_API_KEY=your_key_here

# Run
voice-command
```

To make the API key permanent, add it to your shell profile:

```bash
echo 'export GROQ_API_KEY=your_key_here' >> ~/.bashrc
source ~/.bashrc
```

## Controls

| Key | Mode | What it does |
|-----|------|-------------|
| Hold Right Alt | Dictate | Light cleanup — fixes grammar, removes filler words |
| Hold Right Ctrl | Summarize | Condenses speech into concise text |
| Hold Menu/Application | Prompt | Builds a structured Claude prompt from spoken intent |
| Ctrl+C | — | Quit |

You can override the defaults with environment variables:

```bash
export VOICE_COMMAND_DICTATE_KEY=KEY_RIGHTALT
export VOICE_COMMAND_SUMMARIZE_KEY=KEY_RIGHTCTRL
export VOICE_COMMAND_PROMPT_KEY=KEY_MENU
```

The values can be full evdev names like `KEY_F8`, short names like `F8`, or raw numeric key codes. `Fn` is usually handled in firmware on Linux laptops, so it often does not show up as a usable `evdev` key.

## Architecture

```
                    ┌─────────────┐
                    │  Microphone  │
                    └──────┬──────┘
                           │ 16kHz mono audio
                           ▼
                    ┌─────────────┐
                    │   Whisper    │  Local, CPU, ~1s
                    │  (tiny/int8) │
                    └──────┬──────┘
                           │ raw transcript
                           ▼
                    ┌─────────────┐
                    │ Local Filler │  Instant
                    │   Removal    │  (um, uh, like...)
                    └──────┬──────┘
                           │ cleaned text
                           ▼
               ┌───────────────────────┐
               │    Groq API (Llama)   │  ~0.5s
               │  Grammar fix or       │  Falls back to local
               │  summarize            │  if timeout (3s)
               └───────────┬───────────┘
                           │ polished text
                           ▼
                    ┌─────────────┐
                    │  Clipboard   │  xclip + simulated
                    │    Paste     │  Ctrl+V / Ctrl+Shift+V
                    └─────────────┘
```

### Processing Pipeline

1. **Recording**: Audio is captured at 16kHz mono via `sounddevice` while you hold the hotkey. Audio chunks are buffered in memory.

2. **Transcription**: When you release the key, the audio is written to a temp WAV file and transcribed by `faster-whisper` using the `tiny` model with int8 quantization. This runs entirely on your CPU — no GPU or cloud API needed.

3. **Local cleanup**: Filler words are removed using regex matching. This handles: um, uh, er, ah, like, you know, I mean, sort of, kind of, basically, actually, literally, right, okay so, so yeah, yeah so, I guess, well.

4. **Groq polish** (dictate mode): The cleaned text is sent to Groq's Llama 3.1 8B model for grammar correction. The prompt instructs the model to only fix grammar — not respond to or interpret the content. There are sanity checks to catch cases where the model goes off-script (output too long, starts with "I'd...", contains code blocks, etc.).

5. **Groq summarize** (summarize mode): Same API but with a summarization prompt. Useful when you're rambling through an idea and want it condensed.

6. **Paste**: In the default `clipboard` output mode, the final text is copied to the Wayland clipboard with `wl-copy` and then pasted with `wtype` using a configurable shortcut. If auto-paste is unavailable, the text stays on the clipboard for manual `Ctrl+V`.

### Output configuration

The default delivery path is:

- `VOICE_COMMAND_OUTPUT_MODE=clipboard`
- `VOICE_COMMAND_PASTE_SHORTCUT=ctrl+v`
- `VOICE_COMMAND_AUTO_PASTE=1`

Useful overrides:

```bash
export VOICE_COMMAND_OUTPUT_MODE=clipboard
export VOICE_COMMAND_PASTE_SHORTCUT=ctrl+shift+v
export VOICE_COMMAND_AUTO_PASTE=1
```

Set `VOICE_COMMAND_AUTO_PASTE=0` if you want the app to only copy to the clipboard and never trigger a paste shortcut automatically.

### Fallback Behavior

If the Groq API is slow or unreachable:
- **Timeout**: 3 seconds for dictate, 5 seconds for summarize
- **Fallback**: Uses local filler removal only (no grammar fix)
- The tool never blocks indefinitely — you always get output

## Groq API Key

Groq provides free API access with generous rate limits. To get a key:

1. Go to [console.groq.com/keys](https://console.groq.com/keys)
2. Sign up or log in
3. Create a new API key
4. Set it as an environment variable: `export GROQ_API_KEY=your_key`

The key is used to access Llama 3.1 8B for text polishing. Transcription is done locally and does not require any API key.

## Troubleshooting

### "Error: GROQ_API_KEY environment variable is not set"

Set the key:
```bash
export GROQ_API_KEY=your_key_here
```

### No audio / microphone not detected

Check that your mic is recognized:
```bash
python3 -c "import sounddevice; print(sounddevice.query_devices())"
```

If your mic isn't the default device, the system audio settings need to be configured to set it as default input.

### "xclip: command not found"

```bash
sudo apt install xclip
```

### Text appears in wrong window

Voice Command pastes into whatever window has focus when you release the hotkey. Make sure the target window is focused before releasing.

### Whisper model download fails

The model is downloaded on first run from Hugging Face. If you're behind a proxy or firewall, you may need to configure `HF_HUB_CACHE` or download manually.

### Terminal paste not working

Voice Command detects terminals by checking `WM_CLASS` via `xprop`. If your terminal isn't recognized, text will be pasted with Ctrl+V instead of Ctrl+Shift+V. Supported terminals: gnome-terminal, konsole, xterm, alacritty, kitty, terminator, tilix, wezterm, foot, and others.

## License

MIT
