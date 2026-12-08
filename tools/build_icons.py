"""Build the dashboard's icon set: only the icons the base actually has.

Source: the owner's copy of the gtnh-craft-monitor-data release (icons_lookup.json
plus the item/ and fluid/ webp folders), kept in ../image/ and NOT in git.
The icons are renders of textures owned by Minecraft and the mod authors.

Output:
  gtnh-dashboard/public/icons/<item|fluid>/<mod>/<file>.webp   (committed)
  gtnh-dashboard/public/icons/manifest.json  {"keys": {item_key: path}, "labels": {label: path}}

The item list comes from the live API's public GET /inventory (read only), or from
a saved JSON list via --inventory. Re-run it when new items show up in the base;
until then, those items show a placeholder on the dashboard.

  python tools/build_icons.py                          # fetch the live list
  python tools/build_icons.py --inventory saved.json   # use a saved list
  python tools/build_icons.py --sample C:/path/outside/the/repo/liveSample.json   # a frozen copy of the live list; keep it outside the repo, never commit it
"""
import argparse
import filecmp
import json
import os
import re
import shutil
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
API = "https://gtnh-status-checker.onrender.com/inventory"


def fetch_inventory():
    rows, page = [], 1
    while True:
        url = f"{API}?include_empty=true&page_size=1000&page={page}"
        with urllib.request.urlopen(url, timeout=120) as r:
            body = json.load(r)
        rows += body["items"]
        if not body["items"] or len(rows) >= body["total"]:
            return rows
        page += 1


def inside(root, rel):
    """root/rel, refusing anything that would land outside root."""
    full = os.path.realpath(os.path.join(root, rel))
    if os.path.normcase(os.path.commonpath([full, root])) != os.path.normcase(root):
        sys.exit(f"refusing to touch a path outside {root}: {rel!r}")
    #check with realpath, but return the name as asked: realpath returns the on-disk case on Windows
    return os.path.normpath(os.path.join(root, rel))


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=os.path.join(REPO, "image"), help="folder with icons_lookup.json")
    ap.add_argument("--out", default=os.path.join(REPO, "gtnh-dashboard", "public", "icons"))
    ap.add_argument("--inventory", help="saved inventory JSON list instead of fetching")
    ap.add_argument("--sample", help="also write the inventory list here (mockup sample data)")
    ap.add_argument("--prune", action="store_true", help="delete icons in --out that are no longer used")
    a = ap.parse_args()
    out = os.path.realpath(a.out)
    #--out is wiped by --prune, so only accept a folder named "icons" (default: gtnh-dashboard/public/icons)
    if os.path.basename(out) != "icons":
        sys.exit(f"--out must be a folder named 'icons', got {out}")

    lookup = json.load(open(os.path.join(a.image, "icons_lookup.json"), encoding="utf-8"))
    by_key, by_key_label = lookup["by_key"], lookup["by_key_label"]
    fluids, by_label = lookup["fluids_by_key"], lookup["by_label"]
    fluids_norm = {norm(k): v for k, v in fluids.items()}

    inv = json.load(open(a.inventory, encoding="utf-8")) if a.inventory else fetch_inventory()

    keys, labels, missing = {}, {}, []
    for it in inv:
        label = it["label"]
        if it["kind"] == "fluid":
            path = fluids.get(it["name"]) or fluids_norm.get(norm(it["name"])) or by_label.get(label)
        else:
            base = f'{it["name"]}:{it["damage"]}'
            #key+label first: it picks the right picture when one name:damage has NBT variants
            path = by_key_label.get(base + "|" + label) or by_key.get(base) or by_label.get(label)
        if path and os.path.exists(os.path.join(a.image, path)):
            keys[it["item_key"]] = path
            labels.setdefault(label, path)
        else:
            missing.append(it["item_key"])

    used = set(keys.values())
    #The lookup comes from a third-party release: only accept plain relative paths.
    for path in used:
        parts = path.split("/")
        if path.startswith("/") or ":" in path or "\\" in path or any(p in ("", ".", "..") for p in parts):
            sys.exit(f"refusing odd path from the lookup: {path!r}")
    #Windows (where this runs) treats A.webp and a.webp as one file; Linux (Vercel) does not.
    #Refuse rather than let one icon silently overwrite another.
    seen = {}
    for path in used:
        other = seen.setdefault(path.lower(), path)
        if other != path:
            sys.exit(f"case collision: {other} vs {path}")

    #What is already in --out, by lowercased path, with its real on-disk case.
    on_disk = {}
    for root, _dirs, files in os.walk(out):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), out).replace(os.sep, "/")
            on_disk[rel.lower()] = rel

    copied = 0
    for path in used:
        src = os.path.join(a.image, path)
        dst = inside(out, path)
        old = on_disk.get(path.lower())
        if old is not None and old != path and os.path.dirname(old) == os.path.dirname(path):
            #same file, only the file name's case changed (a new release renamed it). Rename it:
            #deleting and recreating keeps the old case on NTFS ("name tunneling").
            os.rename(inside(out, old), dst)
        if old is None or not filecmp.cmp(src, dst, shallow=False):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            copied += 1

    pruned = 0
    if a.prune:
        #compare case-insensitively, so a file Windows stored under an old folder case is
        #never mistaken for an unused one
        used_lower = {p.lower() for p in used}
        for root, _dirs, files in os.walk(out):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), out).replace(os.sep, "/")
                if rel != "manifest.json" and rel.lower() not in used_lower:
                    os.remove(os.path.join(root, f))
                    pruned += 1

    #Git and Vercel (Linux) are case-sensitive: every manifest path must exist with its exact case.
    #A folder renamed only by case can't be fixed in place on Windows, so stop and say how to recover.
    exact = set()
    for root, _dirs, files in os.walk(out):
        for f in files:
            exact.add(os.path.relpath(os.path.join(root, f), out).replace(os.sep, "/"))
    wrong = sorted(p for p in used if p not in exact)
    if wrong:
        sys.exit(f"{len(wrong)} icon(s) are on disk with a different letter case, e.g. {wrong[0]}. "
                 f"Delete {out} and run this script again.")

    #sorted keys keep the file's git diff small between rebuilds
    manifest = {"keys": dict(sorted(keys.items())), "labels": dict(sorted(labels.items()))}
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, separators=(",", ":"), ensure_ascii=False)
    if a.sample:
        with open(a.sample, "w", encoding="utf-8", newline="\n") as f:
            json.dump(inv, f, separators=(",", ":"), ensure_ascii=False)

    print(f"entries {len(inv)}  with icon {len(keys)}  missing {len(missing)}  files {len(used)}  copied {copied}  pruned {pruned}")
    if missing:
        print("missing (placeholder on the dashboard):", ", ".join(missing[:20]) + (" ..." if len(missing) > 20 else ""))


if __name__ == "__main__":
    sys.exit(main())
