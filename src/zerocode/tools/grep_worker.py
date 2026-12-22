"""One grep, in a process of its own.

A regular expression from the model can backtrack for hours, and Python cannot
interrupt it from inside the same process: the whole app would freeze. Run as a
program, the search can simply be killed. Reads one JSON job on stdin and prints
one JSON line per hit, then a summary. Only the standard library is imported.
"""

import json
import os
import re
import sys


def main() -> None:
    job = json.load(sys.stdin)
    regex = re.compile(job["pattern"], re.IGNORECASE if job["ignore_case"] else 0)
    skipped = {"large": 0, "binary": 0, "unreadable": 0}
    hits = 0
    for path, name in job["files"]:
        if hits >= job["limit"]:
            break
        try:
            if not os.path.isfile(path):  # a pipe or device would never finish
                skipped["unreadable"] += 1
                continue
            if os.path.getsize(path) > job["max_bytes"]:
                skipped["large"] += 1
                continue
            with open(path, "rb") as handle:
                raw = handle.read(job["max_bytes"] + 1)
        except OSError:
            skipped["unreadable"] += 1
            continue
        if b"\0" in raw:
            skipped["binary"] += 1
            continue
        for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            if regex.search(line[:2000]):
                print(json.dumps({"hit": f"{name}:{number}: {line.strip()[:200]}"}), flush=True)
                hits += 1
                if hits >= job["limit"]:
                    break
    print(json.dumps({"skipped": skipped}), flush=True)


if __name__ == "__main__":
    main()
