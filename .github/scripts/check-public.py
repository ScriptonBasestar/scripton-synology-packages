"""Inspect staged content or reachable Git history without printing matched values."""

import argparse
import re
import subprocess
import sys

RULES = {
    "home-path": rb"(?:/(?:Users|home)/[\w.-]+/|[a-z]:\\Users\\[\w.-]+\\)",
    "private-key": rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "credential-url": rb"\b[a-z][a-z0-9+.-]{0,31}://(?!\(\[)[^/\s:@]*:[^/\s@]+@",
    "token": (
        rb"\b(?:gh[pousr]_[a-z0-9]{36,}|github_pat_[a-z0-9_]{60,}"
        rb"|glpat-[a-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b"
    ),
    "local-url": rb"https?://(?:[a-z0-9.-]+\.(?:internal|lan|local)|(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d+){2,3})(?![a-z0-9.-])",
}
PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in RULES.items()}
PRIVATE = re.compile(
    rb"(^|/)(?:\.env(?:\.(?!example$|sample$)[^/]+)?|id_ed25519|id_rsa|[^/]+\.(?:p12|pfx|key)|app\.ini|\.pgpass)$",
    re.I,
)


def git(*args):
    return subprocess.check_output(["git", *args])


def inspect(label, data):
    failures = 0
    for name, pattern in PATTERNS.items():
        match = pattern.search(data)
        if match:
            line = data.count(b"\n", 0, match.start()) + 1
            print(f"{label}:{line}: {name}", file=sys.stderr)
            failures += 1
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true")
    history = parser.parse_args().history
    if history and git("rev-parse", "--is-shallow-repository").strip() != b"false":
        sys.exit("History check requires a complete clone.")
    failures = 0
    if history:
        revisions = git("rev-list", "--all").decode().splitlines()
        for ref in git(
            "for-each-ref", "--format=%(objectname) %(objecttype) %(refname)"
        ).splitlines():
            oid, kind, name = ref.split(b" ", 2)
            failures += inspect("ref " + oid.decode(), name)
            if kind == b"tag":
                failures += inspect("tag " + oid.decode(), git("cat-file", "tag", oid))
    else:
        revisions = [None]
    seen = set()
    paths = set()
    for revision in revisions:
        if revision:
            failures += inspect("commit " + revision, git("cat-file", "commit", revision))
            entries = git("ls-tree", "-rz", revision)
        else:
            entries = git("ls-files", "--stage", "-z")
        for entry in entries.split(b"\0"):
            if not entry:
                continue
            meta, path = entry.split(b"\t", 1)
            mode, kind, stage = meta.split()
            oid = stage if revision else kind
            if not revision and stage != b"0":
                sys.exit("Resolve index conflicts before checking.")
            label = "blob " + oid.decode()
            if path not in paths:
                paths.add(path)
                failures += inspect(label + " path", path)
                if PRIVATE.search(path) or path.startswith((b"local/", b".ssh/")):
                    print(label + ": private filename", file=sys.stderr)
                    failures += 1
            if mode == b"160000":
                sys.exit("Unexpected repository link: " + oid.decode())
            if oid not in seen:
                seen.add(oid)
                failures += inspect(label, git("cat-file", "blob", oid))
    print(f"{len(revisions)} snapshots, {len(seen)} blobs, {failures} findings")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
