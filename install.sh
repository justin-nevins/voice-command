#!/usr/bin/env bash
set -e

echo "=== Voice Command Installer ==="
echo

# Check OS
if [[ "$(uname)" != "Linux" ]]; then
    echo "Error: Voice Command only supports Linux."
    exit 1
fi

# Check Python 3.10+
if ! command -v python3 &>/dev/null; then
    echo "Error: python3 not found. Install Python 3.10 or later."
    exit 1
fi

PY_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.minor}')")
if (( PY_VERSION < 10 )); then
    echo "Error: Python 3.10+ required (found 3.$PY_VERSION)."
    exit 1
fi
echo "Python 3.$PY_VERSION found."

# Check system dependencies
MISSING=()
command -v wtype &>/dev/null || MISSING+=("wtype")
dpkg -s portaudio19-dev &>/dev/null 2>&1 || MISSING+=("portaudio19-dev")

if [ ${#MISSING[@]} -gt 0 ]; then
    echo
    echo "Missing system packages: ${MISSING[*]}"
    read -rp "Install them now with apt? [Y/n] " answer
    if [[ "$answer" =~ ^[Nn] ]]; then
        echo "Please install manually: sudo apt install ${MISSING[*]}"
        exit 1
    fi
    sudo apt update && sudo apt install -y "${MISSING[@]}"
    echo "System packages installed."
fi

# Create virtual environment
if [ ! -d "venv" ]; then
    echo
    echo "Creating virtual environment..."
    python3 -m venv venv
fi

echo "Installing Python dependencies..."
source venv/bin/activate
pip install --upgrade pip -q
pip install -e . -q
echo "Dependencies installed."

if ! id -nG "$USER" | grep -qw input; then
    echo
    echo "Note: your user is not in the 'input' group."
    echo "Voice Command needs that to read keyboard events."
    echo "Run: sudo usermod -aG input $USER"
    echo "Then log out and back in before using the app."
fi

# Check for GROQ_API_KEY
echo
if [ -z "$GROQ_API_KEY" ]; then
    echo "GROQ_API_KEY is not set."
    echo "Get a free key at: https://console.groq.com/keys"
    echo
    read -rp "Paste your Groq API key (or press Enter to skip): " key
    if [ -n "$key" ]; then
        echo "export GROQ_API_KEY=\"$key\"" >> ~/.bashrc
        export GROQ_API_KEY="$key"
        echo "Key saved to ~/.bashrc"
    else
        echo "Skipped. Set it later:  export GROQ_API_KEY=your_key"
    fi
else
    echo "GROQ_API_KEY is already set."
fi

echo
echo "=== Setup complete ==="
echo
echo "Usage:"
echo "  source venv/bin/activate"
echo "  voice-command"
echo
echo "Controls:"
echo "  Hold Page Up     = dictate"
echo "  Hold Page Down   = summarize"
echo "  Hold End         = prompt builder"
echo "  Ctrl+C           = quit"
echo
echo "Autostart (optional):"
echo "  mkdir -p ~/.config/systemd/user"
echo "  cp voice-command.service ~/.config/systemd/user/"
echo "  systemctl --user daemon-reload"
echo "  systemctl --user enable --now voice-command.service"
