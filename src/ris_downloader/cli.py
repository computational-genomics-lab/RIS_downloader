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

from . import PROJECT_URL, TOOL_NAME, __version__
from .config import load_config, write_template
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

EXAMPLES = """\
examples:
  ris-downloader refs.txt                       look up every reference, write RIS to ./refs_ris/
  ris-downloader refs.txt --email me@uni.edu    same, with Crossref's faster "polite pool" (recommended)
  ris-downloader refs.txt --parse-only          check how the list is read before going online
  ris-downloader refs.csv -o out --only 3,10-12 only some references, into ./out/
  ris-downloader refs.txt --resume              continue an interrupted run
  pbpaste | ris-downloader - -o out             read the list from standard input
  ris-downloader --init-config                  write a commented config.yaml to edit

input: a plain-text list (numbered "1." / "1)" / "[1]", or one reference per line), or a .csv/.tsv
with a 'reference' column. Results: <output>/all_references.ris to import into Zotero, Mendeley or
EndNote; <output>/reports/manual_review.txt lists what still needs a human check.

environment: RIS_DOWNLOADER_EMAIL, OPENALEX_API_KEY, GITHUB_TOKEN, RIS_DOWNLOADER_CONFIG
"""


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ris-downloader",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Turn a reference list into verified RIS records.\n\n"
                    "Each reference is looked up in Crossref, DataCite, OpenAlex, Europe PMC, GitHub or the\n"
                    "cited web page, checked against the citation, and written as RIS marked VERIFIED,\n"
                    "NEEDS_REVIEW, FALLBACK or UNMATCHED.",
        epilog=EXAMPLES)
    io = ap.add_argument_group("input and output")
    io.add_argument("input_file", nargs="?", metavar="INPUT",
                    help="reference list: .txt, .csv or .tsv ('-' reads standard input)")
    io.add_argument("-i", "--input", help=argparse.SUPPRESS)          # kept for older scripts
    io.add_argument("-o", "--output", metavar="DIR",
                    help="output folder (default: <input name>_ris in the current folder)")
    io.add_argument("-c", "--config", metavar="FILE",
                    help="YAML configuration file (default: ./config.yaml, then the user config folder)")
    io.add_argument("--init-config", nargs="?", const="config.yaml", metavar="FILE",
                    help="write a commented configuration template (default: ./config.yaml) and exit")

    look = ap.add_argument_group("lookup")
    look.add_argument("-e", "--email", metavar="ADDRESS",
                      help="your contact e-mail, sent to Crossref and OpenAlex: faster, politer access (recommended)")
    look.add_argument("--provider", action="append", choices=ALL_PROVIDERS, metavar="NAME",
                      help=f"use only this source; repeatable ({', '.join(ALL_PROVIDERS)})")
    look.add_argument("--no-web", action="store_true",
                      help="do not fetch ordinary web pages (APIs, including GitHub, are still used)")
    look.add_argument("--no-crosscheck", action="store_true",
                      help="skip the second-opinion lookups in OpenAlex / Europe PMC (faster, less checking)")
    look.add_argument("--offline", action="store_true",
                      help="use cached responses only, e.g. to rebuild RIS files and reports without network")

    runc = ap.add_argument_group("run control")
    runc.add_argument("--parse-only", action="store_true",
                      help="only parse the list and show the extracted fields; no network access")
    runc.add_argument("--only", metavar="LIST", help="process only these reference numbers, e.g. 3,12,40-45")
    mode = runc.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true",
                      help="skip references finished in an earlier run (ones hit by outages are retried)")
    mode.add_argument("--force", action="store_true",
                      help="ignore cached responses and earlier results; query everything again")
    talk = runc.add_mutually_exclusive_group()
    talk.add_argument("-v", "--verbose", action="store_true", help="log every request to the console")
    talk.add_argument("-q", "--quiet", action="store_true", help="print only warnings and the final summary")
    ap.add_argument("-V", "--version", action="version", version=f"{TOOL_NAME} {__version__}")
    return ap


def resolve_paths(args: argparse.Namespace, ap: argparse.ArgumentParser) -> None:
    """Fill in args.input / args.output, with a helpful message when the input is missing."""
    if args.input_file and args.input and args.input_file != args.input:
        ap.error("give the input file once (either as INPUT or with --input)")
    args.input = args.input_file or args.input
    if not args.input:
        ap.print_usage(sys.stderr)
        print("\nerror: no reference list given.\n\n"
              "  ris-downloader my_references.txt --email you@example.org\n\n"
              "Run 'ris-downloader --help' for all options and examples.", file=sys.stderr)
        raise SystemExit(2)
    if not args.output:
        stem = "stdin" if args.input == "-" else Path(args.input).stem or "references"
        args.output = f"{stem}_ris"


def parse_only_spec(spec: str) -> set[int]:
    out: set[int] = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                lo, hi = int(a), int(b)
                if lo > hi:
                    raise ValueError
                out.update(range(lo, hi + 1))
            else:
                out.add(int(part))
        except ValueError:
            raise InputError(f"--only: cannot read '{part}'; use numbers and ranges such as 3,12,40-45") from None
    return out


# =========================================================================== helpers

def setup_logging(log_file: Path, verbose: bool, quiet: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    ch = logging.StreamHandler(sys.stderr)
    ch.setLevel(logging.DEBUG if verbose else (logging.ERROR if quiet else logging.WARNING))
    ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(fh)
    root.addHandler(ch)
    for noisy in ("urllib3", "charset_normalizer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def user_agent(email: str) -> str:
    contact = f"; mailto:{email}" if email else ""
    return f"{TOOL_NAME}/{__version__} (+{PROJECT_URL}{contact})"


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
    setup_logging(dirs["logs"] / "retrieval.log", args.verbose, getattr(args, "quiet", False))
    say = (lambda *a, **k: None) if getattr(args, "quiet", False) else print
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
        print(f"  {'no.':>4}  {'kind':<16} {'DOI / URL':<45}  title")
        for c in citations:
            print(f"  {c.number:>4}  {c.kind:<16} {c.doi or c.url or '-':<45.45}  {c.title[:60]}")
        flagged = [c.number for c in citations if c.warnings or c.kind == "unknown"]
        if flagged:
            print(f"\n{len(flagged)} reference(s) parsed with warnings or an unknown kind: "
                  f"{', '.join(map(str, flagged[:30]))}{' ...' if len(flagged) > 30 else ''}. "
                  "They are still looked up (by DOI, URL or title), but check them in the CSV.")
        print("\nLooks right? Run the same command without --parse-only to retrieve the records.")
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
    crosscheck = {k: False for k in cfg["crosscheck"]} if getattr(args, "no_crosscheck", False) else cfg["crosscheck"]
    resolver = Resolver(providers, Thresholds.from_config(cfg["matching"]), web=web, crosscheck=crosscheck,
                        max_version_lookups=int(cfg["datacite"]["max_version_lookups"]),
                        search_rows=int(cfg["search"]["rows"]))
    if not email:
        log.warning("No contact e-mail given: Crossref will use its slower public pool. "
                    "Pass --email you@example.org (or set contact_email in config.yaml) for faster lookups.")
    if "openalex" in providers and not (cfg["providers"].get("openalex_api_key") or os.environ.get("OPENALEX_API_KEY")):
        log.info("No OpenAlex API key: OpenAlex may refuse requests and will then be skipped.")
    ris_cfg = cfg["ris"]
    newline = "\r\n" if str(ris_cfg.get("line_ending", "crlf")).lower() == "crlf" else "\n"
    width = max(3, len(str(max(c.number for c in citations))))
    say(f"{TOOL_NAME} {__version__}: {len(citations)} references from {args.input}, "
        f"sources: {', '.join(providers) or 'none'}{' (offline)' if args.offline else ''}")
    say(f"Writing to {out}/   (Ctrl-C stops safely; continue later with --resume)\n")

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
            say(f"[{i:>{len(str(len(citations)))}}/{len(citations)}] #{c.number:<4} {outcome.status:<12} "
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
    print_summary(summary, stats, out, combined if combined and outcomes else "", bool(args.offline))
    if interrupted:
        return 130
    return 3 if summary["ris_validation_failures"] else 0


def print_summary(summary: dict, stats: dict, out: Path, combined: str = "", offline: bool = False) -> None:
    s = summary["verification_status"]
    total = summary["references"]
    print("\nSummary")
    print(f"  references      {total}")
    print(f"  VERIFIED        {s[VERIFIED]:>4}   confirmed against a registry, repository or live page")
    print(f"  NEEDS_REVIEW    {s[NEEDS_REVIEW]:>4}   a candidate was found, but the match is doubtful")
    print(f"  FALLBACK        {s[FALLBACK]:>4}   nothing to check against; RIS built from your citation text")
    print(f"  UNMATCHED       {s[STATUS_UNMATCHED]:>4}   evidence of a problem (bad DOI, dead link, wrong work)")
    conf = summary["match_confidence"]
    print(f"  confidence      {', '.join(f'{k} {v}' for k, v in conf.items() if v) or '-'}")
    print(f"  major citation differences {summary['citation_discrepancies_major']}, provider conflicts "
          f"{summary['provider_conflicts']}, RIS validation failures {summary['ris_validation_failures']}")
    for name, st in stats.items():
        if not (st["requests"] or st["cache_hits"] or st["disabled"]):
            continue
        flag = f"  DISABLED: {st['disabled']}" if st["disabled"] else ""
        print(f"  {name:<10} requests {st['requests']:>4}, cache hits {st['cache_hits']:>4}, "
              f"failures {st['failures']:>3}{flag}")
    print()
    if combined:
        print(f"Import into your reference manager:  {out / combined}")
    print(f"One file per reference:              {out / 'RIS'}")
    print(f"What to check by hand:               {out / 'reports' / 'manual_review.txt'}")
    if not offline and s[VERIFIED] < total and any(st["failures"] for st in stats.values()):
        print("\nSome sources were unavailable. Run again later with --resume to retry the affected references.")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.init_config:
        try:
            path = write_template(args.init_config)
        except FileExistsError as exc:
            print(f"error: {exc} already exists; not overwriting it.", file=sys.stderr)
            return 2
        print(f"Wrote {path}. Edit it, then run:  ris-downloader my_references.txt --config {path}")
        return 0
    resolve_paths(args, ap)
    try:
        return run(args)
    except (InputError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"error: cannot write {exc.filename}: permission denied. Choose another folder with --output.",
              file=sys.stderr)
        return 2
    except BrokenPipeError:          # output piped into e.g. `head`
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
