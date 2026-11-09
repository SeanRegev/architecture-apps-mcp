#!/bin/bash
# Architecture Apps for Claude - one-time setup for Mac.
# 1) installs "uv", the small helper that runs the connection
# 2) copies the Rhino add-on to  ~/ArchApps/bridges
# Nothing is deleted. Safe to run again.

cd "$(dirname "$0")/.." || exit 1
echo "Setting up Architecture Apps for Claude..."

export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  echo "Installing the helper program (uv)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
else
  echo "Helper program already installed."
fi

# Help desktop apps find the helper (they don't always read the shell's PATH).
if [ -x "$HOME/.local/bin/uvx" ] && [ -w /usr/local/bin ] && [ ! -e /usr/local/bin/uvx ]; then
  ln -s "$HOME/.local/bin/uvx" /usr/local/bin/uvx
fi

mkdir -p "$HOME/ArchApps"
cp -R bridges "$HOME/ArchApps/"
echo
echo "Add-ons copied to: $HOME/ArchApps/bridges"
echo
echo "Done. Now quit the Claude app completely (Cmd+Q), open it again,"
echo "and ask Claude: \"connect my architecture apps\"."
