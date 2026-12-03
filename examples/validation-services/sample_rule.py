"""Example operator-owned rule. Compare the submitted observations and claimed total."""
import json
import sys
from pathlib import Path

inputs = Path(sys.argv[1])
try:
    values = json.loads((inputs / "observations.json").read_bytes())
    reference = int((inputs / "total.txt").read_text())
    if not isinstance(values,list) or not all(type(n) is int for n in values):
        raise ValueError("Expected an integer array")
    total = sum(values)
    result = {"outcome":"pass" if total == reference else "fail","reason":f"Recomputed integer sum {total}",
              "measurements":{"count":len(values),"sum":total}}
except (ValueError,OSError) as exc:
    result = {"outcome":"fail","reason":str(exc)[:600]}
print(json.dumps({**result,"scope":"Sum of the supplied integer observations",
                  "limitations":"The sample's representativeness is outside this check."}))
