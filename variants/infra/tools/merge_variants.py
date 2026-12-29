#!/usr/bin/env python3
"""Build or restore the two published SkillsBench snapshots without changing either."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
import tempfile
import zipfile

from download import copy_hashed, download


ROOT = Path(__file__).resolve().parents[2]
MERGED = ROOT / "merged"
TAG = "variants-merged-v1"
DELTA = "variants-233-minus-222.zip"
PREFIX = {"222": "variant-tasks-222/tasks/", "233": "variant-tasks-233-20261010/tasks/"}
VIEWS = ("merged", "222", "233", "both")


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def read(path):
    return json.loads(path.read_bytes())


def file_info(path):
    with path.open("rb") as stream:
        return copy_hashed(stream, None)


def safe_name(path):
    p = PurePosixPath(path)
    require(path and not p.is_absolute() and ".." not in p.parts and p.as_posix() == path
            and "\\" not in path and path != ".", f"Unsafe path: {path}")
    return path


def sources():
    packages = read(ROOT / "infra/metadata/PACKAGES.json")["packages"]
    return {b: next(p for p in packages if p["name"].startswith("variant-tasks-" + b + "-"))
            for b in PREFIX}


def load_manifest(path, batch):
    pin = read(ROOT / f"validation-{batch}.json")
    require(file_info(path)[1] == pin["manifest_sha256"], f"Wrong manifest for {batch}")
    trees = {}
    for row in read(path)["rows"]:
        vid = safe_name(row["variant_id"])
        require("/" not in vid and vid not in trees, vid)
        files = {}
        for f in row["files"]:
            rel = safe_name(f["path"])
            mode = int(f["mode"], 8)
            require(f["kind"] == "file" and rel not in files and 0 <= mode <= 0o777, rel)
            files[rel] = [f["sha256"], f["size"], mode]
        require(files, vid)
        trees[vid] = dict(sorted(files.items()))
    require(len(trees) == int(batch), batch)
    return trees


def flatten(trees):
    return {f"{vid}/{name}": info for vid, files in trees.items()
            for name, info in files.items()}


def stream_archive(path, batch, trees, wanted, output):
    """Check all files against the source manifest, reading each tar member once."""
    expected = flatten(trees)
    prefix = PREFIX[batch]
    meta = set(read(ROOT / f"validation-{batch}.json")["archive_extra_metadata_members"])
    seen = {}
    with tarfile.open(path, "r|gz", bufsize=1024 * 1024) as archive:
        for member in archive:
            if member.isdir() or member.name in meta:
                continue
            rel = member.name[len(prefix):]
            require(member.name.startswith(prefix) and rel in expected and rel not in seen,
                    f"Unexpected member: {member.name}")
            digest, size, mode = expected[rel]
            require(member.mode & 0o777 == mode, f"Mode mismatch: {rel}")
            if member.islnk():
                require(seen.get(member.linkname) == digest, f"Hardlink mismatch: {rel}")
            else:
                require(member.isfile() and size == member.size, f"Not the expected file: {rel}")
                with archive.extractfile(member) as stream:
                    if digest in wanted:
                        with output(digest) as target:
                            actual = copy_hashed(stream, target)
                        wanted.remove(digest)
                    else:
                        actual = copy_hashed(stream, None)
                require(actual == (size, digest), f"Hash mismatch: {rel}")
            seen[member.name] = digest
    require(len(seen) == len(expected), f"Incomplete {batch} archive")
    print(f"{batch}: {len(seen)} paths, modes, lengths and hashes verified", flush=True)


def build_delta(path, target, base, current):
    wanted = {v[0] for v in flatten(current).values()} - {v[0] for v in flatten(base).values()}
    with zipfile.ZipFile(target, "x") as package:
        def writer(digest):
            info = zipfile.ZipInfo(digest)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            return package.open(info, "w")
        stream_archive(path, "233", current, wanted, writer)
    require(not wanted, f"Delta missing {len(wanted)} objects")


def tree_id(files):
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def difference(a, b):
    names = set(a) | set(b)
    changed = sum(p not in a or p not in b or a[p][:2] != b[p][:2] for p in names)
    modes = sum(a[p][2] != b[p][2] for p in a.keys() & b.keys())
    kind = "content" if changed else ("mode" if modes else "identical")
    return kind, changed, modes


def index_trees(a, b):
    catalog = {"schema": 1, "ids": {}, "trees": {}}
    table = []
    for vid in sorted(a.keys() | b.keys()):
        task, perturbation, _ = vid.rsplit("--", 2)
        row = {}
        for batch, dataset in (("222", a), ("233", b)):
            if vid in dataset:
                files = dataset[vid]
                key = tree_id(files)
                catalog["trees"][key] = files
                row[batch] = key
        catalog["ids"][vid] = row
        kind, changed, modes = (difference(a[vid], b[vid]) if len(row) == 2 else
                                ("only-" + next(iter(row)), "", ""))
        table.append([vid, task, perturbation, kind, "233" if vid in b else "222",
                      changed, modes, row.get("222", ""), row.get("233", "")])
    return catalog, table


def select(catalog, view, only=None):
    require(view in VIEWS, view)
    require(only is None or only in catalog["ids"], f"Unknown ID: {only}")
    selected = {}
    for vid, refs in catalog["ids"].items():
        if only is not None and vid != only:
            continue
        safe_name(vid)
        require("/" not in vid and 0 < len(refs) <= 2 and refs.keys() <= PREFIX.keys(), vid)
        for batch, key in refs.items():
            if view == "merged" and batch != ("233" if "233" in refs else "222"):
                continue
            if view not in ("merged", "both", batch):
                continue
            files = catalog["trees"][key]
            require(tree_id(files) == key, f"Tree mismatch: {vid}")
            root = f"{batch}/tasks" if view == "both" else "tasks"
            for rel, info in files.items():
                require(0 <= info[2] <= 0o777, f"Invalid mode: {rel}")
                selected[f"{root}/{vid}/{safe_name(rel)}"] = info
    require(selected, f"Nothing selected in {view} for {only}")
    return selected


def check_files(folder, selected):
    require(folder.is_dir() and not folder.is_symlink(), f"Missing real directory: {folder}")
    found = set()
    for path in folder.rglob("*"):
        rel = path.relative_to(folder).as_posix()
        require(not path.is_symlink(), f"Unexpected symlink: {rel}")
        if path.is_dir():
            continue
        require(path.is_file() and rel in selected, f"Unexpected file: {rel}")
        digest, size, mode = selected[rel]
        require(path.stat().st_mode & 0o777 == mode, f"Mode mismatch: {rel}")
        require(file_info(path) == (size, digest), f"Content mismatch: {rel}")
        found.add(rel)
    require(len(found) == len(selected), f"Missing {len(selected)-len(found)} files")
    print(f"Verified {len(found)} files, including modes and SHA-256", flush=True)


def read_delta(path, wanted, output):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        require(len(names) == len(set(names)), "Duplicate object in delta")
        for digest in sorted(wanted.intersection(names)):
            with z.open(digest) as stream, output(digest) as target:
                size, observed = copy_hashed(stream, target)
            require(observed == digest, f"Wrong delta object: {digest}")
            wanted.remove(digest)


def materialize(selected, target, base, base_trees, delta):
    """Write one verified copy per digest, then private copies with original modes."""
    require(not target.exists() and not target.is_symlink(), f"Destination exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".merging-", dir=target.parent) as tmp:
        folder = Path(tmp) / "ready"
        folder.mkdir()
        first = {}
        for rel, (digest, size, mode) in selected.items():
            path = folder / safe_name(rel)
            first.setdefault(digest, path)
            path.parent.mkdir(parents=True, exist_ok=True)

        def output(digest):
            return first[digest].open("xb")

        wanted = set(first)
        stream_archive(base, "222", base_trees, wanted, output)
        if wanted:
            read_delta(delta, wanted, output)
        require(not wanted, f"Unresolved objects: {len(wanted)}")
        for rel, (digest, size, mode) in selected.items():
            dest = folder / rel
            if dest != first[digest]:
                shutil.copyfile(first[digest], dest)
            dest.chmod(mode)
        check_files(folder, selected)
        require(not target.exists() and not target.is_symlink(), f"Destination exists: {target}")
        folder.rename(target)


def build(cwd):
    """Regenerate catalog, comparison CSV and release delta from frozen downloads."""
    import zlib
    a, b = (load_manifest(cwd / f"MANIFEST-{batch}.json", batch) for batch in PREFIX)
    catalog, table = index_trees(a, b)
    packages = sources()
    archive = cwd / packages["233"]["name"]
    require(file_info(archive) == (packages["233"]["bytes"], packages["233"]["sha256"]),
            "Wrong 233 archive")
    build_delta(archive, cwd / DELTA, a, b)
    write_index(cwd, a, b, packages, catalog, table, zlib.ZLIB_RUNTIME_VERSION)


def write_index(cwd, a, b, packages, catalog, table, zlib_version):
    index = cwd / "catalog.json"
    with index.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(catalog, out, sort_keys=True, separators=(",", ":"))
        out.write("\n")
    with (cwd / "variants.csv").open("x", encoding="utf-8", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["variant_id", "source_task", "perturbation", "status", "merged_batch",
                         "content_paths_changed", "modes_changed", "tree_222", "tree_233"])
        writer.writerows(table)
    size, digest = file_info(cwd / DELTA)
    url = f"https://github.com/RocXOvO/SkillsBench-Variants/releases/download/{TAG}/{DELTA}"
    full = select(catalog, "both")
    preferred = select(catalog, "merged")
    objects = {v[0]: v[1] for v in full.values()}
    extra = objects.keys() - {v[0] for v in flatten(a).values()}
    with zipfile.ZipFile(cwd / DELTA) as z:
        require(sorted(z.namelist()) == sorted(extra), "Delta inventory mismatch")
        for key in extra:
            with z.open(key) as stream:
                require(copy_hashed(stream, None) == (objects[key], key), key)
    summary = {
        "schema": 1,
        "catalog_sha256": file_info(index)[1],
        "csv_sha256": file_info(cwd / "variants.csv")[1],
        "sources": {n: {"manifest_sha256": read(ROOT / f"validation-{n}.json")["manifest_sha256"],
                        "archive_sha256": p["sha256"], "archive": p["name"],
                        "release_tag": p["release_tag"]} for n, p in packages.items()},
        "default_priority": ["233", "222"],
        "ids": len(table),
        "source_tasks": len({row[1] for row in table}),
        "perturbations": Counter(row[2] for row in table),
        "status": Counter(row[3] for row in table),
        "trees_with_modes": len(catalog["trees"]),
        "distinct_contents": len(objects),
        "distinct_bytes": sum(objects.values()),
        "merged_files": len(preferred),
        "merged_bytes": sum(v[1] for v in preferred.values()),
        "both_files": len(full),
        "both_bytes": sum(v[1] for v in full.values()),
        "original_download_bytes": sum(p["bytes"] for p in packages.values()),
        "combined_download_bytes": packages["222"]["bytes"] + size,
        "delta": {"name": DELTA, "objects": len(extra), "bytes": size, "sha256": digest,
                  "zlib": zlib_version,
                  "parts": [{"name": DELTA, "bytes": size, "sha256": digest, "url": url}]},
    }
    with (cwd / "summary.json").open("x", encoding="utf-8", newline="\n") as out:
        json.dump(summary, out, indent=2, sort_keys=True)
        out.write("\n")


def run(args):
    pins = read(MERGED / "summary.json")
    catalog_path = MERGED / "catalog.json"
    require(file_info(catalog_path)[1] == pins["catalog_sha256"], "Catalog digest mismatch")
    catalog = read(catalog_path)
    selected = select(catalog, args.view, args.id)
    if args.verify:
        check_files(args.output, selected)
        return
    base = sources()["222"]
    delta = pins["delta"]
    base_trees = {vid: catalog["trees"][r["222"]] for vid, r in catalog["ids"].items() if "222" in r}
    supplied = {v[0] for v in flatten(base_trees).values()}
    need_delta = any(v[0] not in supplied for v in selected.values())
    if not args.download_only:
        require(args.output is not None, "Set --output to a new directory")
        require(not args.output.exists() and not args.output.is_symlink(), "Destination exists")
    args.cache.mkdir(parents=True, exist_ok=True)
    for package in ([base, delta] if need_delta else [base]):
        name = package["name"]
        require(Path(name).name == name and name not in (".", ".."), name)
        if args.offline:
            require(file_info(args.cache / name) == (package["bytes"], package["sha256"]),
                    f"Invalid package: {name}")
        else:
            download(package, args.cache)
    if not args.download_only:
        materialize(selected, args.output, args.cache / base["name"], base_trees,
                    args.cache / delta["name"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--view", choices=VIEWS, default="merged")
    parser.add_argument("--id", help="Select a single variant ID")
    parser.add_argument("--cache", type=Path, default=Path("downloads"))
    parser.add_argument("--output", type=Path, help="Destination or existing tree to verify")
    parser.add_argument("--offline", action="store_true", help="Never use the network")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--rebuild", action="store_true", help="Regenerate release files in cache")
    group.add_argument("--verify", action="store_true", help="Verify an existing output, offline")
    group.add_argument("--download-only", action="store_true", help="Populate and verify cache")
    args = parser.parse_args()
    if args.verify and args.output is None:
        parser.error("--verify requires --output")
    if args.rebuild:
        build(args.cache)
    else:
        run(args)


if __name__ == "__main__":
    main()
