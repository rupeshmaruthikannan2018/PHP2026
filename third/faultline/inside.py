"""Starts a program where it can change nothing but its own folder. Runs on its own, see isolation.py.

It is given one JSON text: what to run, where, and what may be written. The
program gets a private view of the machine from the Linux kernel: no network
but its own, every disk read-only except its folder, and an empty home. Then
all rights that could undo this are given up, and the program is started.
"""
import ctypes
import fcntl
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

NEWNS, NEWUSER, NEWPID, NEWNET, NEWIPC = 0x20000, 0x10000000, 0x20000000, 0x40000000, 0x08000000
BIND, REC, PRIVATE, NOSUID, NODEV, NOEXEC = 4096, 16384, 1 << 18, 2, 4, 8
MOUNT_SETATTR, RDONLY, RECURSIVE = 442, 1, 0x8000
libc = ctypes.CDLL(None, use_errno=True)


def must(result, what):
    if result != 0:
        raise OSError(ctypes.get_errno(), f"{what}: {os.strerror(ctypes.get_errno())}")


def mount(source, target, kind=None, flags=0, data=None):
    must(libc.mount(*(x and x.encode() for x in (source, target, kind)), ctypes.c_ulong(flags), data and data.encode()), f"mount {target}")


def access(path, readonly):
    """Make everything mounted at a path, and below it, read-only or not."""
    change = struct.pack("QQQQ", RDONLY if readonly else 0, 0 if readonly else RDONLY, 0, 0)
    must(libc.syscall(ctypes.c_long(MOUNT_SETATTR), -100, path.encode(), RECURSIVE if readonly else 0, change, ctypes.c_size_t(len(change))),
         f"protect {path}")


def own_space():
    uid, gid = os.getuid(), os.getgid()
    must(libc.unshare(NEWUSER | NEWNS | NEWNET | NEWPID | NEWIPC), "a private space")
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w") as out:
            out.write(text)
    child = os.fork()  # the first process of the new space; when it ends, the kernel ends every other one in it
    if child:
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, lambda *_: os.kill(child, signal.SIGKILL))
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        os._exit(code if code >= 0 else 128 - code)
    must(libc.prctl(1, signal.SIGKILL, 0, 0, 0), "end with the parent")


def hide(hidden, readable, writable):
    mount(None, "/", None, REC | PRIVATE)
    mount("proc", "/proc", "proc", NOSUID | NODEV | NOEXEC)
    shown = [(path, os.open(path, os.O_PATH), path in writable) for path in dict.fromkeys([*writable, *readable]) if os.path.exists(path)]
    for path in hidden:
        if os.path.isdir(path) and not os.path.islink(path):
            mount("none", path, "tmpfs", NOSUID | NODEV, "mode=1777")
    for name, target in (("fd", "fd"), ("stdin", "fd/0"), ("stdout", "fd/1"), ("stderr", "fd/2")):
        os.symlink(f"/proc/self/{target}", f"/dev/{name}")
    # A parent has to be put back before what lies inside it.
    for path, at, _ in sorted(shown):
        if os.path.exists(path) and os.path.samestat(os.stat(path), os.fstat(at)) and path not in writable:
            continue
        if os.path.isdir(f"/proc/self/fd/{at}"):
            os.makedirs(path, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "a").close()
        mount(f"/proc/self/fd/{at}", path, None, BIND | REC)
    access("/", True)
    for path in [p for p in hidden if os.path.isdir(p) and not os.path.islink(p)] + [p for p in writable if os.path.exists(p)]:
        access(path, False)
    for path, at, _ in shown:
        os.close(at)


def close_sockets(paths):
    """A socket in the file system reaches a service, such as a database, whatever the network is."""
    for path in paths:
        if os.path.exists(path):
            mount("/dev/null", path, None, BIND)


def give_up_rights():
    must(libc.prctl(38, 1, 0, 0, 0), "no new rights")
    for right in range(64):
        libc.prctl(24, right, 0, 0, 0)
    header, nothing = struct.pack("Ii", 0x20080522, 0), bytes(24)
    must(libc.capset(header, nothing), "give up rights")


def loopback():
    with socket.socket() as s:
        fcntl.ioctl(s, 0x8914, struct.pack("16sH14x", b"lo", 1 | 64))


def copy(source, target):
    try:
        while data := source.recv(65536):
            target.sendall(data)
    except OSError:
        pass
    for s, how in ((target, socket.SHUT_WR), (source, socket.SHUT_RD)):
        try:
            s.shutdown(how)
        except OSError:
            pass


def relay(server, address):
    """The one way out: the local port of the model, whose other end is Faultline."""
    while True:
        near, _ = server.accept()
        far = socket.socket(socket.AF_UNIX)
        try:
            far.connect(address)
        except OSError:
            near.close()
            continue
        for pair in ((near, far), (far, near)):
            threading.Thread(target=copy, args=pair, daemon=True).start()


def start_services(services, said):
    for words, port in services:
        process = subprocess.Popen(words, stdin=subprocess.DEVNULL, stdout=said, stderr=said)
        end = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > end:
                    raise OSError(f"the service {' '.join(words)!r} did not start to answer on port {port}") from None
                time.sleep(0.02)


def main():
    job = json.loads(sys.argv[1])
    try:
        own_space()
        hide(job["hidden"], job["readable"], job["writable"])
        close_sockets(job["sockets"])
        loopback()
        give_up_rights()
        os.chdir(job["cwd"])
        if job["model"]:
            server = socket.create_server(("127.0.0.1", job["port"]), backlog=128)
            threading.Thread(target=relay, args=(server, job["model"]), daemon=True).start()
        start_services(job["services"], sys.stderr)
        process = subprocess.Popen(job["words"], stdin=subprocess.DEVNULL)
    except OSError as err:
        os.write(job["refused"], str(err).encode())
        os._exit(125)
    os.close(job["refused"])
    # As the first process here it also has to pick up what others leave behind.
    while True:
        pid, status = os.wait()
        if pid == process.pid:
            code = os.waitstatus_to_exitcode(status)
            os._exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
