"""Local integrity checks. No downloads or experiment calls."""
import csv
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

import merge_variants as m


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = m.read(m.MERGED / "catalog.json")
        cls.summary = m.read(m.MERGED / "summary.json")

    def test_pins_and_inventory(self):
        for name in ("catalog.json", "variants.csv"):
            key = "csv" if name.endswith(".csv") else "catalog"
            self.assertEqual(m.file_info(m.MERGED / name)[1], self.summary[key + "_sha256"])
        both = m.select(self.catalog, "both")
        merged = m.select(self.catalog, "merged")
        for files, prefix, count in ((both, "both", 25174), (merged, "merged", 13429)):
            self.assertEqual(len(files), count)
            self.assertEqual(len(files), self.summary[prefix + "_files"])
            self.assertEqual(sum(v[1] for v in files.values()), self.summary[prefix + "_bytes"])
        contents = {f[0] for f in both.values()}
        base = {f[0] for f in m.select(self.catalog, "222").values()}
        self.assertEqual(len(contents), 4949)
        self.assertEqual(len(contents - base), self.summary["delta"]["objects"])
        self.assertEqual(len(self.catalog["trees"]), 312)

    def test_original_233_and_default(self):
        path = m.ROOT / "infra/metadata/MANIFEST-233.json"
        original = m.load_manifest(path, "233")
        current = m.select(self.catalog, "233")
        self.assertEqual(current, {"tasks/" + k: v for k, v in m.flatten(original).items()})
        historical = m.select(self.catalog, "222")
        only_old = set(self.catalog["ids"]) - set(original)
        self.assertEqual(len(only_old), 9)
        extra = {k: v for k, v in historical.items() if k.split("/")[1] in only_old}
        self.assertEqual(m.select(self.catalog, "merged"), {**current, **extra})
        with self.assertRaises(ValueError):
            m.select(self.catalog, "233", sorted(only_old)[0])

    def test_membership(self):
        with (m.MERGED / "variants.csv").open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["variant_id"] for r in rows], sorted(self.catalog["ids"]))
        self.assertEqual(len(rows), 242)
        self.assertEqual(m.Counter(r["status"] for r in rows), {
            "only-222": 9, "only-233": 20, "identical": 143, "mode": 10, "content": 60})
        for row in rows:
            refs = self.catalog["ids"][row["variant_id"]]
            self.assertEqual(row["merged_batch"], "233" if "233" in refs else "222")
            for batch in ("222", "233"):
                self.assertEqual(row["tree_" + batch], refs.get(batch, ""))
            if len(refs) == 2:
                a, b = (self.catalog["trees"][refs[k]] for k in ("222", "233"))
                self.assertEqual(m.difference(a, b), (row["status"],
                    int(row["content_paths_changed"]), int(row["modes_changed"])))

    def test_paths(self):
        for rel in ("", ".", "../secret", "a/../b", "/tmp/a", "a//b", "a\\b"):
            with self.assertRaises(ValueError):
                m.safe_name(rel)

    def test_restore_isolated_and_fail_closed(self):
        data = b"stable"
        extra = b"changed"
        digest = hashlib.sha256(data).hexdigest()
        added = hashlib.sha256(extra).hexdigest()
        a = [digest, len(data), 0o644]
        b = [added, len(extra), 0o755]
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            base, delta = home / "base.tar.gz", home / "delta.zip"
            src = {"task": {"file": a, "other": a}}
            with tarfile.open(base, "w:gz") as t:
                info = tarfile.TarInfo(m.PREFIX["222"] + "task/file")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
                link = tarfile.TarInfo(m.PREFIX["222"] + "task/other")
                link.type, link.linkname = tarfile.LNKTYPE, info.name
                t.addfile(link)
            selected = {"tasks/a/file": a, "tasks/b/file": a, "tasks/b/extra": b}
            dst = home / "out"
            with zipfile.ZipFile(delta, "w") as z:
                z.writestr(added, b"wrong")
            with self.assertRaises(ValueError):
                m.materialize(selected, dst, base, src, delta)
            self.assertFalse(dst.exists())
            with zipfile.ZipFile(delta, "w") as z:
                z.writestr(added, extra)
            m.materialize(selected, dst, base, src, delta)
            with self.assertRaises(ValueError):
                m.materialize(selected, dst, base, src, delta)
            (dst / "tasks/a/file").write_bytes(b"new")
            self.assertEqual((dst / "tasks/b/file").read_bytes(), data)
            with self.assertRaises(ValueError):
                m.check_files(dst, selected)


if __name__ == "__main__":
    unittest.main()
