"""Prints the writes that upload a finished refresh, as the ArtifactData tool's batch action takes them: one array a line,
each a call of its own, in order. The history documents and feed/days go last and together, because each says what the other
holds. If that call is lost, the next run sees that the day is not finished and does it again.

    python3 upload_list.py --out OUT --versions feed/core=5 feed/extra=3 feed/days=7 packs/00=2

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
    last = [w for w in out if w["collection"] == "packs" or w["doc_id"] == "days"]
    print(json.dumps([w for w in out if w not in last]))
    print(json.dumps(last))


if __name__ == "__main__":
    main()
