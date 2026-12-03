"""Pin a validation-service descriptor in the operator controlled validator directory."""
import argparse
from pathlib import Path

from research import async_validation, store


def install(directory, name, version, provider, actor, rule_sha256, timeout_seconds):
    store.validate_name(name)
    store.validate_name(version)
    if len(version)>40:
        raise ValueError("Validator version exceeds 40 characters")
    config = async_validation.descriptor({"protocol":async_validation.PROTOCOL,"provider":provider,"actor":actor,
                                         "rule_sha256":rule_sha256,"timeout_seconds":timeout_seconds})
    directory.mkdir(parents=True,exist_ok=True)
    path = directory / f"{name}--{version}.async.json"
    with path.open("xb") as out:
        out.write(store.canonical(config))
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory",type=Path)
    for key in ("name","version","actor"):
        ap.add_argument(key)
    ap.add_argument("--provider",choices=async_validation.PROVIDERS,required=True)
    ap.add_argument("--rule",type=Path,required=True)
    ap.add_argument("--timeout",type=int,default=3600)
    args = ap.parse_args()
    print(install(args.directory,args.name,args.version,args.provider,args.actor,
                  store.digest(args.rule.read_bytes()),args.timeout))


if __name__ == "__main__":
    main()
