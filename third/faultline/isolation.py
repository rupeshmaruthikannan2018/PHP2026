"""Keep a program away from everything but its own folder, so that replaying it cannot change anything real.

Replaying means running the same program dozens of times. If it could reach a
database, a mail service or a file elsewhere, every replay would do so again.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

PORT = 47810  # where the program finds its model; free, because its network has nothing else in it
HIDDEN = ("/dev", "/tmp", "/var/tmp", "/run", "/var/run", "/root", "/home", "/media", "/mnt", "/srv")
DEVICES = [f"/dev/{name}" for name in ("null", "zero", "full", "random", "urandom", "tty", "ptmx", "pts")]

# What a program usually needs to start. Anything else in the environment may be a secret, and is not passed on.
PLAIN = ("PATH", "HOME", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LANGUAGE", "TZ", "TERM", "USER",
         "LOGNAME", "SHELL", "VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONPATH", "PYTHONHOME",         "PYTHONUTF8", "NODE_PATH", "NVM_DIR", "JAVA_HOME", "GOPATH", "GOROOT", "GEM_HOME", "GEM_PATH", "DOTNET_ROOT", "LD_LIBRARY_PATH",
         "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
         "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")


class Refused(RuntimeError):
    """This machine cannot keep a program apart, so it is not started."""


def plain_environment(also: tuple[str, ...] = ()) -> dict[str, str]:
    wanted = {*PLAIN, *(name.upper() for name in also)}
    return {k: v for k, v in os.environ.items() if k.upper() in wanted or k.upper().startswith("LC_")}


def needed_by(words: list[str], also: tuple[str, ...] = ()) -> list[str]:
    """Places a command needs that would otherwise be hidden: its interpreter, and files it names."""
    out = []
    for word in words:
        found = shutil.which(word) if word == words[0] else word if os.path.isabs(word) and os.path.exists(word) else None
        if not found:
            continue
        if word != words[0]:
            out.append(found)
            continue
        while True:  # an interpreter is often a link to a link, and needs the libraries beside each
            out.append(os.path.dirname(os.path.dirname(os.path.abspath(found))))
            if not os.path.islink(found):
                break
            found = os.path.join(os.path.dirname(found), os.readlink(found))
    for name in ("VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "JAVA_HOME", "GOROOT", "NVM_DIR", "NODE_PATH", "PYTHONPATH"):
        out += [p for p in os.environ.get(name, "").split(os.pathsep) if os.path.isabs(p)]
    out += [os.path.expanduser("~/.local/lib"), *(os.path.abspath(os.path.expanduser(p)) for p in also)]
    whole = {"/", *HIDDEN, os.path.expanduser("~")}  # showing one of these again would undo the hiding
    return [p for p in dict.fromkeys(map(os.path.normpath, out)) if p not in whole or p in map(os.path.normpath, also)]


def open_sockets() -> list[str]:
    try:
        lines = Path("/proc/net/unix").read_text().splitlines()[1:]
    except OSError:
        return []
    return sorted({line.split(None, 7)[7] for line in lines if len(line.split(None, 7)) == 8 and line.split(None, 7)[7].startswith("/")})


def start(words: list[str], cwd: str, env: dict, writable: list[str], readable: list[str], out, err, model: str | None = None,
          services: list[tuple[list[str], int]] = ()) -> tuple[subprocess.Popen, int]:
    """Start a command kept apart. Also returns where a refusal can be read once it has ended."""
    if not sys.platform.startswith("linux"):
        raise Refused("keeping a program apart needs Linux; on Windows, run Faultline inside WSL")
    home = os.path.expanduser("~")
    hidden = [p for p in dict.fromkeys(os.path.realpath(p) for p in (*HIDDEN, home)) if p != "/"]
    hidden = [p for p in hidden if not any(p != q and p.startswith(q + "/") for q in hidden)]
    listen, refused = os.pipe()
    readable = [*DEVICES, *needed_by(words), *(p for s, _ in services for p in needed_by(s)), *readable, *([model] if model else [])]
    job = {"words": words, "cwd": cwd, "writable": writable, "readable": readable, "hidden": hidden, "sockets": [s for s in open_sockets() if s != model],
           "model": model, "port": PORT, "services": [[list(w), p] for w, p in services], "refused": refused}
    try:
        process = subprocess.Popen([sys.executable, "-I", "-S", str(Path(__file__).with_name("inside.py")), json.dumps(job)], cwd=cwd, env=env,
                                   stdin=subprocess.DEVNULL, stdout=out, stderr=err, pass_fds=[refused], start_new_session=True)
    except OSError:
        os.close(listen)
        raise
    finally:
        os.close(refused)
    return process, listen


def refusal(listen: int) -> str:
    with os.fdopen(listen, "rb") as said:
        return said.read().decode(errors="replace")


@lru_cache
def missing() -> str:
    """Why programs cannot be kept apart here, or nothing if they can."""
    with tempfile.TemporaryDirectory(prefix="faultline-") as folder:
        folder = os.path.realpath(folder)
        try:
            process, listen = start([sys.executable, "-I", "-S", "-c", ""], folder, plain_environment(), [folder], [], subprocess.DEVNULL, subprocess.DEVNULL)
        except Refused as err:
            return str(err)
        process.wait()
        why = refusal(listen)
    if why and "ermi" in why or "not permitted" in why:
        why += (". The system does not let ordinary users do this. On Ubuntu 24.04 and later, an administrator can allow it with "
                "`sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0`; inside a container, it needs `--privileged`")
    return why or ("" if process.returncode == 0 else f"the trial ended with {process.returncode}")
