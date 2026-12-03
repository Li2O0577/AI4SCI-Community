"""Verify a finite unit-mass harmonic oscillator trajectory, in declared units."""
import csv
import base64
import io
import json
import math
import sys


def verify(request):
    params = request["parameters"]
    omega = float(params.get("omega", 1))
    tolerance = float(params.get("absolute_tolerance", 1e-6))
    if not (math.isfinite(omega) and omega > 0 and math.isfinite(tolerance) and tolerance >= 0):
        raise ValueError("Invalid angular frequency or absolute tolerance")
    source = base64.b64decode(request["artifact"]["base64"], validate=True).decode()
    reader = csv.DictReader(io.StringIO(source))
    if reader.fieldnames != ["t", "x", "v"]:
        raise ValueError("Expected CSV header t,x,v")
    energies = []
    last = -math.inf
    for row in reader:
        t,x,v = (float(row[key]) for key in reader.fieldnames)
        energy = (v*v + (omega*x)**2)/2
        if not (math.isfinite(t) and t > last and math.isfinite(energy)):
            raise ValueError("Expected increasing finite times and finite energies")
        last = t
        energies.append(energy)
    if len(energies) < 2:
        raise ValueError("At least two samples required")
    drift = max(abs(e-energies[0]) for e in energies)
    return {"outcome":"pass" if drift <= tolerance else "fail", "reason":"sampled energy drift",
            "measurements":{"samples":len(energies), "max_absolute_drift":drift}}


if __name__ == "__main__":
    req = json.load(sys.stdin)
    try:
        result = verify(req)
    except (ValueError, KeyError, TypeError, ArithmeticError, csv.Error) as exc:
        result = {"outcome":"fail", "reason":str(exc)}
    print(json.dumps({"protocol":"research.validator/v1", "subject":req["subject"], **result,
                      "scope":"Energy conservation at submitted sample times",
                      "limitations":"Does not establish trajectory accuracy between samples or integration convergence."}))
