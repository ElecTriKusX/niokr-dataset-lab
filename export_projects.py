"""Export complete organisation projects from the local immutable corpus."""
import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

from gisnauka_parser import read_db, reg_key

HERE = Path(__file__).resolve().parent
# Verified organisation identifier crosswalk. No online lookup or name matching.
INN_TO_OGRN = {"7202010861": "1027200780749"}


def organisation_matches(obj, inn, ogrn):
    if not isinstance(obj, dict):
        return False
    actual_inn = str(obj.get("inn") or "").strip()
    actual_ogrn = str(obj.get("ogrn") or "").strip()
    # Conflicting explicit identifiers are never silently accepted.
    if inn and actual_inn and actual_inn != inn:
        return False
    if ogrn and actual_ogrn and actual_ogrn != ogrn:
        return False
    return bool((inn and actual_inn == inn) or (ogrn and actual_ogrn == ogrn))


def roles(card, inn, ogrn, include_coexecutors=False):
    matches = []
    if organisation_matches(card.get("executor"), inn, ogrn):
        matches.append("executor")
    if include_coexecutors:
        others = card.get("coexecutors") or []
        if isinstance(others, dict):
            others = [others]
        if isinstance(others, list):
            for i, org in enumerate(others):
                if organisation_matches(org, inn, ogrn):
                    matches.append(f"coexecutors[{i}]")
    return matches


def decoded(row):
    return json.loads(row["raw_json"].decode("utf-8-sig"))


def envelope(row, card=None):
    return {
        "source_key": row["source_key"],
        "registration": row["registration"],
        "raw_sha256": row["raw_hash"],
        "card": decoded(row) if card is None else card,
    }


def unique_documents(rows):
    return len({r["registration"] or ("PATH:" + r["source_key"]) for r in rows})


def export_projects(corpus, output, inn=None, ogrn=None, include_coexecutors=False):
    if inn is not None:
        inn = str(inn).strip()
        if len(inn) != 10 or not inn.isascii() or not inn.isdigit():
            raise ValueError("Organisation INN must contain exactly 10 digits")
        known = INN_TO_OGRN.get(inn)
        if known and ogrn and known != ogrn:
            raise ValueError("INN and OGRN disagree with the verified mapping")
        ogrn = ogrn or known
        if not ogrn:
            raise ValueError("Unknown INN: provide a verified --ogrn as well")
    if ogrn is not None:
        ogrn = str(ogrn).strip()
        if len(ogrn) != 13 or not ogrn.isascii() or not ogrn.isdigit():
            raise ValueError("Organisation OGRN must contain exactly 13 digits")
    if not (inn or ogrn):
        raise ValueError("Provide --inn or --ogrn")

    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    if output.suffix.lower() != ".zip":
        raise ValueError("Output must be a ZIP archive")
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
    try:
        with read_db(corpus, "corpus") as (db, meta):
            # One scan of NIOKTR JSON, no audit/eligibility filters.
            selected = {}
            n = 0
            for row in db.execute(
                "SELECT source_key,registration,raw_json FROM cards "
                "WHERE kind='nioktr' ORDER BY source_key"
            ):
                n += 1
                match = roles(decoded(row), inn, ogrn, include_coexecutors)
                if match:
                    key = row["registration"] or ("PATH:" + row["source_key"])
                    selected.setdefault(key, []).append({
                        "source_key": row["source_key"], "roles": match,
                    })
                if n % 25000 == 0:
                    print(f"Scanned {n} NIOKTR cards; selected {len(selected)} projects", flush=True)

            counts = Counter()
            with ZipFile(tmp, "w", compression=ZIP_DEFLATED, compresslevel=6) as z:
                with z.open("projects.jsonl", "w", force_zip64=True) as f:
                    for key, evidence in sorted(selected.items()):
                        missing_reg = key.startswith("PATH:")
                        if missing_reg:
                            versions = list(db.execute(
                                "SELECT * FROM cards WHERE source_key=?",
                                (key[5:],),
                            ))
                            children = []
                            counts["projects_without_registration"] += 1
                        else:
                            versions = list(db.execute(
                                "SELECT * FROM cards WHERE kind='nioktr' AND registration=? "
                                "ORDER BY created_date DESC,source_key", (key,)
                            ))
                            children = list(db.execute(
                                "SELECT * FROM cards WHERE project_link=? "
                                "AND kind IN ('report','rid') ORDER BY kind,created_date,source_key",
                                (key,),
                            ))
                        nioktr_versions = [envelope(r) for r in versions]
                        reports, rids = [], []
                        for row in children:
                            card = decoded(row)
                            # Validate the indexed link against the original explicit reference.
                            link = card.get("nioktr")
                            if not isinstance(link, str) or reg_key(link) != key:
                                raise ValueError(f"Incorrect indexed project link: {row['source_key']}")
                            (reports if row["kind"] == "report" else rids).append(envelope(row, card))
                        nr, nd = unique_documents(reports), unique_documents(rids)
                        obj = {
                            "project_id": key,
                            "organisation_matches": evidence,
                            "nioktr_versions": nioktr_versions,
                            "reports": reports,
                            "rids": rids,
                            "counts": {
                                "nioktr_versions": len(versions),
                                "report_versions": len(reports),
                                "rid_versions": len(rids),
                                "reports": nr,
                                "rids": nd,
                            },
                        }
                        counts["projects"] += 1
                        counts["nioktr_versions"] += len(versions)
                        counts["matched_nioktr_versions"] += len(evidence)
                        counts["report_versions"] += len(reports)
                        counts["rid_versions"] += len(rids)
                        counts["reports"] += nr
                        counts["rids"] += nd
                        counts["projects_with_reports"] += bool(reports)
                        counts["projects_with_rids"] += bool(rids)
                        counts["projects_with_both"] += bool(reports and rids)
                        counts["projects_with_neither"] += not (reports or rids)
                        if len(evidence) != len(versions):
                            counts["projects_with_unmatched_nioktr_versions"] += 1
                        f.write((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                manifest = {
                    "kind": "organisation_projects",
                    "version": 1,
                    "complete": True,
                    "corpus_snapshot": meta["snapshot"],
                    "organisation": {"inn": inn, "ogrn": ogrn},
                    "selection": "executor_or_coexecutor" if include_coexecutors else "executor_only",
                    "link_rule": "exact_normalized_registration_from_nioktr_field",
                    "coverage_limit": "Only indexed explicit string links; missing or non-string references are not inferred.",
                    "scanned_nioktr_cards": n,
                    "counts": {k: counts[k] for k in (
                        "projects", "nioktr_versions", "matched_nioktr_versions",
                        "reports", "report_versions", "rids", "rid_versions",
                        "projects_with_reports", "projects_with_rids", "projects_with_both",
                        "projects_with_neither", "projects_without_registration",
                        "projects_with_unmatched_nioktr_versions",
                    )},
                }
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        if not counts["projects"]:
            raise ValueError("No matching projects; check the organisation identifiers")
        with ZipFile(tmp) as z:
            broken = z.testzip()
            if broken:
                raise ValueError(f"Archive integrity check failed: {broken}")
        if output.exists():
            raise FileExistsError(output)
        tmp.rename(output)
    finally:
        tmp.unlink(missing_ok=True)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=HERE / "config.json")
    parser.add_argument("--inn")
    parser.add_argument("--ogrn")
    parser.add_argument("--include-coexecutors", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    base = args.config.resolve().parent
    corpus = base / config["data_dir"] / "corpus.sqlite"
    results = base / config.get("results_dir", "results")
    if not (args.inn or args.ogrn):
        parser.error("Provide --inn or --ogrn")
    identifier = args.inn or args.ogrn
    suffix = "_with_coexecutors" if args.include_coexecutors else ""
    output = results / (args.out or Path(f"projects_{identifier}{suffix}.zip"))
    manifest = export_projects(corpus, output, args.inn, args.ogrn, args.include_coexecutors)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"Archive: {output}")


if __name__ == "__main__":
    main()
