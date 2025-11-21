from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional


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


def parse_title_markdown(path: Path) -> Dict[str, Dict[str, str]]:
    """
    Parse markdown for user-specified resolutions.

    Entries are expected to have a line like:
      {"pmid": "12345", "doi": "10.x"}
    under the corresponding Neurostore section.
    Returns mapping neurostore_id -> {id_type: value}
    """
    resolutions: Dict[str, Dict[str, str]] = {}
    current_ns: Optional[str] = None

    with path.open("r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if line.startswith("### Neurostore `") and line.endswith("`"):
                current_ns = line.split("`")[1]
                continue
            if not current_ns:
                continue
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        resolutions[current_ns] = {k: str(v) for k, v in parsed.items()}
                except json.JSONDecodeError:
                    continue
    return resolutions


def choose_pmid(candidates: List[str]) -> Optional[str]:
    nums = []
    for c in candidates:
        digits = re.sub(r"\\D", "", str(c))
        if digits:
            try:
                nums.append((int(digits), c))
            except ValueError:
                continue
    if not nums:
        return None
    nums.sort(key=lambda x: x[0], reverse=True)
    return nums[0][1]


def choose_doi(candidates: List[str]) -> Optional[str]:
    preferred = [c for c in candidates if not str(c).lower().startswith("10.1101")]
    pool = preferred if preferred else candidates
    return pool[0] if pool else None


def choose_pmcid(candidates: List[str]) -> Optional[str]:
    nums = []
    for c in candidates:
        text = str(c).upper().replace("PMC", "").strip()
        text = re.sub(r"\\D", "", text)
        if text:
            try:
                nums.append((int(text), c))
            except ValueError:
                continue
    if not nums:
        return None
    nums.sort(key=lambda x: x[0], reverse=True)
    return nums[0][1]


def apply_resolutions(
    manifest: List[dict],
    manual_res: Dict[str, Dict[str, str]],
) -> List[dict]:
    for entry in manifest:
        neurostore_id = entry.get("neurostore")
        correct_ids = entry.get("correct_ids") or {}
        candidate_ids = entry.get("candidate_ids") or {}

        # Apply manual resolutions from markdown
        manual = manual_res.get(neurostore_id, {})
        for id_type, value in manual.items():
            correct_ids[id_type] = value

        # Heuristics only for remaining unknowns with multiple candidates
        for id_type, chooser in (
            ("pmid", choose_pmid),
            ("doi", choose_doi),
            ("pmcid", choose_pmcid),
        ):
            if correct_ids.get(id_type) != "unknown":
                continue
            candidates = candidate_ids.get(id_type) or []
            if len(candidates) < 2:
                continue
            guess = chooser(candidates)
            if guess:
                correct_ids[id_type] = guess

        # If everything remained unresolved, fall back to the originals with a PMCID carve-out
        if all(correct_ids.get(key) is None for key in ("pmid", "doi", "pmcid")):
            original_ids = entry.get("original_ids") or {}
            fallback = {
                "pmid": original_ids.get("pmid"),
                "doi": original_ids.get("doi"),
                "pmcid": original_ids.get("pmcid"),
            }
            pmcid_value = fallback.get("pmcid")
            # Avoid reusing PMC7976178; prefer another candidate when available
            if pmcid_value and str(pmcid_value).upper().replace(" ", "") == "PMC7976178":
                pmcid_alternates = [
                    c
                    for c in (candidate_ids.get("pmcid") or [])
                    if str(c).upper().replace(" ", "") != "PMC7976178"
                ]
                fallback["pmcid"] = choose_pmcid(pmcid_alternates) if pmcid_alternates else None

            correct_ids = fallback

        entry["correct_ids"] = correct_ids
    return manifest


def main(argv: Iterable[str] | None = None) -> None:
    args = list(argv) if argv is not None else sys.argv[1:]
    manifest_path = Path(args[0]) if args else Path("data/manifest_resolved.jsonl")
    md_path = Path(args[1]) if len(args) > 1 else Path("data/title_comparisons.md")
    output_path = Path(args[2]) if len(args) > 2 else Path("data/manifest_resolved_applied.jsonl")

    manifest = read_jsonl(manifest_path)
    manual_res = parse_title_markdown(md_path)
    updated = apply_resolutions(manifest, manual_res)
    slimmed = [{"neurostore": entry.get("neurostore"), "correct_ids": entry.get("correct_ids")} for entry in updated]
    write_jsonl(output_path, slimmed)
    print(f"Wrote updated manifest with applied resolutions to {output_path}")


if __name__ == "__main__":
    main()
