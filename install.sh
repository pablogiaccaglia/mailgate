#!/bin/bash
# Installs mailgate for the current user on a Mac and walks through the first setup.
#   curl -LsSf https://raw.githubusercontent.com/pablogiaccaglia/mailgate/main/install.sh | bash
# or, from a clone:  ./install.sh --from .
# It installs uv if missing, installs the mailgate commands, writes the policy with `mailgate setup`, registers the
# server in the agent clients found on this Mac, names the programs that need Full Disk Access and opens that pane
# (`mailgate access`), and runs `mailgate doctor`. It never changes macOS privacy settings; it says which ones to
# change.
set -euo pipefail

SOURCE="git+https://github.com/pablogiaccaglia/mailgate"
if [ "${1:-}" = "--from" ] && [ -n "${2:-}" ]; then SOURCE="$(cd "$2" && pwd)"; fi

if [ "$(uname)" != "Darwin" ]; then echo "mailgate works only on macOS, where Apple Mail runs."; exit 1; fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (the Python tool installer mailgate uses)…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "Installing mailgate from $SOURCE…"
uv tool install --force --python 3.12 "$SOURCE"
BIN="$(uv tool dir --bin)"
export PATH="$BIN:$PATH"

echo
echo "Step 1 of 3: choose what AI agents may do in each Mail account."
mailgate setup < /dev/tty   # piped through curl, the script's own input is the script, so ask the terminal

echo
echo "Step 2 of 3: register mailgate in the agent apps found on this Mac."
if command -v claude >/dev/null 2>&1; then mailgate install claude-code --scope user || true; fi
if command -v codex >/dev/null 2>&1; then mailgate install codex || true; fi
if [ -d "/Applications/Claude.app" ]; then mailgate install claude-desktop || true; fi

# A launcher people can double-click to open the settings page later.
mkdir -p "$HOME/Applications"
LAUNCHER="$HOME/Applications/mailgate Settings.command"
printf '#!/bin/bash\nexec "%s/mailgate" settings\n' "$BIN" > "$LAUNCHER"
chmod +x "$LAUNCHER"
echo "To change these choices later, double-click 'mailgate Settings' in your Applications folder (in your home folder)."

echo
echo "Step 3 of 3: give Full Disk Access, then check."
mailgate access || true
echo
if [ -r /dev/tty ]; then
  echo "Switch those items on in the System Settings pane that just opened, then press Return here."
  read -r _ < /dev/tty || true
else
  echo "Switch those items on in the System Settings pane that just opened."
fi
mailgate doctor || true
echo "If doctor still reports Full Disk Access, quit and reopen the terminal and run 'mailgate doctor' again."
cat <<'MSG'

The first time an agent uses mailgate, macOS asks whether the program that runs it may control Mail: answer
Allow. Restart the Claude app if it was open, so that it picks up mailgate.
MSG
