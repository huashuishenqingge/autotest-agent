"""Replay five saved proposals in Docker. No model requests or evidence writes."""
import json
from pathlib import Path
from tempfile import mkdtemp

from experiments.tasks import load_pilots
from repair.fixtures import PROJECT_ROOT as ROOT, load_cases
from workflow.orchestrator import WorkflowReplayClient, run_case


def stages(record):
    repair = record["repair"]
    last = repair["attempts"][-1]
    return {
        "baseline": record["baseline"],
        "reference": record["reference"],
        "generated_only": record["generated_only"],
        "full_before": record["full_before"],
        "repair_baseline": repair["baseline"],
        "initial_failure": repair["initial_failure"],
        "reproduction": repair["reproduction"],
        "visible": last["visible_run"],
        "independent": repair["independent_validation"],
    }


def compare(saved, actual):
    if actual["status"] != "verified":
        return {"status": actual["status"], "matched": False}
    old, new = stages(saved), stages(actual)
    fields = ("exit_code", "passed", "failed", "errors", "skipped", "snapshot_digest")
    checks = {
        "cleanup": all(stage["cleanup_ok"] for stage in new.values()),
        "stage_results_and_snapshots": all(
            new[key]["run"][field] == old[key]["run"][field]
            for key in new for field in fields
        ),
        "same_sources": dict(saved["repair"]["final_sources"]) == dict(actual["repair"]["final_sources"]),
        "same_tests": saved["generation"]["files"] == list(actual["generation"]["files"]),
        "failure_reproduced": all(
            new[key]["run"]["failed"] > 0 and new[key]["run"]["failure"]["kind"] == "test_assertion"
            for key in ("generated_only", "full_before", "initial_failure", "reproduction")
        ),
    }
    return {
        "status": actual["status"], "matched": all(checks.values()), "checks": checks,
        "passed_failed": {k: [v["run"]["passed"], v["run"]["failed"]] for k, v in new.items()},
        "independent_snapshot": new["independent"]["run"]["snapshot_digest"],
    }


def main():
    base = ROOT / "artifacts/p08c1"
    base.mkdir(parents=True, exist_ok=True)
    dest = Path(mkdtemp(dir=base, prefix="replay-"))
    print(dest, flush=True)
    pilots = load_pilots(ROOT / "fixtures/p08a-controlled.json", ROOT / "validation/p08a-controlled.json")
    rows = []
    for name, inputs, manifest_key, image_key in (
        ("p08a-controlled-pilots", pilots, "manifest", "image_id"),
        ("p06-real-workflow", load_cases(), "fixture_manifest", "measurement_image_id"),
    ):
        history = json.loads((ROOT / f"evidence/{name}.json").read_bytes())
        cases, validation, manifest = inputs
        saved = {r["case_id"]: r for r in history["cases"]}
        if (manifest != history[manifest_key] or len(saved) != len(history["cases"])
                or set(saved) != {c["id"] for c in cases}):
            raise ValueError(f"Input or case mismatch in {name}")
        for case in cases:
            key = case["id"]
            actual = run_case(dict(case, require_coverage=True), validation[key],
                              client=WorkflowReplayClient(saved[key]), image_id=history[image_key],
                              artifact_root=dest)
            result = compare(saved[key], actual)
            rows.append({"case_id": key, "type": case.get("defect_type", "boundary"),
                         "history": name, "image_id": history[image_key], **result})
            print(key, result["status"], result.get("checks"), flush=True)
            (dest / "summary.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return 0 if len(rows) == 5 and all(r["matched"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
