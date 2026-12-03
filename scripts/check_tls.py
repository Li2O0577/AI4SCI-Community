"""Native NGINX TLS smoke test with disposable credentials and the real research API."""
import argparse
import json
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from . import demo

ROOT = Path(__file__).resolve().parents[1]


def exercise(binary):
    with tempfile.TemporaryDirectory(prefix="research-tls-") as name:
        work = Path(name)
        tls = work / "tls"
        tls.mkdir()
        cert = tls / "fullchain.pem"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", str(tls / "privkey.pem"), "-out", str(cert),
        ], check=True, stderr=subprocess.DEVNULL)
        state, tokens = demo.setup(work)
        with demo.server(state) as backend, socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()
            base = f"https://127.0.0.1:{port}"
            config = (ROOT / "deploy/nginx.conf").read_text()
            config = config.replace("/tmp/", f"{work}/").replace("/run/tls/", f"{tls}/")
            config = config.replace("listen 8443 ssl", f"listen 127.0.0.1:{port} ssl")
            config = config.replace("http://127.0.0.1:8741", backend)
            (work / "nginx.conf").write_text(config)
            cmd = [binary, "-e", "stderr", "-p", str(work), "-c", str(work / "nginx.conf")]
            subprocess.run(cmd + ["-t"], check=True)
            child = subprocess.Popen(cmd + ["-g", "daemon off;"])
            try:
                client = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
                end = time.monotonic() + 10
                while True:
                    try:
                        with client.open(base + "/ready", timeout=1) as response:
                            if response.status == 200 and json.load(response).get("ready"):
                                break
                    except (URLError, TimeoutError):
                        pass
                    if child.poll() is not None or time.monotonic() > end:
                        raise RuntimeError("TLS readiness deadline exceeded")
                    time.sleep(.05)
                with client.open(base + "/", timeout=5) as page:
                    if page.headers.get("X-Frame-Options") != "DENY" or page.status != 200:
                        raise RuntimeError("UI headers missing through proxy")
                url = base + "/v1/p/demonstration/history"
                request = Request(url, b"{}", {"Content-Type": "application/json"})
                try:
                    client.open(request, timeout=5)
                except HTTPError as exc:
                    if exc.code != 401:
                        raise
                else:
                    raise RuntimeError("Unauthenticated history was readable")
                request.add_header("Authorization", "Bearer " + tokens[demo.PROJECT, "observer"])
                with client.open(request, timeout=5) as response:
                    if response.status != 200 or not isinstance(json.load(response)["records"], list):
                        raise RuntimeError("Authorized history was unavailable")
                print(json.dumps({"tls_certificate_verified": True, "ready": 200, "ui": 200,
                                  "anonymous_history": 401, "authorized_history": 200}))
            finally:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nginx", default="nginx", help="path to an NGINX executable")
    exercise(parser.parse_args().nginx)
