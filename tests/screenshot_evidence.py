"""Capture optional screenshots of live fixtures and index the release evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
from urllib.parse import urlsplit


VIEWS = ("public-topic", "research-route", "research-route-workbench", "task-hall",
         "member-workbench", "community-admin", "executor-monitor")


def capture(page, directory, name, credentials, section=None):
    if directory is None:
        return
    if urlsplit(page.url).hostname not in ("127.0.0.1", "localhost", "::1") or name not in VIEWS:
        raise ValueError("Only capture the named local fixture pages")
    content = [page.url, page.locator("body").inner_text()]
    fields = page.locator("input:visible, textarea:visible, select:visible")
    content.extend(fields.evaluate_all("fields => fields.map(field => field.value)"))
    if any(secret and any(secret in part for part in content) for secret in credentials):
        raise AssertionError("A fixture credential is visible; no screenshot was written")
    directory.mkdir(parents=True, exist_ok=True)
    subject = page if section is None else section
    subject.screenshot(path=directory / (name + ".png"), animations="disabled")


def index(directory):
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True,
                                     cwd=Path(__file__).resolve().parents[1]).strip()
    images = []
    for view in VIEWS:
        path = directory / (view + ".png")
        raw = path.read_bytes()
        if raw[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
            raise ValueError(f"Invalid PNG for {view}")
        width, height = struct.unpack(">II", raw[16:24])
        images.append({"file":path.name, "width":width, "height":height,
                       "sha256":hashlib.sha256(raw).hexdigest()})
    manifest = {"source_commit":commit, "data":"Simulated research communities and identities",
                "capture":"Chromium rendering live loopback HTTP and SQLite fixtures", "screenshots":images}
    (directory / "index.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    index(parser.parse_args().directory)
