"""Second part of the digest-pinned modular worker, concatenated after checker.py."""
# The trusted common prelude defines resource, json, sys, isolate, fields,
# bounded_integer and MAX_INPUT. No contributor program is executed.


def modular_main():
    resource.setrlimit(resource.RLIMIT_AS, (128 << 20, 128 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    isolate()
    envelope = json.loads(sys.stdin.buffer.read(1048577))
    spec = envelope["parameters"]
    witness = envelope["witness"]
    result = {"outcome": "fail", "reason": "witness_schema"}
    if len(witness.encode("utf8")) > MAX_INPUT:
        result = {"outcome": "inconclusive", "reason": "input_size_limit"}
    else:
        try:
            cert = json.loads(witness, object_pairs_hook=fields, parse_int=bounded_integer)
            if isinstance(cert, dict) and set(cert) == {"n"} and type(cert["n"]) is int:
                # Horner's rule with modular reduction keeps intermediate integers bounded.
                n = cert["n"]
                m = spec["modulus"]
                residue = 0
                for coefficient in reversed(spec["coefficients"]):
                    residue = (residue * (n % m) + coefficient) % m
                different = residue != spec["residue"]
                result = {"outcome": "pass" if different else "fail",
                          "reason": "counterexample" if different else "conclusion_holds_at_witness",
                          "measurements": {"n": n, "value_mod_m": residue, "modulus": m,
                                           "expected_residue": spec["residue"]}}
        except InputLimit:
            result = {"outcome": "inconclusive", "reason": "integer_digit_limit"}
        except (ValueError, RecursionError):
            result = {"outcome": "fail", "reason": "invalid_witness_json"}
    sys.stdout.write(json.dumps(result, allow_nan=False, separators=(",", ":")))
    sys.stdout.flush()


modular_main()
