from __future__ import annotations

import json
from pathlib import Path

import pytest

from peachtree.cli import main
from peachtree.peachfuzz_live import (
    PeachFuzzIntegrationError,
    PeachFuzzReportIngestor,
    build_peachfuzz_dataset,
    ensure_local_path,
)


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (dict, list)):
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        path.write_text(data, encoding="utf-8")


@pytest.fixture()
def peachfuzz_repo(tmp_path: Path) -> Path:
    root = tmp_path / "peachfuzz"
    crash = {
        "target_name": "json",
        "exception_type": "JSONDecodeError",
        "message": "Extra data: line 2 column 1 (char 69)",
        "payload_sha256": "abc123",
        "payload_preview": '{"endpoint":"/v1/ask"}\ntrailing',
        "severity": "medium",
    }
    secret_crash = dict(crash, message="leak", payload_preview="token=ghp_" + "A" * 36, payload_sha256="def456")
    _write(
        root / "reports" / "json-peachtrace-summary.json",
        {"target_name": "json", "iterations": 50, "corpus_inputs": 2, "ok": False, "crashes": [crash, secret_crash]},
    )
    _write(root / "reports" / "summary.json", {"runs": 50, "crashes": 2, "minimized": 1, "reproducers": 1, "targets": ["json"]})
    _write(root / "reports" / "crashes" / "json-abc123.json", crash)
    _write(
        root / "reports" / "minimized" / "json-abc123.json",
        {
            "target_name": "json",
            "original_size": 84,
            "minimized_size": 78,
            "reduction_percent": 7.14,
            "attempts": 12,
            "reproduced": True,
            "payload_preview": "{}\n0",
            "signature": {"exception_type": "JSONDecodeError", "message_substring": "Extra data"},
        },
    )
    _write(
        root / "tests" / "regression" / "test_repro_json_jsondecodeerror_abc123.py",
        '"""Auto-generated PeachFuzz regression reproducer.\n\nGenerated for target: json\nPayload SHA-256: abc123\n"""\n\ndef test_repro_json_jsondecodeerror_abc123() -> None:\n    pass\n',
    )
    _write(root / "reports" / "triage-notes.md", "Crash triage: malformed JSON with trailing data.\n")
    _write(root / "corpus" / "json_api" / "ask.json", '{"endpoint":"/v1/ask"}')
    _write(root / "corpus" / "generated" / "skip.json", "{}")
    return root


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_builds_dataset_manifest_and_lineage(peachfuzz_repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    report = build_peachfuzz_dataset(
        peachfuzz_repo,
        dataset_path=out / "data/datasets/peachfuzz-instruct.jsonl",
        manifest_path=out / "data/manifests/peachfuzz.json",
        lineage_path=out / "reports/peachfuzz-lineage.json",
        lineage_markdown_path=out / "reports/peachfuzz-lineage.md",
        integration_report_path=out / "reports/peachfuzz-integration.json",
    )
    records = _records(out / "data/datasets/peachfuzz-instruct.jsonl")
    assert records
    assert report["records"] == len(records)
    types = {record["record_type"] for record in records}
    assert {"fuzz_run_summary", "crash_triage", "minimized_reproducer", "regression_metadata", "triage_note", "corpus_description"} <= types
    for record in records:
        assert record["source_repo"] == "0ai-Cyberviser/peachfuzz"
        assert record["source_path"]
        assert record["source_digest"]
        assert record["license_id"] == "apache-2.0"
    manifest = json.loads((out / "data/manifests/peachfuzz.json").read_text(encoding="utf-8"))
    assert manifest["record_count"] == len(records)
    assert manifest["review_required"] is True
    assert manifest["policy"]["automatic_training"] is False
    assert (out / "reports/peachfuzz-lineage.json").exists()
    assert (out / "reports/peachfuzz-lineage.md").exists()


def test_output_is_deterministic(peachfuzz_repo: Path, tmp_path: Path) -> None:
    paths = []
    for name in ("a", "b"):
        dataset = tmp_path / name / "peachfuzz-instruct.jsonl"
        build_peachfuzz_dataset(
            peachfuzz_repo,
            dataset_path=dataset,
            manifest_path=tmp_path / name / "manifest.json",
            lineage_path=None,
            lineage_markdown_path=None,
            integration_report_path=None,
        )
        paths.append(dataset.read_text(encoding="utf-8"))
    assert paths[0] == paths[1]


def test_secrets_are_redacted(peachfuzz_repo: Path, tmp_path: Path) -> None:
    dataset = tmp_path / "dataset.jsonl"
    report = build_peachfuzz_dataset(
        peachfuzz_repo,
        dataset_path=dataset,
        manifest_path=tmp_path / "manifest.json",
        lineage_path=None,
        lineage_markdown_path=None,
        integration_report_path=None,
    )
    text = dataset.read_text(encoding="utf-8")
    assert "ghp_" + "A" * 36 not in text
    assert report["redactions"] >= 1


def test_private_key_records_are_blocked(peachfuzz_repo: Path) -> None:
    (peachfuzz_repo / "reports" / "triage-notes.md").write_text(
        "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    result = PeachFuzzReportIngestor(peachfuzz_repo).collect()
    assert all(record.record_type != "triage_note" for record in result.records)
    assert any("triage-notes" in item.path for item in result.blocked)


def test_corpus_descriptions_skip_generated_and_raw_contents(peachfuzz_repo: Path) -> None:
    result = PeachFuzzReportIngestor(peachfuzz_repo).collect()
    corpus = [record for record in result.records if record.record_type == "corpus_description"]
    assert len(corpus) == 1
    assert "corpus/generated" not in corpus[0].source_path
    assert "/v1/ask" not in corpus[0].input


@pytest.mark.parametrize("value", ["https://github.com/example/peachfuzz", "git@github.com:example/peachfuzz.git", "ssh://example/peachfuzz"])
def test_remote_locations_are_rejected(value: str) -> None:
    with pytest.raises(PeachFuzzIntegrationError):
        ensure_local_path(value)


def test_cli_rejects_remote_repo(capsys) -> None:
    code = main(["peachfuzz-live", "--peachfuzz-repo", "https://github.com/0ai-Cyberviser/peachfuzz"])
    assert code == 2
    assert "local path" in capsys.readouterr().out


def test_cli_builds_dataset_and_gates_pass(peachfuzz_repo: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["peachfuzz-live", "--peachfuzz-repo", str(peachfuzz_repo), "--fail-if-empty"]) == 0
    dataset = "data/datasets/peachfuzz-instruct.jsonl"
    assert Path(dataset).exists()
    assert main(["audit", "--dataset", dataset, "--domain", "peachfuzz"]) == 0
    assert main(["score", "--dataset", dataset, "--fail-on-gate", "--summary-only"]) == 0
    assert main(["dedup", "--source", dataset, "--output", "data/datasets/peachfuzz-instruct.dedup.jsonl"]) == 0
    assert main(["readiness", "--dataset", "data/datasets/peachfuzz-instruct.dedup.jsonl", "--fail-on-gate"]) == 0
    assert main(["license-gate", "--dataset", "data/datasets/peachfuzz-instruct.dedup.jsonl", "--fail-on-gate", "--summary-only"]) == 0
    assert main([
        "model-card",
        "--dataset",
        "data/datasets/peachfuzz-instruct.dedup.jsonl",
        "--model-name",
        "PeachFuzz-Live-Dataset",
        "--output",
        "reports/peachfuzz-model-card.md",
    ]) == 0
    assert Path("reports/peachfuzz-model-card.md").exists()


def test_cli_fail_if_empty(tmp_path: Path) -> None:
    empty = tmp_path / "empty-peachfuzz"
    empty.mkdir()
    code = main([
        "peachfuzz-live",
        "--peachfuzz-repo",
        str(empty),
        "--dataset",
        str(tmp_path / "d.jsonl"),
        "--manifest",
        str(tmp_path / "m.json"),
        "--lineage",
        str(tmp_path / "l.json"),
        "--lineage-markdown",
        str(tmp_path / "l.md"),
        "--report",
        str(tmp_path / "r.json"),
        "--fail-if-empty",
    ])
    assert code == 1


def test_workflow_is_manual_dispatchable_and_review_only() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/peachtree-peachfuzz-live.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "schedule:" in text
    assert "peter-evans/create-pull-request" in text
    assert "git push" not in text
    assert "upload-artifact" in text
