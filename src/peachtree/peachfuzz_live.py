"""Live PeachTree <-> PeachFuzz integration (local, review-first).

Turns PeachFuzz reports, crash triage metadata, minimized reproducers, safe
corpus descriptions, and regression metadata from a *local* PeachFuzz checkout
into reviewed PeachTree dataset records, a manifest, and lineage artifacts.

Safety model:
- Local paths only. URLs / remote locations are rejected.
- Nothing here executes fuzz payloads, reproducers, or shell commands, and no
  network access is performed.
- Secret-like content and private keys are redacted; records that still look
  unsafe are dropped and listed in the blocked report.
- Outputs are review artifacts. This module never trains models, uploads
  datasets, or pushes to a branch.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .lineage import DatasetLineageBuilder
from .models import DatasetRecord, sha256_text
from .safety import SECRET_PATTERNS, SafetyGate

STABLE_CREATED_AT = "1970-01-01T00:00:00+00:00"
MAX_ARTIFACT_BYTES = 5_000_000
MAX_PREVIEW_CHARS = 400
_URL_SCHEMES = {"http", "https", "ssh", "git", "ftp", "ftps", "s3", "gs"}

_GITHUB_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
_AWS_KEY = re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")


class PeachFuzzIntegrationError(ValueError):
    """Raised when the integration input is not a safe local PeachFuzz checkout."""


def ensure_local_path(value: str | Path, label: str = "path") -> Path:
    """Return a resolved local path, rejecting URLs and remote-looking inputs."""
    text = str(value).strip()
    if not text:
        raise PeachFuzzIntegrationError(f"{label} is empty")
    parsed = urlparse(text)
    if parsed.scheme.lower() in _URL_SCHEMES or text.startswith("git@"):
        raise PeachFuzzIntegrationError(
            f"{label} must be a local path; remote locations are not allowed: {text}"
        )
    return Path(text).expanduser().resolve()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path: Path) -> Any:
    try:
        if path.stat().st_size > MAX_ARTIFACT_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None


def _clip(text: Any, limit: int = MAX_PREVIEW_CHARS) -> str:
    value = "" if text is None else str(text)
    value = value.replace("\x00", "")
    return value if len(value) <= limit else value[:limit] + "...[truncated]"


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.name


@dataclass
class BlockedArtifact:
    path: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "reason": self.reason}


@dataclass
class PeachFuzzIngestResult:
    records: list[DatasetRecord]
    blocked: list[BlockedArtifact] = field(default_factory=list)
    sources: dict[str, int] = field(default_factory=dict)
    redactions: int = 0
    report_files: list[str] = field(default_factory=list)


class PeachFuzzReportIngestor:
    """Collect local PeachFuzz artifacts and convert them into dataset records."""

    def __init__(
        self,
        peachfuzz_repo: str | Path,
        repo_name: str = "0ai-Cyberviser/peachfuzz",
        report_dir: str | Path | None = None,
        license_id: str = "apache-2.0",
        domain: str = "peachfuzz",
        safety_gate: SafetyGate | None = None,
    ) -> None:
        self.root = ensure_local_path(peachfuzz_repo, "peachfuzz repo")
        if not self.root.is_dir():
            raise PeachFuzzIntegrationError(f"peachfuzz repo is not a directory: {self.root}")
        if report_dir is None:
            self.report_dir = self.root / "reports"
        else:
            candidate = Path(str(report_dir)).expanduser()
            self.report_dir = ensure_local_path(
                candidate if candidate.is_absolute() else self.root / candidate, "report dir"
            )
        self.repo_name = repo_name
        self.license_id = license_id
        self.domain = domain
        self.safety_gate = safety_gate or SafetyGate()
        self._redactions = 0

    # ----- sanitizing -------------------------------------------------
    def _clean(self, text: Any, limit: int = MAX_PREVIEW_CHARS) -> str:
        value = _clip(text, limit)
        before = value
        value = self.safety_gate.sanitize(value)
        value = _GITHUB_TOKEN.sub("[REDACTED_SECRET]", value)
        value = _AWS_KEY.sub("[REDACTED_SECRET]", value)
        if value != before:
            self._redactions += 1
        return value

    def _unsafe_reason(self, text: str) -> str | None:
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                return "secret-like content remained after redaction"
        if _GITHUB_TOKEN.search(text) or _AWS_KEY.search(text):
            return "secret-like content remained after redaction"
        if "PRIVATE KEY-----" in text:
            return "private key material detected"
        if self.safety_gate._looks_like_private_data(text):
            return "personal-data-like content detected"
        return None

    def _record(
        self,
        *,
        instruction: str,
        user_input: str,
        output: str,
        source_path: str,
        source_digest: str,
        record_type: str,
    ) -> DatasetRecord | None:
        record = DatasetRecord(
            instruction=instruction,
            input=user_input,
            output=output,
            domain=self.domain,
            source_repo=self.repo_name,
            source_path=source_path,
            source_digest=source_digest,
            license_id=self.license_id,
            record_type=record_type,
            quality_score=0.8,
            safety_score=1.0,
            created_at=STABLE_CREATED_AT,
        )
        return record

    # ----- collection ---------------------------------------------------
    def collect(self) -> PeachFuzzIngestResult:
        records: list[DatasetRecord] = []
        blocked: list[BlockedArtifact] = []
        counts: dict[str, int] = {}
        report_files: list[str] = []
        seen: set[str] = set()

        def add(record: DatasetRecord | None, kind: str, path_label: str) -> None:
            if record is None:
                return
            reason = self._unsafe_reason(f"{record.instruction}\n{record.input}\n{record.output}")
            if reason:
                blocked.append(BlockedArtifact(path_label, reason))
                return
            if record.id in seen:
                return
            seen.add(record.id)
            records.append(record)
            counts[kind] = counts.get(kind, 0) + 1

        for record, label in self._run_summaries(report_files):
            add(record, "fuzz_run_summary", label)
        for record, label in self._crash_families(report_files):
            add(record, "crash_family", label)
        for record, label in self._minimized(report_files):
            add(record, "minimized_reproducer", label)
        for record, label in self._regression_tests(report_files):
            add(record, "regression_metadata", label)
        for record, label in self._triage_notes(report_files):
            add(record, "triage_note", label)
        for record, label in self._corpus_descriptions(report_files):
            add(record, "corpus_description", label)

        records.sort(key=lambda r: (r.record_type, r.source_path, r.id))
        return PeachFuzzIngestResult(
            records=records,
            blocked=blocked,
            sources=counts,
            redactions=self._redactions,
            report_files=sorted(set(report_files)),
        )

    def _summary_paths(self) -> list[Path]:
        if not self.report_dir.is_dir():
            return []
        return sorted(p for p in self.report_dir.glob("*-summary.json") if p.is_file())

    def _run_summaries(self, report_files: list[str]):
        for path in self._summary_paths():
            data = _load_json(path)
            if not isinstance(data, dict):
                continue
            label = _rel(path, self.root)
            report_files.append(label)
            target = self._clean(data.get("target_name", "unknown"), 80)
            raw_crashes = data.get("crashes")
            crashes: list[Any] = raw_crashes if isinstance(raw_crashes, list) else []
            severities: dict[str, int] = {}
            exceptions: dict[str, int] = {}
            for crash in crashes:
                if isinstance(crash, dict):
                    sev = str(crash.get("severity", "unknown"))
                    exc = str(crash.get("exception_type", "unknown"))
                    severities[sev] = severities.get(sev, 0) + 1
                    exceptions[exc] = exceptions.get(exc, 0) + 1
            backend = "peachtrace" if "peachtrace" in path.name else "deterministic"
            yield self._record(
                instruction="Summarize this PeachFuzz defensive fuzzing run for dataset review.",
                user_input=(
                    f"Report: {label}\nTarget: {target}\nBackend: {backend}\n"
                    f"Iterations: {data.get('iterations', 0)}\n"
                    f"Corpus inputs: {data.get('corpus_inputs', 0)}"
                ),
                output=(
                    f"PeachFuzz ran {data.get('iterations', 0)} local iterations against the "
                    f"owned '{target}' parser target using the {backend} backend and recorded "
                    f"{len(crashes)} crash findings. Run status ok={bool(data.get('ok', not crashes))}. "
                    f"Severity counts: {json.dumps(severities, sort_keys=True)}. "
                    f"Exception counts: {json.dumps(exceptions, sort_keys=True)}. "
                    "Findings describe local parser robustness only and require human review "
                    "before any dataset release."
                ),
                source_path=label,
                source_digest=_sha256_file(path),
                record_type="fuzz_run_summary",
            ), label

        summary = self.report_dir / "summary.json"
        if summary.is_file():
            data = _load_json(summary)
            if isinstance(data, dict):
                label = _rel(summary, self.root)
                report_files.append(label)
                targets = data.get("targets", [])
                yield self._record(
                    instruction="Summarize the aggregated PeachFuzz telemetry for dataset review.",
                    user_input=f"Report: {label}\nTargets: {json.dumps(targets, sort_keys=True)}",
                    output=(
                        f"Aggregated PeachFuzz telemetry covers {data.get('runs', 0)} runs and "
                        f"{data.get('crashes', 0)} crashes across targets "
                        f"{json.dumps(targets, sort_keys=True)}. Minimized artifacts: "
                        f"{data.get('minimized', 0)}. Reproducers: {data.get('reproducers', 0)}. "
                        "Telemetry is local-only and is a review artifact, not a release."
                    ),
                    source_path=label,
                    source_digest=_sha256_file(summary),
                    record_type="fuzz_run_summary",
                ), label

    def _iter_crashes(self):
        for path in self._summary_paths():
            data = _load_json(path)
            if isinstance(data, dict) and isinstance(data.get("crashes"), list):
                for crash in data["crashes"]:
                    if isinstance(crash, dict):
                        yield path, crash
        crash_dir = self.report_dir / "crashes"
        if crash_dir.is_dir():
            for path in sorted(crash_dir.glob("*.json")):
                crash = _load_json(path)
                if isinstance(crash, dict):
                    yield path, crash

    def _crash_families(self, report_files: list[str]):
        families: dict[tuple[str, str, str], dict[str, Any]] = {}
        for path, crash in self._iter_crashes():
            label = _rel(path, self.root)
            report_files.append(label)
            key = (
                str(crash.get("target_name", "unknown")),
                str(crash.get("exception_type", "unknown")),
                str(crash.get("message", "")),
            )
            family = families.setdefault(
                key, {"count": 0, "digests": set(), "severities": set(), "sources": set(), "preview": ""}
            )
            family["count"] += 1
            if crash.get("payload_sha256"):
                family["digests"].add(str(crash["payload_sha256"]))
            family["severities"].add(str(crash.get("severity", "unknown")))
            family["sources"].add(label)
            if not family["preview"]:
                family["preview"] = str(crash.get("payload_preview", ""))

        for (target, exception, message), family in sorted(families.items()):
            sources = sorted(family["sources"])
            digests = sorted(family["digests"])
            preview = self._clean(family["preview"])
            yield self._record(
                instruction=(
                    "Analyze this PeachFuzz crash family and explain the parser failure for defensive triage."
                ),
                user_input=(
                    f"Target: {self._clean(target, 80)}\nException: {self._clean(exception, 120)}\n"
                    f"Message: {self._clean(message, 300)}\nPayload preview (sanitized): {preview}"
                ),
                output=(
                    f"Crash family on local target '{self._clean(target, 80)}': "
                    f"{self._clean(exception, 120)} with message '{self._clean(message, 300)}'. "
                    f"Observed {family['count']} time(s) across {len(digests)} unique payload digest(s). "
                    f"Reported severity: {', '.join(sorted(family['severities']))}. "
                    "Defensive guidance: add strict input validation and a regression test for this "
                    "failure signature, then confirm the fix locally. This record is triage metadata "
                    "for review and is not an exploitation procedure."
                ),
                source_path=sources[0],
                source_digest=sha256_text("|".join(digests) or f"{target}:{exception}:{message}"),
                record_type="crash_triage",
            ), sources[0]

    def _minimized(self, report_files: list[str]):
        minimized_dir = self.report_dir / "minimized"
        if not minimized_dir.is_dir():
            return
        for path in sorted(minimized_dir.glob("*.json")):
            data = _load_json(path)
            if not isinstance(data, dict):
                continue
            label = _rel(path, self.root)
            report_files.append(label)
            raw_signature = data.get("signature")
            signature: dict[str, Any] = raw_signature if isinstance(raw_signature, dict) else {}
            target = self._clean(data.get("target_name", "unknown"), 80)
            yield self._record(
                instruction="Describe this minimized PeachFuzz reproducer and its regression value.",
                user_input=(
                    f"Artifact: {label}\nTarget: {target}\n"
                    f"Exception: {self._clean(signature.get('exception_type', 'unknown'), 120)}\n"
                    f"Minimized payload preview (sanitized): {self._clean(data.get('payload_preview', ''))}"
                ),
                output=(
                    f"The minimized reproducer for local target '{target}' shrank the crashing input "
                    f"from {data.get('original_size', 'unknown')} to {data.get('minimized_size', 'unknown')} "
                    f"bytes ({data.get('reduction_percent', 'unknown')}% reduction) after "
                    f"{data.get('attempts', 'unknown')} attempts. Reproduced: {bool(data.get('reproduced'))}. "
                    f"Failure signature: {self._clean(signature.get('exception_type', 'unknown'), 120)} / "
                    f"{self._clean(signature.get('message_substring', ''), 200)}. "
                    "Keep the minimized input as a local regression seed after review."
                ),
                source_path=label,
                source_digest=_sha256_file(path),
                record_type="minimized_reproducer",
            ), label

    def _regression_tests(self, report_files: list[str]):
        candidates: list[Path] = []
        for directory in (self.root / "tests" / "regression", self.report_dir / "reproducers"):
            if directory.is_dir():
                candidates.extend(sorted(p for p in directory.glob("test_repro_*.py") if p.is_file()))
        for path in candidates:
            label = _rel(path, self.root)
            report_files.append(label)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            target = re.search(r"Generated for target:\s*(\S+)", text)
            digest = re.search(r"Payload SHA-256:\s*([0-9a-fA-F]+)", text)
            name = re.search(r"def\s+(test_\w+)", text)
            yield self._record(
                instruction="Summarize this PeachFuzz regression reproducer metadata.",
                user_input=(
                    f"Reproducer: {label}\nTarget: {target.group(1) if target else 'unknown'}\n"
                    f"Test: {name.group(1) if name else path.stem}"
                ),
                output=(
                    f"Regression reproducer '{name.group(1) if name else path.stem}' guards local target "
                    f"'{target.group(1) if target else 'unknown'}' against payload digest "
                    f"{digest.group(1)[:16] if digest else 'unknown'}. The reproducer source is referenced "
                    "by path and digest only; PeachTree does not execute it. Run it in the PeachFuzz "
                    "test suite after review."
                ),
                source_path=label,
                source_digest=_sha256_file(path),
                record_type="regression_metadata",
            ), label

    def _triage_notes(self, report_files: list[str]):
        candidates: list[Path] = []
        for directory in (self.report_dir, self.root / "docs"):
            if directory.is_dir():
                candidates.extend(
                    sorted(
                        p
                        for p in directory.rglob("*")
                        if p.is_file()
                        and "triage" in p.name.lower()
                        and p.suffix.lower() in {".md", ".txt", ".json"}
                    )
                )
        for path in candidates:
            label = _rel(path, self.root)
            report_files.append(label)
            try:
                if path.stat().st_size > MAX_ARTIFACT_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cleaned = self._clean(text, 1500)
            yield self._record(
                instruction="Summarize these PeachFuzz crash triage notes for dataset review.",
                user_input=f"Triage notes: {label}\n\n{cleaned}",
                output=(
                    f"Triage notes in '{label}' document local crash investigation results. "
                    f"Key content (sanitized): {' '.join(cleaned.split())[:600]}"
                ),
                source_path=label,
                source_digest=_sha256_file(path),
                record_type="triage_note",
            ), label

    def _corpus_descriptions(self, report_files: list[str]):
        corpus = self.root / "corpus"
        if not corpus.is_dir():
            return
        groups: dict[str, list[Path]] = {}
        for path in sorted(corpus.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(corpus)
            if "generated" in rel.parts or "peachtree" in rel.parts:
                continue
            group = rel.parts[0] if len(rel.parts) > 1 else "."
            groups.setdefault(group, []).append(path)
        for group, files in sorted(groups.items()):
            entries = []
            total = 0
            digests = []
            for path in files:
                size = path.stat().st_size
                total += size
                digest = _sha256_file(path)
                digests.append(digest)
                entries.append(f"{path.relative_to(corpus).as_posix()} ({size} bytes, sha256 {digest[:12]})")
            label = f"corpus/{group}" if group != "." else "corpus"
            report_files.append(label)
            listing = self._clean("\n".join(entries), 1500)
            yield self._record(
                instruction="Describe this PeachFuzz seed corpus for safe dataset lineage.",
                user_input=f"Corpus: {label}\nFiles: {len(files)}\n{listing}",
                output=(
                    f"The '{group}' seed corpus contains {len(files)} local seed file(s) totalling "
                    f"{total} bytes. Seeds are described by name, size, and digest only; raw seed "
                    "contents are not copied into the dataset. Use reviewed seeds for local, owned "
                    "parser testing only."
                ),
                source_path=label,
                source_digest=sha256_text("|".join(digests)),
                record_type="corpus_description",
            ), label


def build_peachfuzz_dataset(
    peachfuzz_repo: str | Path,
    dataset_path: str | Path = "data/datasets/peachfuzz-instruct.jsonl",
    manifest_path: str | Path = "data/manifests/peachfuzz.json",
    lineage_path: str | Path | None = "reports/peachfuzz-lineage.json",
    lineage_markdown_path: str | Path | None = "reports/peachfuzz-lineage.md",
    integration_report_path: str | Path | None = "reports/peachfuzz-integration.json",
    repo_name: str = "0ai-Cyberviser/peachfuzz",
    report_dir: str | Path | None = None,
    license_id: str = "apache-2.0",
    domain: str = "peachfuzz",
) -> dict[str, Any]:
    """Build the PeachFuzz integration dataset, manifest, lineage, and report."""
    ingestor = PeachFuzzReportIngestor(
        peachfuzz_repo,
        repo_name=repo_name,
        report_dir=report_dir,
        license_id=license_id,
        domain=domain,
    )
    result = ingestor.collect()

    dataset = Path(dataset_path)
    manifest_file = Path(manifest_path)
    dataset.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    dataset.write_text(
        "\n".join(record.to_jsonl() for record in result.records) + ("\n" if result.records else ""),
        encoding="utf-8",
    )
    manifest = {
        "dataset_path": str(dataset),
        "record_count": len(result.records),
        "source_count": len(result.report_files),
        "domain": domain,
        "builder_version": "0.9.0",
        "integration": "peachfuzz-live",
        "source_repo": repo_name,
        "source_digests": sorted({record.source_digest for record in result.records}),
        "record_types": dict(sorted(result.sources.items())),
        "review_required": True,
        "human_approval_required_before_release": True,
        "policy": {
            "local_owned_ingestion_only": True,
            "network_access": False,
            "payload_execution": False,
            "automatic_training": False,
            "secret_filtering": True,
            "license_filtering": True,
            "provenance_required": True,
        },
    }
    manifest_file.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    lineage_outputs: dict[str, str] = {}
    if lineage_path or lineage_markdown_path:
        lineage = DatasetLineageBuilder().from_dataset(dataset, manifest_file)
        if lineage_path:
            out = Path(lineage_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(lineage.to_json() + "\n", encoding="utf-8")
            lineage_outputs["lineage_json"] = str(out)
        if lineage_markdown_path:
            out = Path(lineage_markdown_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(lineage.to_markdown() + "\n", encoding="utf-8")
            lineage_outputs["lineage_markdown"] = str(out)

    report = {
        "integration": "peachfuzz-live",
        "peachfuzz_repo": str(ingestor.root),
        "report_dir": str(ingestor.report_dir),
        "dataset": str(dataset),
        "manifest": str(manifest_file),
        "records": len(result.records),
        "record_types": dict(sorted(result.sources.items())),
        "report_files": result.report_files,
        "blocked": [item.to_dict() for item in result.blocked],
        "blocked_count": len(result.blocked),
        "redactions": result.redactions,
        "review_required": True,
        **lineage_outputs,
    }
    if integration_report_path:
        out = Path(integration_report_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


__all__ = [
    "PeachFuzzIntegrationError",
    "PeachFuzzReportIngestor",
    "build_peachfuzz_dataset",
    "ensure_local_path",
]
