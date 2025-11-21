from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Iterable, Iterator, List


def read_jsonl(path: Path) -> Iterator[dict]:
    """Yield objects from a JSONL file."""
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def format_entry(entry: dict) -> str:
    title_comp = entry.get("title_comparison") or {}
    neurostore_id = entry.get("neurostore", "")
    correct_ids = entry.get("correct_ids", {}) or {}
    candidate_ids = entry.get("candidate_ids", {}) or {}

    lines: List[str] = []
    lines.append(f"### Neurostore `{neurostore_id}`")
    neuro_title = title_comp.get("neurostore", "")
    lines.append(f"- Neurostore title: `{neuro_title or '<missing>'}`")

    unknown_sections: List[str] = []
    for id_type in ("pmid", "doi", "pmcid"):
        if correct_ids.get(id_type) != "unknown":
            continue
        candidates = candidate_ids.get(id_type) or []
        subsections: List[str] = []
        if not candidates:
            subsections.append("    - (no candidates)")
        else:
            for cand in candidates:
                title = title_comp.get(cand, "<title not recorded>")
                subsections.append(f"    - `{cand}` — `{title}`")
        section = [f"- Unknown {id_type} candidates:"]
        section.extend(subsections)
        unknown_sections.extend(section)

    if unknown_sections:
        lines.extend(unknown_sections)
    else:
        lines.append("- No unknown identifiers.")

    lines.append("")  # blank line for spacing
    return "\n".join(lines)


def build_markdown(path: Path) -> str:
    sections: List[str] = ["## Title Comparisons (candidates with differing titles)\n"]
    for entry in read_jsonl(path):
        if "title_comparison" not in entry:
            continue
        if not has_differing_candidate_titles(entry):
            continue
        sections.append(format_entry(entry))
    if len(sections) == 1:
        sections.append("_No entries with differing candidate titles found._\n")
    return "\n".join(sections)


def has_differing_candidate_titles(entry: dict) -> bool:
    title_comp = entry.get("title_comparison") or {}
    correct_ids = entry.get("correct_ids", {}) or {}
    candidate_ids = entry.get("candidate_ids", {}) or {}

    for id_type in ("pmid", "doi", "pmcid"):
        if correct_ids.get(id_type) != "unknown":
            continue
        candidates = candidate_ids.get(id_type) or []
        titles = []
        for cand in candidates:
            titles.append(title_comp.get(cand, "<title not recorded>"))
        if len(set(titles)) > 1:
            return True
    return False


def main(argv: Iterable[str] | None = None) -> None:
    args = list(argv) if argv is not None else sys.argv[1:]
    input_path = Path(args[0]) if args else Path("data/manifest_resolved.jsonl")
    output_path = Path(args[1]) if len(args) > 1 else Path("data/title_comparisons.md")

    markdown = build_markdown(input_path)
    output_path.write_text(markdown, encoding="utf-8")

    print(f"Wrote markdown to {output_path}")


if __name__ == "__main__":
    main()
