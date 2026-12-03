"""Install a research.validator/v1 HTTP adapter into the operator's validator directory."""
import argparse
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit


SCRIPT = '''# research.validator/v1 external-service
import json
import sys
from urllib.request import HTTPRedirectHandler, Request, build_opener

class FixedEndpoint(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

payload = sys.stdin.buffer.read()
request = Request(ENDPOINT, data=payload, headers={"Content-Type":"application/json"}, method="POST")
with build_opener(FixedEndpoint()).open(request, timeout=3) as response:
    raw = response.read(16385)
if len(raw) > 16384:
    raise ValueError("Oversized service response")
result = json.loads(raw)
if result.get("validator") != json.loads(payload)["validator"]:
    raise ValueError("Remote identity differs")
sys.stdout.buffer.write(raw)
'''


def install(directory, name, version, url):
    parsed = urlsplit(url)
    if not (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}",name)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}",version)):
        raise ValueError("Invalid validator identity")
    if parsed.scheme not in {"http","https"} or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Configure an operator-owned HTTP(S) endpoint without embedded credentials")
    if parsed.scheme=="http" and not (parsed.hostname=="localhost" or ipaddress.ip_address(parsed.hostname).is_loopback):
        raise ValueError("Use HTTPS for a non-loopback service")
    directory.mkdir(parents=True,exist_ok=True)
    path=directory/(name+"--"+version+".py")
    with path.open("x",encoding="utf-8") as out:
        out.write(SCRIPT.replace("Request(ENDPOINT", "Request("+repr(url)))
    return path


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    for field in ("name","version","url"):
        parser.add_argument(field)
    args=parser.parse_args()
    print(install(args.directory,args.name,args.version,args.url))
