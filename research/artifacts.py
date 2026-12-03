"""Decode v1 artifact bytes from typed entries. Never interpret data as a path or code."""
import base64
import zlib


def entry_bytes(entry):
    if not isinstance(entry, dict):
        raise ValueError("Expected an artifact entry")
    if "compressed" in entry:
        size = entry.get("size")
        if type(size) is not int or not 0 <= size <= 1024 * 1024:
            raise ValueError("Invalid stored evidence length")
        decoder = zlib.decompressobj()
        try:
            raw = decoder.decompress(base64.b64decode(entry["compressed"], validate=True), size+1)
        except zlib.error as exc:
            raise ValueError("Invalid compressed evidence") from exc
        if len(raw)!=size or not decoder.eof or decoder.unused_data:
            raise ValueError("Stored evidence length differs")
        return raw
    if "text" in entry:
        if "encoding" in entry or "base64" in entry or not isinstance(entry["text"], str):
            raise ValueError("Expected an unambiguous UTF-8 text artifact")
        return entry["text"].encode("utf-8")
    encoded = entry.get("base64")
    if entry.get("encoding") != "base64" or not isinstance(encoded, str):
        raise ValueError("Expected a base64-encoded artifact")
    raw = base64.b64decode(encoded, validate=True)
    if base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("Expected canonical RFC 4648 base64")
    return raw


def compress_manifest(package):
    entries = {}
    for name, entry in package["files"].items():
        compressed = base64.b64encode(zlib.compress(entry_bytes(entry))).decode("ascii")
        entries[name] = {"compressed":compressed, "representation":"text" if "text" in entry else "binary",
                         "size":entry["size"], "sha256":entry["sha256"]}
    return {**package,"storage":"compressed","files":entries}


def unpack_manifest(package):
    if package.get("storage")!="compressed":
        return package
    entries = {}
    for name, entry in package["files"].items():
        raw = entry_bytes(entry)
        data = ({"text":raw.decode()} if entry["representation"]=="text" else
                {"encoding":"base64","base64":base64.b64encode(raw).decode("ascii")})
        entries[name] = {**data,"size":entry["size"],"sha256":entry["sha256"]}
    return {**package,"files":entries}
