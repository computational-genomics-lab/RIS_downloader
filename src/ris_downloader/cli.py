"""Command-line interface and run orchestration."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import sys
import time
from pathlib import Path

from rapidfuzz import fuzz

from . import TOOL_NAME, __version__
from .config import load_config
from .http import HttpClient, ResponseCache
from .matching import Thresholds
from .models import FALLBACK, NEEDS_REVIEW, STATUS_UNMATCHED, VERIFIED, Citation, Outcome
from .parsing import InputError, load_references
from .providers import (ALL_PROVIDERS, CrossrefProvider, DataCiteProvider, EuropePMCProvider, GitHubProvider,
                        OpenAlexProvider, WebsiteProvider)
from .reports import write_reports
from .resolver import Resolver
from .ris_writer import format_ris, record_fields, write_ris
from .text import doi_key, find_dates, norm_key, url_key
from .validation import validate_ris

log = logging.getLogger("ris_downloader")
STATE_VERSION = "1"


# =========================================================================== arguments

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ris-downloader",
        description="Retrieve bibliographic metadata for a numbered reference list from Crossref, DataCite, "
                    "OpenAlex, Europe PMC, GitHub and web pages, and write one verified-or-flagged RIS file "
                    "per reference.")
    ap.add_argument("-i", "--input", default="input/references.txt",
                    help="numbered reference list (.txt) or .csv (default: input/references.txt)")
    ap.add_argument("-o", "--output", default="output", help="output directory (default: output)")
    ap.add_argument("-c", "--config", help="YAML configuration file (default: ./config.yaml if present)")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every request to the console")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true",
                      help="skip references already completed in a previous run (incomplete ones are retried)")
    mode.add_argument("--force", action="store_true",
                      help="re-query every provider, ignoring cached responses and previous results")
    ap.add_argument("--no-web", action="store_true", help="do not fetch ordinary web pages (APIs are still used)")
    ap.add_argument("--provider", action="append", choices=ALL_PROVIDERS, metavar="NAME",
                    help=f"use only these providers; repeatable ({', '.join(ALL_PROVIDERS)})")
    ap.add_argument("--offline", action="store_true", help="use cached responses only; no network access")
    ap.add_argument("--only", metavar="LIST", help="process only these reference numbers, e.g. 3,12,40-45")
    ap.add_argument("--email", help="contact e-mail for the Crossref polite pool and OpenAlex (recommended)")
    ap.add_argument("--parse-only", action="store_true",
                    help="parse the reference list and report the extracted fields; no network access")
    ap.add_argument("--version", action="version", version=f"{TOOL_NAME} {__version__}")
    return ap


def parse_only_spec(spec: str) -> set[int]:
    out: set[int] = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        else:
            out.add(int(part))
    return out


# =========================================================================== helpers

def setup_logging(log_file: Path, verbose: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(logging.DEBUG if verbose else logging.WARNING)
    ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(fh)
    root.addHandler(ch)
    for noisy in ("urllib3", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def user_agent(email: str) -> str:
    contact = f"; mailto:{email}" if email else ""
    return f"{TOOL_NAME}/{__version__} (bibliographic metadata retrieval{contact})"


def build_providers(names, client: HttpClient, cfg: dict, email: str, web: bool) -> dict:
    pcfg = cfg["providers"]
    factories = {
        "crossref": lambda: CrossrefProvider(client, cfg, email=email),
        "datacite": lambda: DataCiteProvider(client, cfg),
        "openalex": lambda: OpenAlexProvider(client, cfg, email=email, api_key=pcfg.get("openalex_api_key") or ""),
        "europepmc": lambda: EuropePMCProvider(client, cfg),
        "github": lambda: GitHubProvider(client, cfg.get("github"), token=pcfg.get("github_token") or ""),
        "website": lambda: WebsiteProvider(client, cfg),
    }
    return {n: factories[n]() for n in ALL_PROVIDERS if n in names and (n != "website" or web)}


def fingerprint(c: Citation, providers, web: bool) -> str:
    payload = json.dumps({"state": STATE_VERSION, "tool": __version__.rsplit(".", 1)[0], "raw": c.raw,
                          "providers": sorted(providers), "web": web}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def load_state(path: Path, fp: str) -> Outcome | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("fingerprint") != fp or not data.get("complete"):
            return None
        return Outcome.from_dict(data["outcome"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("Ignoring unreadable state file %s (%s)", path, exc)
        return None


def save_state(path: Path, fp: str, outcome: Outcome) -> None:
    data = {"tool": f"{TOOL_NAME} {__version__}", "fingerprint": fp, "complete": not outcome.transient_failure,
            "outcome": outcome.to_dict()}
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=list) + "\n"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def ris_notes(o: Outcome, mode: str) -> list[str]:
    notes = []
    c = o.citation
    if c.access_text and len(find_dates(c.access_text)) > 1:
        notes.append(f"As cited: {c.access_text}")
    if mode == "none":
        return notes
    if o.status == VERIFIED:
        if mode == "all":
            notes.append(f"Metadata verified against {o.provider_label} ({o.method}); {o.confidence}.")
        return notes
    label = {NEEDS_REVIEW: "NOT VERIFIED (needs review)",
             FALLBACK: "NOT VERIFIED (built from the citation text)",
             STATUS_UNMATCHED: "NOT VERIFIED (unmatched)"}[o.status]
    reason = o.review_reasons[0] if o.review_reasons else ""
    notes.append(f"{label}: {reason}. Reference {c.number}.")
    return notes


def mark_duplicates(outcomes: list[Outcome]) -> None:
    """Flag references that cite the same DOI, URL or (near-)identical title and year."""
    keys: dict[str, list[int]] = {}
    for o in outcomes:
        c = o.citation
        for k in filter(None, (f"doi:{doi_key(c.doi)}" if c.doi else "",
                               f"doi:{doi_key(o.final.doi)}" if o.final.doi and o.origin != "citation" else "",
                               f"url:{url_key(c.url)}" if c.url else "")):
            keys.setdefault(k, [])
            if c.number not in keys[k]:
                keys[k].append(c.number)
    dup: dict[int, set[int]] = {}
    for nums in keys.values():
        if len(nums) > 1:
            for n in nums:
                dup.setdefault(n, set()).update(x for x in nums if x != n)
    titled = [(o.citation.number, norm_key(o.citation.title_core), o.citation.year) for o in outcomes
              if len(norm_key(o.citation.title_core)) >= 20]
    for i, (n1, t1, y1) in enumerate(titled):
        for n2, t2, y2 in titled[i + 1:]:
            if y1 == y2 and fuzz.ratio(t1, t2) >= 95:
                dup.setdefault(n1, set()).add(n2)
                dup.setdefault(n2, set()).add(n1)
    for o in outcomes:
        o.duplicate_of = sorted(dup.get(o.citation.number, ()))


def write_parse_report(citations: list[Citation], path: Path) -> None:
    cols = ["reference_number", "kind", "authors", "et_al", "title", "container", "year", "volume", "issue",
            "pages", "version", "doi", "url", "access_date", "warnings"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, lineterminator="\r\n")
        w.writeheader()
        for c in citations:
            w.writerow({"reference_number": c.number, "kind": c.kind, "authors": "; ".join(p.ris() for p in c.authors),
                        "et_al": "yes" if c.authors_truncated else "", "title": c.title, "container": c.container,
                        "year": c.year or "", "volume": c.volume, "issue": c.issue, "pages": c.pages,
                        "version": c.version, "doi": c.doi, "url": c.url, "access_date": c.access_date,
                        "warnings": " | ".join(c.warnings)})


# =========================================================================== run

def run(args: argparse.Namespace) -> int:
    out = Path(args.output)
    dirs = {k: out / k for k in ("RIS", "reports", "raw_metadata", "logs")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    setup_logging(dirs["logs"] / "retrieval.log", args.verbose)
    cfg, cfg_path = load_config(args.config)
    log.info("==== %s %s run started (config: %s)", TOOL_NAME, __version__, cfg_path or "built-in defaults")

    citations = load_references(args.input)
    if args.only:
        wanted = parse_only_spec(args.only)
        citations = [c for c in citations if c.number in wanted]
        if not citations:
            raise InputError(f"--only {args.only} selects no references")
    for c in citations:
        for w in c.warnings:
            log.warning("Reference %d: %s", c.number, w)
    if args.parse_only:
        write_parse_report(citations, dirs["reports"] / "parsed_references.csv")
        print(f"Parsed {len(citations)} references -> {dirs['reports'] / 'parsed_references.csv'}")
        for c in citations:
            print(f"  {c.number:>4}  {c.kind:<16} {c.doi or c.url or '-':<60.60}  {c.title[:60]}")
        return 0

    enabled = args.provider or [p for p in cfg["providers"]["enabled"] if p in ALL_PROVIDERS]
    email = args.email or cfg.get("contact_email") or os.environ.get("RIS_DOWNLOADER_EMAIL", "")
    cache_cfg = cfg["cache"]
    cache = ResponseCache(Path(cache_cfg["directory"]) if cache_cfg.get("directory") else out / "cache",
                          ttl_days=cache_cfg["ttl_days"], negative_ttl_hours=cache_cfg["negative_ttl_hours"],
                          enabled=cache_cfg["enabled"], refresh=args.force)
    client = HttpClient(cfg["http"], cache, user_agent(email), offline=args.offline)
    web = not args.no_web
    providers = build_providers(enabled, client, cfg, email, web)
    resolver = Resolver(providers, Thresholds.from_config(cfg["matching"]), web=web, crosscheck=cfg["crosscheck"],
                        max_version_lookups=int(cfg["datacite"]["max_version_lookups"]),
                        search_rows=int(cfg["search"]["rows"]))
    if not email:
        log.warning("No contact e-mail configured: Crossref will use its slower public pool. "
                    "Set contact_email in config.yaml or pass --email.")
    ris_cfg = cfg["ris"]
    newline = "\r\n" if str(ris_cfg.get("line_ending", "crlf")).lower() == "crlf" else "\n"
    width = max(3, len(str(max(c.number for c in citations))))
    print(f"{TOOL_NAME} {__version__}: {len(citations)} references, providers: {', '.join(providers) or 'none'}"
          f"{' (offline)' if args.offline else ''}")

    outcomes: list[Outcome] = []
    texts: dict[int, str] = {}
    interrupted = False
    started = time.time()
    try:
        for i, c in enumerate(citations, 1):
            state_path = dirs["raw_metadata"] / f"{c.number:0{width}d}_metadata.json"
            fp = fingerprint(c, providers, web)
            outcome = load_state(state_path, fp) if args.resume else None
            resumed = outcome is not None
            if outcome is None:
                log.info("Reference %d: resolving (%s)", c.number, c.kind)
                outcome = resolver.resolve(c)
            outcome.ris_file = f"{c.number:0{width}d}_reference.ris"
            fields = record_fields(outcome.final, notes=ris_notes(outcome, ris_cfg.get("provenance_note", "unverified")),
                                   include_abstract=bool(ris_cfg.get("include_abstracts", True)))
            text = format_ris(fields, newline)
            write_ris(dirs["RIS"] / outcome.ris_file, text, bom=bool(ris_cfg.get("utf8_bom")))
            outcome.validation_errors = validate_ris(text if newline == "\r\n" else text.replace("\n", "\r\n"),
                                                     outcome.final)
            texts[c.number] = text
            save_state(state_path, fp, outcome)
            outcomes.append(outcome)
            confidence = outcome.confidence if outcome.origin != "citation" else "-"
            print(f"[{i:>{len(str(len(citations)))}}/{len(citations)}] #{c.number:<4} {outcome.status:<12} "
                  f"{confidence:<16} {outcome.final.ris_type:<5} {outcome.provider_label[:34]:<34} "
                  f"{(outcome.final.title or c.raw)[:50]}{'  (resumed)' if resumed else ''}", flush=True)
    except KeyboardInterrupt:
        interrupted = True
        print("\nInterrupted. Progress is saved; run again with --resume to continue.", file=sys.stderr)

    mark_duplicates(outcomes)
    combined = ris_cfg.get("combined_file")
    if combined and outcomes:
        body = (newline).join(texts[o.citation.number] for o in sorted(outcomes, key=lambda x: x.citation.number))
        write_ris(out / combined, body, bom=bool(ris_cfg.get("utf8_bom")))
    run_info = {"tool": f"{TOOL_NAME} {__version__}", "input": str(args.input), "providers": sorted(providers),
                "web_pages": web, "offline": bool(args.offline), "contact_email_set": bool(email),
                "interrupted": interrupted}
    summary = write_reports(outcomes, dirs["reports"], client.stats, run_info)
    stats = {name: {"requests": st.requests, "cache_hits": st.cache_hits, "failures": st.failures,
                    "disabled": st.disabled_reason} for name, st in sorted(client.stats.items())}
    (dirs["logs"] / "last_run_stats.json").write_text(
        json.dumps({"seconds": round(time.time() - started, 1), "providers": stats}, indent=2) + "\n",
        encoding="utf-8")
    log.info("Run finished in %.1f s", time.time() - started)
    print_summary(summary, stats, out)
    if interrupted:
        return 130
    return 3 if summary["ris_validation_failures"] else 0


def print_summary(summary: dict, stats: dict, out: Path) -> None:
    s = summary["verification_status"]
    print("\nSummary")
    print(f"  references            {summary['references']}")
    print(f"  VERIFIED              {s[VERIFIED]}   (confirmed against a registry, repository or live page)")
    print(f"  NEEDS_REVIEW          {s[NEEDS_REVIEW]}")
    print(f"  FALLBACK              {s[FALLBACK]}   (RIS built from your citation text; not verified)")
    print(f"  UNMATCHED             {s[STATUS_UNMATCHED]}")
    print(f"  confidence            {summary['match_confidence']}")
    print(f"  major citation differences  {summary['citation_discrepancies_major']};  "
          f"provider conflicts {summary['provider_conflicts']};  RIS validation failures "
          f"{summary['ris_validation_failures']}")
    for name, st in stats.items():
        flag = f"  DISABLED: {st['disabled']}" if st["disabled"] else ""
        print(f"  {name:<10} requests {st['requests']:>4}, cache hits {st['cache_hits']:>4}, "
              f"failures {st['failures']:>3}{flag}")
    print(f"\nRIS files:     {out / 'RIS'}\nReports:       {out / 'reports'} (start with manual_review.txt)")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except (InputError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:          # output piped into e.g. `head`
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
