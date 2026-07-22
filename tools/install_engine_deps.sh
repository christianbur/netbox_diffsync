#!/usr/bin/env bash
set -euo pipefail

SCM_VERSION_ENV="SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYNETBOX=7.8.0"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_REQUIREMENTS_FILE="$SCRIPT_DIR/requirements/engine.txt"

# If dependencies are already available in the current Python runtime, do nothing.
if command -v python3 >/dev/null 2>&1; then
  if python3 - <<'PY' >/dev/null 2>&1
import diffsync
import pynetbox
import yaml
from packaging.version import Version
assert Version(getattr(pynetbox, "__version__", "0")) >= Version("7.8.0")
PY
  then
    echo "Dependencies already available in current python3 runtime (diffsync, pynetbox>=7.8.0, PyYAML)."
    exit 0
  fi
fi

# Prefer pip when available, otherwise try uv.
if command -v pip3 >/dev/null 2>&1; then
  env "$SCM_VERSION_ENV" pip3 install -r "$ENGINE_REQUIREMENTS_FILE"
  exit 0
fi

if command -v python3 >/dev/null 2>&1 && python3 -m pip --version >/dev/null 2>&1; then
  env "$SCM_VERSION_ENV" python3 -m pip install -r "$ENGINE_REQUIREMENTS_FILE"
  exit 0
fi

if command -v uv >/dev/null 2>&1; then
  env "$SCM_VERSION_ENV" uv pip install -r "$ENGINE_REQUIREMENTS_FILE"
  exit 0
fi

echo "No installer found (pip3/python3 -m pip/uv)." >&2
echo "Please install diffsync, vendored pynetbox (vendor/pynetbox-v7.8.0.zip) and PyYAML via your system package or image build." >&2
echo "NixOS quick test runtime:" >&2
echo "  nix-shell -p 'python313.withPackages (ps: with ps; [ pynetbox diffsync pyyaml ])' --run \"python3 -c 'import pynetbox, diffsync, yaml; print(\\\"all OK\\\")'\"" >&2
echo "NixOS persistent install:" >&2
echo "  sudo nixos-rebuild switch --flake /home/christian/homelab/nixos#nix01" >&2
exit 1
