"""Prints what to upload after a refresh: the write list for one batch, ready to send as it stands.

    python3 upload_list.py --out OUT --saved snap=PATH feed=PATH [feed5m=PATH snapbars=PATH] [--batch 2]

--saved names the page's collections as files (as refresh_feed.py takes them): each write carries the version it replaces.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from refresh_feed import read_saved  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--saved", nargs="*", default=[])
    ap.add_argument("--batch", type=int, default=1)
    a = ap.parse_args()
    with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    if m.get("hold"):
        sys.exit("DO NOT UPLOAD: " + m["hold"])
    have = {s.partition("=")[0] for s in a.saved}
    need = sorted({d["path"].split("/")[0] for b in m["batches"] for d in b} - have)
    if need:
        sys.exit("LIST THESE COLLECTIONS FIRST, then add them to --saved: " + ", ".join(need))
    versions = {k: v for k, (_, v) in read_saved(a.saved).items()}
    if not 1 <= a.batch <= len(m["batches"]):
        sys.exit("NO SUCH BATCH")
    print(f"BATCH {a.batch} OF {len(m['batches'])}")
    print(json.dumps([{"op": "set", "path": d["path"], "file_path": os.path.abspath(os.path.join(a.out, d["file"])),
                       **({"ifVersion": versions[d["path"]]} if versions.get(d["path"]) else {})} for d in m["batches"][a.batch - 1]]))


if __name__ == "__main__":
    main()
