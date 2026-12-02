import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from export_projects import export_projects, roles
from gisnauka_parser import build_corpus

ORG = {"ogrn": "1027200780749"}
OTHER = {"ogrn": "1027739314084"}
INN = "7202010861"
OGRN = ORG["ogrn"]


class ProjectExportTests(unittest.TestCase):
    def test_exact_roles(self):
        self.assertEqual(roles({"customer": ORG, "executor": OTHER}, INN, OGRN), [])
        self.assertEqual(roles({"executor": ORG}, INN, OGRN), ["executor"])
        self.assertEqual(roles({"executor": {"inn": INN, "ogrn": OTHER["ogrn"]}}, INN, OGRN), [])
        self.assertEqual(roles({"coexecutors": [OTHER, ORG]}, INN, OGRN, True), ["coexecutors[1]"])

    def test_export_preserves_versions_and_explicit_links(self):
        def item(key, kind, reg, **kw):
            return key, kind, json.dumps({"registration_number": reg, **kw}, ensure_ascii=False).encode()
        with tempfile.TemporaryDirectory() as d:
            corpus, out = Path(d) / "corpus.sqlite", Path(d) / "projects.zip"
            build_corpus([
                item("v1", "nioktr", "АААА-А21-121000000001-0", executor=ORG, arbitrary={"keep": [1, 2]}),
                item("v2", "nioktr", "121000000001-0", executor=ORG),
                item("other", "nioktr", "121000000002-0", executor=OTHER, customer=ORG),
                item("report", "report", "221000000001-0", nioktr="121000000001-0", executor=OTHER),
                item("rid", "rid", "621000000001-0", nioktr="АААА-А21-121000000001-0"),
                item("wrong", "report", "221000000002-0", nioktr="121000000002-0", executor=ORG),
                item("orphan", "report", "221000000003-0", executor=ORG),
                item("only", "nioktr", "121000000003-0", executor=ORG),
            ], corpus, "test")
            result = export_projects(corpus, out, inn=INN)
            self.assertEqual(result["counts"]["projects"], 2)
            self.assertEqual(result["counts"]["nioktr_versions"], 3)
            self.assertEqual(result["counts"]["reports"], 1)
            self.assertEqual(result["counts"]["rids"], 1)
            self.assertEqual(result["counts"]["projects_with_neither"], 1)
            with ZipFile(out) as z:
                projects = {p["project_id"]: p for p in map(json.loads, z.read("projects.jsonl").splitlines())}
            p = projects["121000000001-0"]
            self.assertEqual({v["source_key"] for v in p["nioktr_versions"]}, {"v1", "v2"})
            self.assertEqual(next(v["card"]["arbitrary"] for v in p["nioktr_versions"] if v["source_key"] == "v1"), {"keep": [1, 2]})
            self.assertEqual(p["reports"][0]["source_key"], "report")
            self.assertEqual(p["rids"][0]["source_key"], "rid")
            self.assertNotIn("121000000002-0", projects)
            with self.assertRaises(FileExistsError):
                export_projects(corpus, out, inn=INN)


if __name__ == "__main__":
    unittest.main()
