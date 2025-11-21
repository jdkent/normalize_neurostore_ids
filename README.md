## Workflow

1. Prepare `.env` with any available keys (`EMAIL`, `PUBMED_API_KEY`, `PUBMED_TOOL`, `SEMANTIC_SCHOLAR_API_KEY`).
2. Run `python resolve_ids.py` to produce `data/manifest_resolved.jsonl` from `data/manifest.jsonl`.
3. Run `python apply_title_resolutions.py` (optionally with `data/title_comparisons.md`) to write `data/manifest_resolved_applied.jsonl`.
4. Run `python fill_missing_ids.py` to back-fill any remaining nulls into `data/manifest_resolved_completed.jsonl`.

Helper: `python print_title_comparisons.py` prints the unresolved title comparisons to aid manual edits of `data/title_comparisons.md`.
