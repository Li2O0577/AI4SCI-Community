"""Trusted single-use checker. Start via verification.run_checker, with data on stdin."""
import ctypes
import json
import resource
import sys

TARGET = "For every integer n, n*(n+1)+1 is even."
METHOD = "integer-counterexample/v1"
MAX_INPUT = 65536
MAX_DIGITS = 256


def isolate():
    # Load native code before admitting any contributor-controlled input.
    sec = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    sec.seccomp_init.argtypes = [ctypes.c_uint32]
    sec.seccomp_init.restype = ctypes.c_void_p
    sec.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    sec.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    sec.seccomp_load.argtypes = [ctypes.c_void_p]
    sec.seccomp_release.argtypes = [ctypes.c_void_p]
    # Default KILL_PROCESS. Allow basic in-memory computation and stdio only.
    rules = sec.seccomp_init(0x80000000)
    if not rules:
        raise RuntimeError("seccomp_init")
    try:
        for name in (
            "read", "write", "close", "fstat", "brk", "mmap", "mremap",
            "munmap", "madvise", "futex", "rt_sigaction", "rt_sigprocmask",
            "rt_sigreturn", "sigaltstack", "gettid", "getpid", "getrandom",
            "clock_gettime", "exit_group", "exit",
        ):
            nr = sec.seccomp_syscall_resolve_name(name.encode("ascii"))
            if nr < 0 or sec.seccomp_rule_add(rules, 0x7fff0000, nr, 0) != 0:
                raise RuntimeError("seccomp_rule_add")
        if sec.seccomp_load(rules) != 0:
            raise RuntimeError("seccomp_load")
    finally:
        sec.seccomp_release(rules)


class InputLimit(ValueError):
    pass


def bounded_integer(token):
    if len(token.lstrip("-")) > MAX_DIGITS:
        raise InputLimit("integer_digit_limit")
    return int(token)


def fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def check_bytes(raw):
    if len(raw) > MAX_INPUT:
        return {"outcome": "inconclusive", "reason": "input_size_limit"}
    try:
        cert = json.loads(raw.decode("utf8"), object_pairs_hook=fields, parse_int=bounded_integer)
    except InputLimit:
        return {"outcome": "inconclusive", "reason": "integer_digit_limit"}
    except (ValueError, UnicodeError, RecursionError):
        return {"outcome": "fail", "reason": "invalid_witness_json"}
    if not isinstance(cert, dict) or set(cert) not in ({"n"}, {"n", "claimed_value"}):
        return {"outcome": "fail", "reason": "witness_schema"}
    n = cert["n"]
    if type(n) is not int:
        return {"outcome": "fail", "reason": "witness_not_integer"}
    value = n * (n + 1) + 1
    facts = {"n": n, "value": value, "remainder_mod_2": value % 2}
    if "claimed_value" in cert and (type(cert["claimed_value"]) is not int or cert["claimed_value"] != value):
        return {"outcome": "fail", "reason": "claimed_value_mismatch", "measurements": facts}
    success = value % 2 == 1
    return {"outcome": "pass" if success else "fail",
            "reason": "counterexample" if success else "conclusion_holds",
            "measurements": facts}


def main():
    resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # A successful checker output is possible only after enforcing this policy.
    isolate()
    answer = check_bytes(sys.stdin.buffer.read(MAX_INPUT + 1))
    sys.stdout.write(json.dumps(answer, allow_nan=False, separators=(",", ":")))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
