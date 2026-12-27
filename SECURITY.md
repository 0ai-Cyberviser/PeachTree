# Security Policy

PeachTree is a dataset-generation and provenance tool.

## Hard safety rules

- Do not ingest secrets, credentials, keys, tokens, or private personal data.
- Do not collect public repositories without license review.
- Do not train on unknown public code without provenance and policy review.
- Do not generate offensive exploit datasets for unauthorized use.
- Keep dataset manifests with all generated outputs.

## Fuzz report and PeachFuzz data safety boundaries

- PeachFuzz integration (`peachtree peachfuzz-live` and `peachtree-peachfuzz-live.yml`) ingests local, owned PeachFuzz checkouts only. Remote URLs are rejected.
- Fuzz reports, crash findings, minimized reproducers, regression metadata, triage notes, and corpus descriptions are treated as untrusted review artifacts.
- PeachTree does not execute fuzz payloads, reproducers, or crash inputs, and does not perform network scanning or contact third-party targets.
- Payload previews are sanitized. Secrets, tokens, and private keys are redacted or the affected record is blocked and reported.
- Seed corpora are described by file name, size, and digest only; raw seed contents are not copied into datasets.
- Generated PeachFuzz datasets are review candidates. They land through pull requests and need human approval before release bundles or trainer handoff. Nothing is trained automatically.
