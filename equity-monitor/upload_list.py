"""Prints the writes that upload a finished refresh, as the ArtifactData tool's batch action takes them.

    python3 upload_list.py --out OUT --versions snap/latest=5 feed/extra=3 feed/days=7 packs/00=2

Each write carries the version it replaces. A document not named in --versions is written as a new one.
"""
import argparse
import json
import os
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--versions", nargs="*", default=[])
    a = ap.parse_args()
    with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    if m["hold"]:
        sys.exit("DO NOT UPLOAD: " + m["hold"])
    versions = dict(v.rsplit("=", 1) for v in a.versions)
    out = []
    for w in m["writes"]:
        collection, _, doc = w["path"].rpartition("/")
        out.append({"op": "set", "collection": collection, "doc_id": doc, "file_path": os.path.abspath(os.path.join(a.out, w["file"]))})
        if w["path"] in versions:
            out[-1]["if_version"] = int(versions[w["path"]])
    print(json.dumps(out))


if __name__ == "__main__":
    main()
