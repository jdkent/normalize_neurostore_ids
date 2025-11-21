from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from resolve_ids import (
    OpenAlexClient,
    PubMedClient,
    SemanticScholarClient,
    load_env,
    normalize_id,
)


def read_jsonl(path: Path) -> List[dict]:
    items: List[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return items


def write_jsonl(path: Path, items: Iterable[dict]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for obj in items:
            f.write(json.dumps(obj) + "\n")


def collect_seeds(manifest: List[dict]) -> Dict[str, List[str]]:
    seeds: Dict[str, List[str]] = {"pmid": [], "pmcid": [], "doi": []}
    for entry in manifest:
        correct_ids = entry.get("correct_ids") or {}
        for id_type in ("pmid", "doi", "pmcid"):
            val = correct_ids.get(id_type)
            norm = normalize_id(id_type, val)
            if norm:
                seeds[id_type].append(norm)
    for key in seeds:
        seeds[key] = list(dict.fromkeys(seeds[key]))
    return seeds


def lookup_all(
    seeds: Dict[str, List[str]],
    pubmed: PubMedClient,
    oa: Optional[OpenAlexClient],
    s2: Optional[SemanticScholarClient],
) -> Tuple[Dict[str, Dict[str, dict]], Dict[str, Dict[str, dict]], Dict[str, Dict[str, dict]]]:
    pubmed_res: Dict[str, Dict[str, dict]] = {}
    for id_type in ("pmid", "pmcid", "doi"):
        pubmed_res[id_type] = pubmed.lookup_batch(id_type, seeds[id_type])

    oa_res: Dict[str, Dict[str, dict]] = {"pmid": {}, "doi": {}}
    if oa:
        oa_res["pmid"] = oa.lookup_batch("pmid", seeds["pmid"])
        oa_res["doi"] = oa.lookup_batch("doi", seeds["doi"])

    s2_res: Dict[str, Dict[str, dict]] = {"pmid": {}, "doi": {}}
    if s2:
        s2_res["pmid"] = s2.lookup_batch("pmid", seeds["pmid"])
        s2_res["doi"] = s2.lookup_batch("doi", seeds["doi"])

    return pubmed_res, oa_res, s2_res


def resolve_missing(
    manifest: List[dict],
    pubmed_res: Dict[str, Dict[str, dict]],
    oa_res: Dict[str, Dict[str, dict]],
    s2_res: Dict[str, Dict[str, dict]],
) -> Tuple[List[dict], int]:
    filled_count = 0

    def pick_from_sources(target: str, entry_seeds: List[Tuple[str, str]]) -> Optional[str]:
        for source in (pubmed_res, oa_res, s2_res):
            for seed_type, seed_val in entry_seeds:
                record = (source.get(seed_type) or {}).get(seed_val)
                if record:
                    candidate = record.get(target)
                    if candidate:
                        return candidate
        return None

    for entry in manifest:
        correct_ids = entry.get("correct_ids") or {}
        entry_seeds: List[Tuple[str, str]] = []
        for id_type in ("pmid", "doi", "pmcid"):
            val = correct_ids.get(id_type)
            norm = normalize_id(id_type, val)
            if norm:
                entry_seeds.append((id_type, norm))

        changed = False
        for target in ("pmid", "doi", "pmcid"):
            if correct_ids.get(target) is not None:
                continue
            candidate = pick_from_sources(target, entry_seeds)
            if candidate:
                correct_ids[target] = candidate
                entry_seeds.append((target, normalize_id(target, candidate) or candidate))
                changed = True

        if changed:
            filled_count += 1
        entry["correct_ids"] = correct_ids

    return manifest, filled_count


def main(argv: Iterable[str] | None = None) -> None:
    args = list(argv) if argv is not None else sys.argv[1:]
    input_path = Path(args[0]) if args else Path("data/manifest_resolved_applied.jsonl")
    output_path = Path(args[1]) if len(args) > 1 else Path("data/manifest_resolved_completed.jsonl")

    load_env(Path(".env"))
    email = os.environ.get("EMAIL") or "example@example.com"
    pubmed_key = os.environ.get("PUBMED_API_KEY")
    pubmed_tool = os.environ.get("PUBMED_TOOL", "ingestion-workflow")
    semantic_key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")

    manifest = read_jsonl(input_path)
    if not manifest:
        print(f"No entries found in {input_path}")
        return

    pubmed_client = PubMedClient(email, pubmed_key, pubmed_tool)
    oa_client = OpenAlexClient(email)
    s2_client = SemanticScholarClient(semantic_key) if semantic_key else None

    seeds = collect_seeds(manifest)
    pubmed_res, oa_res, s2_res = lookup_all(seeds, pubmed_client, oa_client, s2_client)

    updated_manifest, filled_count = resolve_missing(manifest, pubmed_res, oa_res, s2_res)
    write_jsonl(output_path, updated_manifest)

    print(f"Filled IDs for {filled_count} entries; wrote output to {output_path}")


if __name__ == "__main__":
    main()
