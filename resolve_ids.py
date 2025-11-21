from __future__ import annotations

import json
import os
import string
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from xml.etree import ElementTree

import requests


# ----------------------------
# Dataclasses for output shape
# ----------------------------
@dataclass
class CandidateIdentifier:
    pmid: List[str]
    doi: List[str]
    pmcid: List[str]


@dataclass
class Identifier:
    pmid: Optional[str]
    doi: Optional[str]
    pmcid: Optional[str]


@dataclass
class IDResolutionContainer:
    original_ids: Identifier
    candidate_ids: CandidateIdentifier
    correct_ids: Identifier
    title_comparison: Optional[dict]


@dataclass
class IDResolutionResult:
    neurostore: str
    payload: IDResolutionContainer


@dataclass
class WorkItem:
    neurostore: str
    original: Identifier
    candidates: Dict[str, set[str]]
    metadata: Dict[Tuple[str, str], Tuple[str, List[str]]]
    pmcid_to_pmid: Dict[str, str]


# ----------------------------
# Helpers
# ----------------------------
def load_env(env_path: Path) -> None:
    """Load a minimal .env without external dependency."""
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def sanitize_text(value: Optional[str]) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_only.lower()
    cleaned = "".join(ch for ch in lowered if ch not in string.punctuation)
    squashed = " ".join(cleaned.split())
    return squashed.strip()


def first_author_name(authors: Optional[Sequence[str]]) -> str:
    if not authors:
        return ""
    return sanitize_text(authors[0])


def normalize_id(id_type: str, value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    # text = text.split("/")[-1]  # drop URL prefixes if present
    if id_type == "pmid":
        return "".join(ch for ch in text if ch.isdigit())
    if id_type == "pmcid":
        cleaned = text.upper().replace(" ", "")
        if not cleaned.startswith("PMC"):
            cleaned = f"PMC{cleaned}"
        return cleaned
    if id_type == "doi":
        if text.lower().startswith("doi:"):
            text = text.split(":", 1)[1]
        if text.lower().startswith("https://doi.org/"):
            text = text.split("https://doi.org/", 1)[1]
        return text.strip().lower()
    return text


def retry_request(
    method: str,
    url: str,
    *,
    session: requests.Session,
    max_attempts: int = 3,
    initial_backoff: float = 1.0,
    **kwargs,
) -> requests.Response:
    """Simple exponential backoff retry helper."""
    attempt = 0
    backoff = initial_backoff
    while True:
        attempt += 1
        try:
            resp = session.request(method, url, timeout=30, **kwargs)
            resp.raise_for_status()
            return resp
        except (requests.RequestException, requests.Timeout) as exc:
            if attempt >= max_attempts:
                raise exc
            time.sleep(backoff)
            backoff = min(backoff * 2, 8)


# ----------------------------
# Client wrappers
# ----------------------------
class PubMedClient:
    BASE_URL = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
    EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    RATE_LIMIT_PER_SEC = 3
    BATCH_SIZE = 200

    def __init__(self, email: str, api_key: Optional[str], tool: str) -> None:
        self.email = email
        self.api_key = api_key
        self.tool = tool
        self._session = requests.Session()
        self._last_request = 0.0

    def _rate_limit_sleep(self) -> None:
        min_interval = 1 / self.RATE_LIMIT_PER_SEC
        elapsed = time.monotonic() - self._last_request
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_request = time.monotonic()

    def lookup_batch(self, id_type: str, values: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
        results: Dict[str, Dict[str, Optional[str]]] = {}
        clean_values = [normalize_id(id_type, v) for v in values]
        clean_values = [v for v in clean_values if v]
        if not clean_values:
            return results

        for idx in range(0, len(clean_values), self.BATCH_SIZE):
            batch = clean_values[idx : idx + self.BATCH_SIZE]
            params: List[Tuple[str, str]] = [
                ("email", self.email),
                ("format", "json"),
                ("ids", ",".join(batch)),
                ("tool", self.tool),
            ]
            if id_type in {"pmid", "pmcid", "doi"}:
                params.append(("idtype", id_type))
            if self.api_key:
                params.append(("api_key", self.api_key))
            try:
                self._rate_limit_sleep()
                resp = retry_request("get", self.BASE_URL, params=params, session=self._session)
                data = json.loads(resp.text)
                records = data.get("records") or []
                for rec in records:
                    if not isinstance(rec, dict):
                        continue
                    requested = normalize_id(id_type, rec.get("requested-id"))
                    if not requested:
                        continue
                    results[requested] = {
                        "pmid": normalize_id("pmid", rec.get("pmid")),
                        "pmcid": normalize_id("pmcid", rec.get("pmcid")),
                        "doi": normalize_id("doi", rec.get("doi")),
                    }
            except Exception:
                continue
        return results

    def metadata_by_pmid_batch(self, pmids: List[str]) -> Dict[str, Tuple[str, List[str]]]:
        results: Dict[str, Tuple[str, List[str]]] = {}
        clean_pmids = [normalize_id("pmid", v) for v in pmids]
        clean_pmids = [v for v in clean_pmids if v]
        if not clean_pmids:
            return results

        for idx in range(0, len(clean_pmids), self.BATCH_SIZE):
            batch = clean_pmids[idx : idx + self.BATCH_SIZE]
            params: List[Tuple[str, str]] = [
                ("db", "pubmed"),
                ("id", ",".join(batch)),
                ("retmode", "xml"),
                ("email", self.email),
                ("tool", self.tool),
            ]
            if self.api_key:
                params.append(("api_key", self.api_key))
            try:
                self._rate_limit_sleep()
                resp = retry_request("get", self.EFETCH_URL, params=params, session=self._session)
            except Exception:
                continue
            try:
                root = ElementTree.fromstring(resp.content)
            except ElementTree.ParseError:
                continue
            for article in root.findall(".//PubmedArticle"):
                pmid_el = article.find(".//PMID")
                pmid = normalize_id("pmid", pmid_el.text if pmid_el is not None else None)
                if not pmid:
                    continue
                title_el = article.find(".//ArticleTitle")
                title = "".join(title_el.itertext()).strip() if title_el is not None else ""
                author_list: List[str] = []
                for author in article.findall(".//AuthorList/Author"):
                    last = author.findtext("LastName", default="").strip()
                    fore = author.findtext("ForeName", default="").strip()
                    name = " ".join(part for part in [fore, last] if part)
                    if name:
                        author_list.append(name)
                results[pmid] = (title, author_list)
        return results


class SemanticScholarClient:
    BASE_URL = "https://api.semanticscholar.org/graph/v1/paper/batch"
    RATE_LIMIT_PER_SEC = 1
    BATCH_SIZE = 500

    def __init__(self, api_key: str) -> None:
        self._session = requests.Session()
        self._session.headers.update({"x-api-key": api_key})
        self._last_request = 0.0

    def _rate_limit_sleep(self) -> None:
        min_interval = 1 / self.RATE_LIMIT_PER_SEC
        elapsed = time.monotonic() - self._last_request
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_request = time.monotonic()

    def lookup_batch(self, id_type: str, values: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
        if id_type not in {"pmid", "doi"}:
            return {}
        prefixed = []
        for value in values:
            norm = normalize_id(id_type, value)
            if norm:
                prefix = "PMID" if id_type == "pmid" else "DOI"
                prefixed.append((norm, f"{prefix}:{norm}"))
        if not prefixed:
            return {}

        results: Dict[str, Dict[str, Optional[str]]] = {}
        for idx in range(0, len(prefixed), self.BATCH_SIZE):
            batch = prefixed[idx : idx + self.BATCH_SIZE]
            ids_payload = [pair[1] for pair in batch]
            try:
                self._rate_limit_sleep()
                resp = retry_request(
                    "post",
                    self.BASE_URL,
                    json={"ids": ids_payload},
                    params={"fields": "externalIds"},
                    session=self._session,
                )
                payload = resp.json()
            except Exception:
                continue
            if not isinstance(payload, list):
                continue
            for (norm, _), record in zip(batch, payload):
                if not isinstance(record, dict) or "error" in record:
                    continue
                external = record.get("externalIds") or {}
                results[norm] = {
                    "pmid": normalize_id("pmid", external.get("PubMed")),
                    "pmcid": normalize_id("pmcid", external.get("PubMedCentral")),
                    "doi": normalize_id("doi", external.get("DOI")),
                }
        return results

    def metadata_batch(self, pairs: List[Tuple[str, str]]) -> Dict[Tuple[str, str], Tuple[str, List[str]]]:
        # pairs: list of (id_type, value)
        clean: List[Tuple[str, str]] = []
        for id_type, value in pairs:
            if id_type not in {"pmid", "doi"}:
                continue
            norm = normalize_id(id_type, value)
            if norm:
                prefix = "PMID" if id_type == "pmid" else "DOI"
                clean.append((id_type, norm, f"{prefix}:{norm}"))  # type: ignore
        if not clean:
            return {}

        results: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
        for idx in range(0, len(clean), self.BATCH_SIZE):
            batch = clean[idx : idx + self.BATCH_SIZE]
            ids_payload = [entry[2] for entry in batch]
            try:
                self._rate_limit_sleep()
                resp = retry_request(
                    "post",
                    self.BASE_URL,
                    json={"ids": ids_payload},
                    params={"fields": "title,authors"},
                    session=self._session,
                )
                payload = resp.json()
            except Exception:
                continue
            if not isinstance(payload, list):
                continue
            for entry, record in zip(batch, payload):
                id_type, norm, _ = entry
                if not isinstance(record, dict) or "error" in record:
                    continue
                title = record.get("title") or ""
                authors_data = record.get("authors") or []
                authors: List[str] = []
                for author in authors_data:
                    if isinstance(author, dict) and author.get("name"):
                        authors.append(str(author["name"]))
                results[(id_type, norm)] = (title, authors)
        return results


class OpenAlexClient:
    BASE_URL = "https://api.openalex.org"
    RATE_LIMIT_PER_SEC = 10
    BATCH_SIZE = 100

    def __init__(self, email: str) -> None:
        self.email = email
        self._session = requests.Session()
        self._last_request = 0.0

    def _rate_limit_sleep(self) -> None:
        min_interval = 1 / self.RATE_LIMIT_PER_SEC
        elapsed = time.monotonic() - self._last_request
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_request = time.monotonic()

    def lookup_batch(self, id_type: str, values: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
        if id_type not in {"pmid", "doi"}:
            return {}
        clean_values = [normalize_id(id_type, v) for v in values]
        clean_values = [v for v in clean_values if v]
        if not clean_values:
            return {}

        results: Dict[str, Dict[str, Optional[str]]] = {}
        for idx in range(0, len(clean_values), self.BATCH_SIZE):
            batch = clean_values[idx : idx + self.BATCH_SIZE]
            params = {
                "filter": f"{id_type}:{'|'.join(batch)}",
                "per_page": str(self.BATCH_SIZE),
                "mailto": self.email,
                "select": "ids",
            }
            try:
                self._rate_limit_sleep()
                resp = retry_request(
                    "get",
                    f"{self.BASE_URL}/works",
                    params=params,
                    session=self._session,
                )
                payload = resp.json()
            except Exception:
                continue
            works = payload.get("results") or []
            for work in works:
                ids = work.get("ids") or {}
                pmid = normalize_id("pmid", ids.get("pmid"))
                doi = normalize_id("doi", ids.get("doi"))
                pmcid = normalize_id("pmcid", ids.get("pmcid"))
                requested = normalize_id(id_type, ids.get(id_type))
                if not requested:
                    # fallback to query key
                    continue
                results[requested] = {"pmid": pmid, "pmcid": pmcid, "doi": doi}
        return results

    def metadata(self, id_type: str, value: str) -> Optional[Tuple[str, List[str]]]:
        if id_type not in {"pmid", "doi"}:
            return None
        norm = normalize_id(id_type, value)
        if not norm:
            return None
        try:
            self._rate_limit_sleep()
            resp = retry_request(
                "get",
                f"{self.BASE_URL}/works/{id_type}:{norm}",
                params={"mailto": self.email, "select": "title,authorships"},
                session=self._session,
            )
            payload = resp.json()
        except Exception:
            return None
        title = payload.get("title") or ""
        authorships = payload.get("authorships") or []
        authors: List[str] = []
        for auth in authorships:
            if isinstance(auth, dict):
                author = auth.get("author") or {}
                name = author.get("display_name")
                if name:
                    authors.append(str(name))
        return (title, authors)

    def metadata_batch(self, id_type: str, values: List[str]) -> Dict[Tuple[str, str], Tuple[str, List[str]]]:
        if id_type not in {"pmid", "doi"}:
            return {}
        clean_values = [normalize_id(id_type, v) for v in values]
        clean_values = [v for v in clean_values if v]
        if not clean_values:
            return {}

        results: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
        for idx in range(0, len(clean_values), self.BATCH_SIZE):
            batch = clean_values[idx : idx + self.BATCH_SIZE]
            params = {
                "filter": f"{id_type}:{'|'.join(batch)}",
                "per_page": str(self.BATCH_SIZE),
                "mailto": self.email,
                "select": "ids,title,authorships",
            }
            try:
                self._rate_limit_sleep()
                resp = retry_request(
                    "get",
                    f"{self.BASE_URL}/works",
                    params=params,
                    session=self._session,
                )
                payload = resp.json()
            except Exception:
                continue
            works = payload.get("results") or []
            for work in works:
                ids = work.get("ids") or {}
                resolved = normalize_id(id_type, ids.get(id_type))
                if not resolved:
                    continue
                title = work.get("title") or ""
                authorships = work.get("authorships") or []
                authors: List[str] = []
                for auth in authorships:
                    if isinstance(auth, dict):
                        author = auth.get("author") or {}
                        name = author.get("display_name")
                        if name:
                            authors.append(str(name))
                results[(id_type, resolved)] = (title, authors)
        return results


# ----------------------------
# Core resolution logic
# ----------------------------
def collect_candidates_batched(
    items: List[WorkItem],
    pubmed: PubMedClient,
    s2: Optional[SemanticScholarClient],
    oa: Optional[OpenAlexClient],
) -> None:
    # Gather all original ids by type
    seeds = {"pmid": [], "doi": [], "pmcid": []}
    for item in items:
        for id_type in ("pmid", "doi", "pmcid"):
            val = getattr(item.original, id_type)
            if val:
                norm = normalize_id(id_type, val)
                if norm:
                    seeds[id_type].append(norm)

    # De-dup to reduce calls
    for key in seeds:
        seeds[key] = list(dict.fromkeys(seeds[key]))

    # PubMed lookups
    for id_type in ("pmid", "pmcid", "doi"):
        batch_values = seeds[id_type]
        res = pubmed.lookup_batch(id_type, batch_values)
        for item in items:
            val = getattr(item.original, id_type)
            norm = normalize_id(id_type, val)
            if norm and norm in res:
                found = res[norm]
                for k, v in found.items():
                    if v:
                        item.candidates[k].add(v)

    # Semantic Scholar lookups
    if s2:
        for id_type in ("pmid", "doi"):
            vals = seeds[id_type]
            res = s2.lookup_batch(id_type, vals)
            for item in items:
                val = getattr(item.original, id_type)
                norm = normalize_id(id_type, val)
                if norm and norm in res:
                    found = res[norm]
                    for k, v in found.items():
                        if v:
                            item.candidates[k].add(v)

    # OpenAlex lookups
    if oa:
        for id_type in ("pmid", "doi"):
            vals = seeds[id_type]
            res = oa.lookup_batch(id_type, vals)
            for item in items:
                val = getattr(item.original, id_type)
                norm = normalize_id(id_type, val)
                if norm and norm in res:
                    found = res[norm]
                    for k, v in found.items():
                        if v:
                            item.candidates[k].add(v)

    # PMCID conversions to pmid for metadata later (batch across all items)
    all_pmcids: set[str] = set()
    for item in items:
        for val in item.candidates["pmcid"]:
            norm = normalize_id("pmcid", val)
            if norm:
                all_pmcids.add(norm)
        if item.original.pmcid:
            norm = normalize_id("pmcid", item.original.pmcid)
            if norm:
                all_pmcids.add(norm)

    if all_pmcids:
        pmcid_lookup = pubmed.lookup_batch("pmcid", list(all_pmcids))
        for item in items:
            for pmcid in list(item.candidates["pmcid"]) + ([item.original.pmcid] if item.original.pmcid else []):
                norm = normalize_id("pmcid", pmcid)
                if not norm:
                    continue
                found = pmcid_lookup.get(norm)
                if found and found.get("pmid"):
                    pmid_val = found["pmid"]
                    item.candidates["pmid"].add(pmid_val)
                    item.pmcid_to_pmid[norm] = pmid_val


def detect_mismatch(
    original: Identifier,
    candidates: CandidateIdentifier,
    metadata: Dict[Tuple[str, str], Tuple[str, List[str]]],
) -> bool:
    # ID differences
    for id_type, values in [
        ("pmid", candidates.pmid),
        ("doi", candidates.doi),
        ("pmcid", candidates.pmcid),
    ]:
        original_value = getattr(original, id_type)
        if values:
            for val in values:
                if val != (original_value or ""):
                    return True
        if original_value is None and values:
            return True

    # Metadata disagreement for same id across sources
    meta_by_id: Dict[str, set[Tuple[str, str]]] = {}
    for (id_type, val), meta in metadata.items():
        title, authors = meta
        key = f"{id_type}:{val}"
        meta_by_id.setdefault(key, set()).add((sanitize_text(title), first_author_name(authors)))
    for metas in meta_by_id.values():
        if len(metas) > 1:
            return True
    return False


def resolve_correct_ids(
    neurostore_id: str,
    original: Identifier,
    candidates: CandidateIdentifier,
    metadata: Dict[Tuple[str, str], Tuple[str, List[str]]],
) -> Tuple[Identifier, Optional[dict]]:
    ns_title = fetch_neurostore_title(neurostore_id)
    ns_sanitized = sanitize_text(ns_title)

    title_comparison: dict = {"neurostore": ns_sanitized}
    correct = {"pmid": None, "doi": None, "pmcid": None}

    def choose_correct(id_type: str, id_list: Sequence[str]) -> None:
        matches: List[str] = []
        for val in id_list:
            meta = metadata.get((id_type, val))
            if not meta:
                continue
            title, authors = meta
            cand_title = sanitize_text(title)
            title_comparison[val] = cand_title
            if cand_title and cand_title == ns_sanitized:
                matches.append(val)
        if len(matches) == 1:
            correct[id_type] = matches[0]
        elif len(matches) > 1:
            correct[id_type] = "unknown"

    choose_correct("pmid", candidates.pmid or ([original.pmid] if original.pmid else []))
    choose_correct("doi", candidates.doi or ([original.doi] if original.doi else []))
    choose_correct("pmcid", candidates.pmcid or ([original.pmcid] if original.pmcid else []))

    # Title comparison block only when something unresolved
    if any(value == "unknown" for value in correct.values()):
        return (
            Identifier(**correct),
            title_comparison,
        )
    return (Identifier(**correct), None)


def fetch_neurostore_title(neurostore_id: str) -> str:
    url = f"https://neurostore.org/api/base-studies/{neurostore_id}"
    try:
        resp = retry_request("get", url, session=requests.Session())
        payload = resp.json()
        name = payload.get("name") or ""
        return name
    except Exception:
        return ""


def read_manifest(path: Path) -> Iterable[dict]:
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def main() -> None:
    load_env(Path(".env"))
    semantic_key = os.environ.get("SEMANTIC_SCHOLAR_API_KEY")
    email = os.environ.get("EMAIL") or "example@example.com"
    pubmed_key = os.environ.get("PUBMED_API_KEY")
    pubmed_tool = os.environ.get("PUBMED_TOOL", "ingestion-workflow")

    pubmed_client = PubMedClient(email, pubmed_key, pubmed_tool)
    s2_client = SemanticScholarClient(semantic_key) if semantic_key else None
    oa_client = OpenAlexClient(email)

    manifest_path = Path("data/manifest.jsonl")
    output_path = Path("data/manifest_resolved.jsonl")

    work_items: List[WorkItem] = []
    for entry in read_manifest(manifest_path):
        neurostore_id = entry.get("neurostore")
        original = Identifier(
            pmid=normalize_id("pmid", entry.get("pmid")),
            doi=normalize_id("doi", entry.get("doi")),
            pmcid=normalize_id("pmcid", entry.get("pmcid")),
        )
        work_items.append(
            WorkItem(
                neurostore=neurostore_id,
                original=original,
                candidates={"pmid": set(), "doi": set(), "pmcid": set()},
                metadata={},
                pmcid_to_pmid={},
            )
        )

    if not work_items:
        print("No manifest entries found.")
        return

    print(f"Processing {len(work_items)} manifest entries...")
    collect_candidates_batched(work_items, pubmed_client, s2_client, oa_client)

    # Gather all ids for metadata collection
    pmids_for_meta: set[str] = set()
    doi_for_meta: set[str] = set()
    for item in work_items:
        pmids_for_meta.update(
            v
            for v in [item.original.pmid, *item.candidates["pmid"]]
            if normalize_id("pmid", v)
        )
        doi_for_meta.update(
            v
            for v in [item.original.doi, *item.candidates["doi"]]
            if normalize_id("doi", v)
        )

    print(f"Fetching metadata for {len(pmids_for_meta)} PMIDs and {len(doi_for_meta)} DOIs...")
    # PubMed metadata (pmid)
    pubmed_meta = pubmed_client.metadata_by_pmid_batch(list(pmids_for_meta))
    # Semantic Scholar metadata (pmid/doi)
    s2_meta: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
    if s2_client:
        s2_pairs: List[Tuple[str, str]] = []
        s2_pairs.extend([("pmid", p) for p in pmids_for_meta])
        s2_pairs.extend([("doi", d) for d in doi_for_meta])
        s2_meta = s2_client.metadata_batch(s2_pairs)

    # OpenAlex metadata (pmid/doi) only for gaps, batched
    oa_meta: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
    if oa_client:
        missing_pmids = [p for p in pmids_for_meta if ("pmid", p) not in pubmed_meta and ("pmid", p) not in s2_meta]
        if missing_pmids:
            oa_meta.update(oa_client.metadata_batch("pmid", list(missing_pmids)))
        missing_dois = [d for d in doi_for_meta if ("doi", d) not in s2_meta]
        if missing_dois:
            oa_meta.update(oa_client.metadata_batch("doi", list(missing_dois)))

    results: List[IDResolutionResult] = []

    print("Resolving identifiers and detecting mismatches...")
    for item in work_items:
        # Build candidate identifiers
        candidates = CandidateIdentifier(
            pmid=sorted({c for c in item.candidates["pmid"] if c}),
            doi=sorted({c for c in item.candidates["doi"] if c}),
            pmcid=sorted({c for c in item.candidates["pmcid"] if c}),
        )

        # Aggregate metadata in priority order: PubMed -> S2 -> OA
        meta_map: Dict[Tuple[str, str], Tuple[str, List[str]]] = {}
        for pmid in set([item.original.pmid] + candidates.pmid):
            pmid_norm = normalize_id("pmid", pmid)
            if not pmid_norm:
                continue
            if pmid_norm in pubmed_meta:
                meta_map[("pmid", pmid_norm)] = pubmed_meta[pmid_norm]
                continue
            if ("pmid", pmid_norm) in s2_meta:
                meta_map[("pmid", pmid_norm)] = s2_meta[("pmid", pmid_norm)]
                continue
            if ("pmid", pmid_norm) in oa_meta:
                meta_map[("pmid", pmid_norm)] = oa_meta[("pmid", pmid_norm)]

        for doi in set([item.original.doi] + candidates.doi):
            doi_norm = normalize_id("doi", doi)
            if not doi_norm:
                continue
            if ("doi", doi_norm) in s2_meta:
                meta_map[("doi", doi_norm)] = s2_meta[("doi", doi_norm)]
                continue
            if ("doi", doi_norm) in oa_meta:
                meta_map[("doi", doi_norm)] = oa_meta[("doi", doi_norm)]

        for pmcid in set([item.original.pmcid] + candidates.pmcid):
            pmcid_norm = normalize_id("pmcid", pmcid)
            if not pmcid_norm:
                continue
            # If we converted pmcid to pmid earlier, reuse pubmed metadata via pmid
            pmid_from_pmcid = item.pmcid_to_pmid.get(pmcid_norm)
            if pmid_from_pmcid and (pmid_from_pmcid in pubmed_meta):
                meta_map[("pmcid", pmcid_norm)] = pubmed_meta[pmid_from_pmcid]

        if not detect_mismatch(item.original, candidates, meta_map):
            continue

        correct_ids, title_comparison = resolve_correct_ids(
            item.neurostore,
            item.original,
            candidates,
            meta_map,
        )

        results.append(
            IDResolutionResult(
                neurostore=item.neurostore,
                payload=IDResolutionContainer(
                    original_ids=item.original,
                    candidate_ids=candidates,
                    correct_ids=correct_ids,
                    title_comparison=title_comparison,
                ),
            )
        )

    if not results:
        print("No mismatches detected; no output written.")
        return

    with output_path.open("w", encoding="utf-8") as f:
        for result in results:
            payload = {
                "neurostore": result.neurostore,
                "original_ids": result.payload.original_ids.__dict__,
                "candidate_ids": result.payload.candidate_ids.__dict__,
                "correct_ids": result.payload.correct_ids.__dict__,
            }
            if result.payload.title_comparison is not None:
                payload["title_comparison"] = result.payload.title_comparison
            f.write(json.dumps(payload) + "\n")

    print(f"Wrote {len(results)} mismatched records to {output_path}")


if __name__ == "__main__":
    main()
