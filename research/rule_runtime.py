"""Single-use Linux runtime for locally installed Python data rules.

Launched with isolated Python and no site startup. The rule is read on stdin.
The exchange, credentials and platform database are outside the readable roots.
"""
import ctypes
import errno
import json
import math
import os
from pathlib import Path
import resource
import signal
import sys
import sysconfig

LIBC = ctypes.CDLL(None, use_errno=True)
SECCOMP = ctypes.CDLL("libseccomp.so.2", use_errno=True)
SECCOMP.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
SECCOMP.seccomp_syscall_resolve_name.restype = ctypes.c_int


def syscall(name, *args):
    number = SECCOMP.seccomp_syscall_resolve_name(name.encode())
    if number < 0:
        raise OSError(errno.ENOSYS, name)
    result = LIBC.syscall(number, *args)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def landlock_version():
    try:
        return syscall("landlock_create_ruleset", None, 0, 1)
    except OSError:
        return 0


def restrict_files(inputs, abi, sites):
    """Grant only reads under the material and Python library directories."""
    handled = (1 << 13) - 1
    if abi >= 2:
        handled |= 1 << 13  # REFER (cross-directory link/rename)
    if abi >= 3:
        handled |= 1 << 14  # TRUNCATE
    mask = ctypes.c_uint64(handled)
    ruleset = syscall("landlock_create_ruleset", ctypes.byref(mask), ctypes.sizeof(mask), 0)
    class PathRule(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]
    try:
        roots = {inputs, Path(sysconfig.get_path("stdlib")), Path(sysconfig.get_path("platstdlib")), *map(Path, sites)}
        arch = sysconfig.get_config_var("MULTIARCH")
        if arch:
            roots.update(p for p in (Path("/lib") / arch, Path("/usr/lib") / arch) if p.is_dir())
        for path in roots:
            directory = os.open(path, os.O_PATH | os.O_DIRECTORY)
            try:
                rule = PathRule((1 << 2) | (1 << 3), directory)
                syscall("landlock_add_rule", ruleset, 1, ctypes.byref(rule), 0)
            finally:
                os.close(directory)
        syscall("landlock_restrict_self", ruleset, 0)
    finally:
        os.close(ruleset)


def restrict_syscalls():
    """One process, read-only data, no network, process control or new executable."""
    sec = SECCOMP
    sec.seccomp_init.argtypes = [ctypes.c_uint32]
    sec.seccomp_init.restype = ctypes.c_void_p
    sec.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    sec.seccomp_load.argtypes = [ctypes.c_void_p]
    sec.seccomp_release.argtypes = [ctypes.c_void_p]
    ctx = sec.seccomp_init(0x00050000 | errno.EPERM)
    if not ctx:
        raise RuntimeError("Cannot allocate rule syscall filter")
    try:
        for name in (
            "read", "readv", "pread64", "write", "writev", "close", "lseek", "brk", "mmap",
            "mremap", "munmap", "madvise", "mprotect", "futex", "rt_sigaction", "rt_sigprocmask",
            "rt_sigreturn", "sigaltstack", "gettid", "getpid", "getppid", "getuid", "geteuid",
            "getgid", "getegid", "getrandom", "clock_gettime", "clock_nanosleep", "nanosleep",
            "gettimeofday", "getrusage", "times", "sched_yield", "sched_getaffinity", "uname",
            "open", "openat", "fstat", "newfstatat", "stat", "statx", "lstat", "getdents64",
            "readlink", "readlinkat", "access", "faccessat", "faccessat2", "getcwd", "fcntl",
            "poll", "ppoll", "pselect6", "select", "exit_group", "exit",
        ):
            number = sec.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and sec.seccomp_rule_add(ctx, 0x7fff0000, number, 0) != 0:
                raise RuntimeError("Cannot install rule syscall filter")
        if sec.seccomp_load(ctx) != 0:
            raise RuntimeError("Cannot activate rule syscall filter")
    finally:
        sec.seccomp_release(ctx)


def main():
    mode, path, seconds, memory, parent, roots = sys.argv[1:]
    sites = json.loads(roots)
    # Install the death signal before reading material. Close the setup race with
    # a parent check. Bubblewrap itself also requests death on parent exit.
    if LIBC.prctl(1, signal.SIGKILL, 0, 0, 0) or LIBC.prctl(38, 1, 0, 0, 0):
        raise RuntimeError("Cannot configure rule process")
    if mode == "landlock" and os.getppid() != int(parent):
        raise SystemExit(125)
    bound = max(1, math.ceil(float(seconds)))
    for key, limit in ((resource.RLIMIT_CPU, bound), (resource.RLIMIT_AS, int(memory) << 20),
                       (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NOFILE, 64)):
        _, hard = resource.getrlimit(key)
        limit = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
        resource.setrlimit(key, (limit, limit))
    code = compile(sys.stdin.buffer.read(), "<installed rule>", "exec")
    if mode == "landlock":
        restrict_files(Path(path), landlock_version(), sites)
    elif mode != "bubblewrap":
        raise ValueError("Unknown isolation mode")
    sys.path.extend(sites)
    sys.argv = ["<installed rule>", path]
    sys.stdin.close()
    restrict_syscalls()
    exec(code, {"__name__": "__main__", "__file__": "<installed rule>"})


if __name__ == "__main__":
    main()
