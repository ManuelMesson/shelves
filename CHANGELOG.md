# Changelog

## Unreleased

## 0.6.0 — 2026-12-08

### Changed
- Read commands remain available during ingest. Context reads an existing index read-only;
  search returns results when recall logging is busy. Other reads still initialize a new
  index once; `context` and `misses list` require an existing index.
- Miss logging waits up to ten minutes for the writer and commits the miss and its full-text
  entry together.
- Freshness uses ingested content fingerprints and the canonical source set, reports a stale
  reason, and retains the three-hour age limit. Metadata-only timestamp changes stay fresh.

### Security
- Replace deprecated YAML dependencies with the maintained YAML organization fork while
  preserving canonical lock serialization bytes; update rustix and pin-project-lite.
- Upgrade bundled SQLite to 3.54.1 via rusqlite 0.41.1 and require serde_json 1.0.157
  or newer for RUSTSEC-2026-0459, RUSTSEC-2026-0649 and RUSTSEC-2026-0650.
- Enforce strict dependency warnings. The exact Chrono maintenance advisory
  RUSTSEC-2026-0543 has no patched release; its scoped exception is due for review
  by 2027-01-08. This is a maintenance exception, not a vulnerability waiver.

## 0.5.0 — 2026-09-29

- Add explicit row visibility, private grants, grant audit, and read filtering
  across query and report surfaces. Unmarked rows remain shared by default.
- Improve context ranking with bounded task memory, locale synonyms, and
  document-frequency damping.
- Add generic reference memories and deterministic query-time locale packs.
- Add a reproducible local gate and GitHub Actions workflow for Rust, Python,
  dependency audit, and public-content checks.
