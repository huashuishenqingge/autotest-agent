"""Check archived V2 JUnit classifications locally without executing tasks."""
from collections import Counter
import hashlib
import json
from pathlib import Path
from xml.etree import ElementTree

from execution.results import _assertion_failure, classify_result
from web.experiments import dataset


def checked(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"Receipt mismatch for {path.name}")
    return raw


def main():
    data = dataset()
    for category in sorted({r["defect_type"] for r in data.rows}):
        rows = [r for r in data.rows if r["defect_type"] == category]
        verified = [r for r in rows if r["status"] == "verified"]
        confirmed = [r for r in rows if data.semantic[r["slot_id"]] == "confirmed"]
        print(category, "records", len(rows), "verified", len(verified), "confirmed", len(confirmed),
              "tasks", len({r["task_id"] for r in confirmed}), "/", len({r["task_id"] for r in rows}))
        print("Confirmed by method", Counter(r["group"] for r in confirmed))
        print("All outcomes", Counter(r["status"] for r in rows))
    refs = {}
    for row in data.rows:
        for ref in row["execution_refs"]:
            refs[ref["run_id"]] = (row, ref["label"])
        for ref in row["detached_repair_evidence"]:
            repair = json.loads(checked(Path(ref["path"]), ref["sha256"]))
            for label in ("baseline", "initial_failure", "reproduction", "independent_validation"):
                if repair[label]:
                    refs[repair[label]["run"]["run_id"]] = (row, label)
            for attempt in repair["attempts"]:
                for label in ("visible_run", "original_regression_run", "refreshed_failure"):
                    if attempt[label]:
                        refs[attempt[label]["run"]["run_id"]] = (row, label)
    if refs.keys() != data.runs.keys():
        raise ValueError("V2 run index does not match the execution and repair records")
    changes = Counter()
    affected = {}
    skip_runs = approved = 0
    for rid, run in data.runs.items():
        path = Path(run["artifact_directory"]) / "junit.xml"
        raw = checked(path, run["junit_sha256"])
        manifest = json.loads(checked(path.with_name("manifest.json"), run["actual_manifest_sha256"]))
        last = manifest["command"][-1]
        targets = json.loads(last) if last.startswith("[") else ()
        new = classify_result(rid, run["snapshot_digest"], run["exit_code"], raw,
                              image_id=manifest["image_id"], manifest=manifest["files"], test_targets=targets)
        if any(getattr(new, field) != run[field] for field in ("passed", "failed", "errors", "skipped")):
            raise ValueError(f"JUnit counts differ for {rid}")
        if new.skipped:
            skip_runs += 1
            approved += int(not new.has_unapproved_skips)
        kind = new.failure.kind.value if new.failure else None
        if kind == run["failure_kind"]:
            continue
        row, label = refs[rid]
        changes[(run["failure_kind"], kind, label)] += 1
        if label == "generated-only" and row["status"] == "verified":
            errors = sorted({f.get("message", "").partition(":")[0][:38]
                             for f in ElementTree.fromstring(raw).iter("failure") if not _assertion_failure(f)})
            affected[row["index"]] = (row["defect_type"], row["task_id"], row["group"],
                                      data.semantic[row["slot_id"]], errors)
    print("Checked", len(data.runs), "changed", changes.total())
    print("Runs with skips", skip_runs, "reviewed exceptions", approved, "unapproved", skip_runs - approved)
    for key, count in sorted(changes.items(), key=lambda item: str(item[0])):
        print(key, count)
    for index in sorted(affected):
        print(index, affected[index])


if __name__ == "__main__":
    main()
