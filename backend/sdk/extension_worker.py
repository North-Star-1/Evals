"""Run one digest-pinned operation of a trusted local extension."""

from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import sys


def main():
    path, digest, operation = sys.argv[1:]
    if operation not in {"describe", "estimate", "collect", "reduce", "verify"}:
        return 2
    with Path(path).open("rb") as stream:
        source = stream.read(256 * 1024 + 1)
    if len(source) > 256 * 1024 or "sha256:" + sha256(source).hexdigest() != digest:
        return 2
    namespace = {"__name__": "_evals_operator_extension", "__file__": path}
    with open_for_worker() as sink, redirect_stdout(sink):
        exec(compile(source, path, "exec"), namespace)
        result = namespace[operation](json.loads(sys.stdin.read(256 * 1024)))
    raw = json.dumps(result, separators=(",", ":"), allow_nan=False)
    if len(raw) > 256 * 1024:
        return 2
    print(raw)
    return 0


def open_for_worker():
    from os import devnull

    return open(devnull, "w", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
