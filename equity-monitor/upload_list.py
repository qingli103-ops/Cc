"""Prints what to upload after a refresh: the write list for one batch, ready to send as it stands.

    python3 upload_list.py --out OUT --saved snap=PATH feed=PATH [feed5m=PATH snapbars=PATH] [--batch 2]
    python3 upload_list.py --out OUT --versions snap/latest=5 feed/extra=3

Each write carries the version it replaces, from --saved (the page's collections as files, as refresh_feed.py takes them)
or from --versions. A document named in neither is written as a new one. --writes prints the list the way the ArtifactData
tool's batch action takes it.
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
    ap.add_argument("--versions", nargs="*", default=[])
    ap.add_argument("--writes", action="store_true")
    ap.add_argument("--batch", type=int, default=1)
    a = ap.parse_args()
    with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    if m.get("hold"):
        sys.exit("DO NOT UPLOAD: " + m["hold"])
    given = dict(v.rsplit("=", 1) for v in a.versions)
    have = {s.partition("=")[0] for s in a.saved} | {k.split("/")[0] for k in given}
    need = sorted({d["path"].split("/")[0] for b in m["batches"] for d in b} - have)
    if need:
        sys.exit("LIST THESE COLLECTIONS FIRST, then add them to --saved: " + ", ".join(need))
    versions = {**{k: v for k, (_, v) in read_saved(a.saved).items()}, **{k: int(v) for k, v in given.items()}}
    if not 1 <= a.batch <= len(m["batches"]):
        sys.exit("NO SUCH BATCH")
    print(f"BATCH {a.batch} OF {len(m['batches'])}")
    out = []
    for d in m["batches"][a.batch - 1]:
        path, version = d["path"], versions.get(d["path"])
        file = os.path.abspath(os.path.join(a.out, d["file"]))
        if a.writes:
            collection, _, doc = path.rpartition("/")
            out.append({"op": "set", "collection": collection, "doc_id": doc, "file_path": file, **({"if_version": version} if version else {})})
        else:
            out.append({"op": "set", "path": path, "file_path": file, **({"ifVersion": version} if version else {})})
    print(json.dumps(out))


if __name__ == "__main__":
    main()
