"""Audit reports: retrieval_report.csv, metadata_conflicts.csv, unmatched_references.csv,
manual_review.txt and summary.json. Rows are ordered by reference number; no timestamps, so
identical inputs and responses give byte-identical reports."""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from .models import FALLBACK, MAJOR, NEEDS_REVIEW, STATUS_UNMATCHED, VERIFIED, Outcome

REPORT_COLUMNS = [
    "reference_number", "original_reference", "verification_status", "match_confidence", "ris_type",
    "retrieved_title", "retrieved_authors", "publication_year", "doi", "retrieved_url", "metadata_provider",
    "retrieval_method", "record_origin", "ris_filename", "metadata_discrepancies", "manual_review_reason",
    "provider_conflicts", "duplicate_of", "providers_unavailable", "pmid", "validation_errors",
]


def _authors(o: Outcome) -> str:
    names = [p.short() for p in o.final.authors]
    return "; ".join(names[:3]) + (f"; et al. ({len(names)} total)" if len(names) > 3 else "")


def _write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def retrieval_rows(outcomes: list[Outcome]) -> list[dict]:
    rows = []
    for o in sorted(outcomes, key=lambda x: x.citation.number):
        unavailable = sorted({a.provider for a in o.attempts if a.status == "unavailable"})
        rows.append({
            "reference_number": o.citation.number,
            "original_reference": o.citation.raw,
            "verification_status": o.status,
            "match_confidence": o.confidence,
            "ris_type": o.final.ris_type,
            "retrieved_title": o.final.title if o.origin != "citation" else "",
            "retrieved_authors": _authors(o) if o.origin != "citation" else "",
            "publication_year": o.final.year or "",
            "doi": o.final.doi,
            "retrieved_url": o.final.url,
            "metadata_provider": o.provider_label,
            "retrieval_method": o.method,
            "record_origin": o.origin,
            "ris_filename": o.ris_file,
            "metadata_discrepancies": " | ".join(d.text() for d in o.discrepancies),
            "manual_review_reason": " | ".join(o.review_reasons),
            "provider_conflicts": " | ".join(f"{x.field}: {x.provider_a}='{x.value_a}' vs {x.provider_b}='{x.value_b}'"
                                             for x in o.conflicts),
            "duplicate_of": ", ".join(map(str, o.duplicate_of)),
            "providers_unavailable": ", ".join(unavailable),
            "pmid": o.final.identifiers.get("pmid", ""),
            "validation_errors": " | ".join(o.validation_errors),
        })
    return rows


def write_reports(outcomes: list[Outcome], report_dir: Path, provider_stats: dict, run_info: dict) -> dict:
    report_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(outcomes, key=lambda x: x.citation.number)
    _write_csv(report_dir / "retrieval_report.csv", REPORT_COLUMNS, retrieval_rows(ordered))

    conflict_cols = ["reference_number", "kind", "field", "source_a", "value_a", "source_b", "value_b",
                     "severity", "note"]
    conflict_rows = []
    for o in ordered:
        for d in o.discrepancies:
            conflict_rows.append({"reference_number": o.citation.number, "kind": "citation_vs_record",
                                  "field": d.field, "source_a": "citation", "value_a": d.cited,
                                  "source_b": next((e.record.label for e in o.evaluations), o.provider_label),
                                  "value_b": d.retrieved, "severity": d.severity, "note": d.note})
        for x in o.conflicts:
            conflict_rows.append({"reference_number": o.citation.number, "kind": "provider_vs_provider",
                                  "field": x.field, "source_a": x.provider_a, "value_a": x.value_a,
                                  "source_b": x.provider_b, "value_b": x.value_b, "severity": x.severity,
                                  "note": ""})
    _write_csv(report_dir / "metadata_conflicts.csv", conflict_cols, conflict_rows)

    un_cols = ["reference_number", "verification_status", "original_reference", "reason", "providers_tried",
               "ris_filename"]
    un_rows = [{"reference_number": o.citation.number, "verification_status": o.status,
                "original_reference": o.citation.raw, "reason": " | ".join(o.review_reasons),
                "providers_tried": ", ".join(sorted({a.provider for a in o.attempts})),
                "ris_filename": o.ris_file}
               for o in ordered if o.status in (STATUS_UNMATCHED, FALLBACK)]
    _write_csv(report_dir / "unmatched_references.csv", un_cols, un_rows)

    summary = build_summary(ordered, provider_stats, run_info)
    (report_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                            encoding="utf-8")
    (report_dir / "manual_review.txt").write_text(manual_review_text(ordered, summary), encoding="utf-8",
                                                  newline="\n")
    return summary


def build_summary(outcomes: list[Outcome], provider_stats: dict, run_info: dict) -> dict:
    status = Counter(o.status for o in outcomes)
    confidence = Counter(o.confidence for o in outcomes)
    return {
        "references": len(outcomes),
        "verification_status": {k: status.get(k, 0) for k in (VERIFIED, NEEDS_REVIEW, FALLBACK, STATUS_UNMATCHED)},
        "match_confidence": dict(sorted(confidence.items())),
        "ris_types": dict(sorted(Counter(o.final.ris_type for o in outcomes).items())),
        "record_origin": dict(sorted(Counter(o.origin for o in outcomes).items())),
        "metadata_providers": dict(sorted(Counter(o.final.label for o in outcomes if o.origin != "citation").items())),
        "references_with_provider_outages": sum(1 for o in outcomes if o.transient_failure),
        "citation_discrepancies_major": sum(1 for o in outcomes for d in o.discrepancies if d.severity == MAJOR),
        "provider_conflicts": sum(len(o.conflicts) for o in outcomes),
        "ris_validation_failures": sum(1 for o in outcomes if o.validation_errors),
        "providers_disabled": {name: st.disabled_reason for name, st in sorted(provider_stats.items())
                               if st.disabled_reason},
        "run": run_info,
    }


def _entry(o: Outcome) -> list[str]:
    c = o.citation
    lines = [f"[{c.number}] {c.raw}",
             f"    status: {o.status}" + (f" ({o.confidence})" if o.origin != "citation" else "")
             + f"   RIS: {o.ris_file} ({o.final.ris_type}, from {o.provider_label})"]
    if o.origin != "citation":
        lines.append(f"    retrieved: {o.final.title} ({o.final.year or 'n.d.'})" + (f" doi:{o.final.doi}" if o.final.doi else ""))
    for r in o.review_reasons:
        lines.append(f"    why: {r}")
    for d in o.discrepancies:
        lines.append(f"    {'!' if d.severity == MAJOR else '-'} {d.text()}")
    for x in o.conflicts:
        lines.append(f"    {'!' if x.severity == MAJOR else '-'} {x.field}: {x.provider_a} '{x.value_a}' vs "
                     f"{x.provider_b} '{x.value_b}'")
    if o.duplicate_of:
        lines.append(f"    duplicate of reference(s): {', '.join(map(str, o.duplicate_of))}")
    for e in o.validation_errors:
        lines.append(f"    RIS validation: {e}")
    return lines


def manual_review_text(outcomes: list[Outcome], summary: dict) -> str:
    s = summary["verification_status"]
    out = [
        "MANUAL REVIEW LIST",
        "==================",
        "",
        f"{summary['references']} references: {s[VERIFIED]} verified, {s[NEEDS_REVIEW]} need review, "
        f"{s[FALLBACK]} built from the citation text only (fallback), {s[STATUS_UNMATCHED]} unmatched.",
        "A RIS file exists for every reference. A RIS file is NOT evidence that its metadata was verified:",
        "only VERIFIED records were confirmed against a registry, repository or the live web page.",
        "Lines marked '!' are major differences; '-' are minor.",
        "",
    ]
    sections = [
        ("1. UNMATCHED - evidence of a problem (DOI not registered, dead link, DOI points to another work)",
         [o for o in outcomes if o.status == STATUS_UNMATCHED]),
        ("2. NEEDS REVIEW - a candidate was found but the match is doubtful",
         [o for o in outcomes if o.status == NEEDS_REVIEW]),
        ("3. FALLBACK - not verified; RIS built from your citation text",
         [o for o in outcomes if o.status == FALLBACK]),
        ("4. VERIFIED, but your citation differs from the retrieved record in a major way",
         [o for o in outcomes if o.status == VERIFIED and any(d.severity == MAJOR for d in o.discrepancies)]),
        ("5. Possible duplicates", [o for o in outcomes if o.duplicate_of and o.status == VERIFIED
                                    and not any(d.severity == MAJOR for d in o.discrepancies)]),
        ("6. RIS validation problems", [o for o in outcomes if o.validation_errors]),
    ]
    for title, items in sections:
        out.append(title)
        out.append("-" * len(title))
        if not items:
            out.append("    (none)")
        for o in items:
            out.extend(_entry(o))
            out.append("")
        out.append("")
    return "\n".join(out).rstrip() + "\n"
