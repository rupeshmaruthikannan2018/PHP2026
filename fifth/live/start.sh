#!/usr/bin/env bash
# Runs the live test in AWS CloudShell, where you are already signed in. It fetches the
# programs it needs into /tmp, checks their published checksums, and starts live/run.py.
#   bash start.sh           look first, then build, test and remove the test setup if you type "build"
#   bash start.sh --look    only look: what it would make, what it may do, what it would cost
#   bash start.sh --clean   remove what an interrupted run left behind
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tools=${TRIMGUARD_LIVE_TOOLS:-/tmp/trimguard-tools}
mkdir -p "$tools/bin"
export PATH="$tools/bin:$HOME/.local/bin:$PATH" UV_CACHE_DIR="$tools/uv" UV_PYTHON_INSTALL_DIR="$tools/python"

case $(uname -m) in
  x86_64) cpu=amd64 opa=opa_linux_amd64_static ;;
  aarch64 | arm64) cpu=arm64 opa=opa_linux_arm64_static ;;
  *) echo "This needs a 64-bit Intel or ARM Linux." >&2; exit 2 ;;
esac

fetch() { curl -fsSL --retry 3 -o "$1" "$2"; }

if ! [ -x "$tools/bin/terraform" ]; then
  echo "Getting Terraform ..."
  v=1.13.5 zip=terraform_1.13.5_linux_$cpu.zip
  fetch "$tools/$zip" "https://releases.hashicorp.com/terraform/$v/$zip"
  fetch "$tools/sums" "https://releases.hashicorp.com/terraform/$v/terraform_${v}_SHA256SUMS"
  (cd "$tools" && grep " $zip\$" sums | sha256sum -c --quiet -)
  python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("terraform", sys.argv[2])' "$tools/$zip" "$tools"
  rm "${tools:?}/${zip:?}"
  chmod +x "$tools/terraform" && mv "$tools/terraform" "$tools/bin/terraform"
fi
if ! [ -x "$tools/bin/opa" ]; then
  echo "Getting Open Policy Agent ..."
  base=https://github.com/open-policy-agent/opa/releases/download/v1.23.3/$opa
  fetch "$tools/opa" "$base"
  fetch "$tools/opa.sum" "$base.sha256"
  echo "$(cut -d' ' -f1 "$tools/opa.sum")  $tools/opa" | sha256sum -c --quiet -
  chmod +x "$tools/opa" && mv "$tools/opa" "$tools/bin/opa"
fi
command -v uv >/dev/null || python3 -m pip install --quiet --user uv
[ -x "$tools/venv/bin/python" ] || uv venv --quiet --python 3.12 "$tools/venv"
echo "Getting what TrimGuard needs ..."
uv pip install --quiet --python "$tools/venv/bin/python" -r "$here/../pyproject.toml" boto3
export PYTHONPATH="$here/.." TRIMGUARD_OPA="$tools/bin/opa" TRIMGUARD_TERRAFORM="$tools/bin/terraform"
exec "$tools/venv/bin/python" "$here/run.py" --cache "$tools/providers" "$@"
