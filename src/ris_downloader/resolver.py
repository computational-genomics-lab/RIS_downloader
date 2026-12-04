"""Per-reference retrieval strategy: which providers to ask, in which order, and what to conclude."""
from __future__ import annotations

import logging

from .matching import LEVEL_RANK, Thresholds, compare_records, evaluate
from .merge import build_final
from .models import (CONFIDENCE_RANK, FALLBACK, GOOD, HIGH, MAJOR, NEEDS_REVIEW, REVIEW, STATUS_UNMATCHED,
                     UNMATCHED, VERIFIED, Attempt, Citation, Evaluation, Outcome, Record)
from .parsing import DATACITE_PREFIXES
from .providers.base import Provider, version_key
from .text import doi_key

log = logging.getLogger(__name__)

PROVIDER_PRIORITY = {"crossref": 6, "datacite": 5, "europepmc": 4, "openalex": 3, "github": 2, "website": 1}
REGISTRIES = ("crossref", "datacite")
SEARCH_KINDS = {"journal-article", "preprint", "book-chapter", "book", "conference-paper", "thesis", "unknown"}
BIOMEDICAL_KINDS = {"journal-article", "preprint", "unknown"}
DATA_KINDS = {"software", "dataset", "repository-item"}
METHOD_LABELS = {"doi": "DOI lookup", "title-search": "title search", "repository-api": "repository API",
                 "repository-file": "repository file", "page-metadata": "web page metadata",
                 "citation-text": "parsed citation text"}


class Resolver:
    def __init__(self, providers: dict[str, Provider], thresholds: Thresholds, *, web: bool = True,
                 crosscheck: dict | None = None, max_version_lookups: int = 100, search_rows: int = 5):
        self.p = providers
        self.t = thresholds
        self.web = web
        cc = crosscheck or {}
        self.crosscheck_openalex = bool(cc.get("openalex", True))
        self.crosscheck_europepmc = bool(cc.get("europepmc", True))
        self.max_version_lookups = max_version_lookups
        self.rows = search_rows

    def _has(self, name: str) -> bool:
        return name in self.p and self.p[name].available

    # ------------------------------------------------------------------ main
    def resolve(self, c: Citation) -> Outcome:
        attempts: list[Attempt] = []
        evals: list[Evaluation] = []
        secondary: list[Record] = []

        if c.doi:
            primary = self._registry_lookup(c, attempts)
            if primary is not None:
                primary = self._resolve_version(c, primary, attempts)
                evals.append(evaluate(c, primary, "doi", self.t))
            for name, enabled, kinds in (("openalex", self.crosscheck_openalex, SEARCH_KINDS),
                                         ("europepmc", self.crosscheck_europepmc, BIOMEDICAL_KINDS)):
                if not enabled and primary is not None:
                    continue
                if kinds and c.kind not in kinds and (primary is None or primary.ris_type != "JOUR"):
                    continue
                if not self._has(name):
                    continue
                rec = self.p[name].lookup_doi(c.doi, attempts)
                if rec is not None:
                    secondary.append(rec)
                    evals.append(evaluate(c, rec, "doi", self.t))
            if not self._confirmed(evals) and (c.title_core or c.title) and c.kind not in DATA_KINDS:
                evals.extend(self._title_search(c, attempts))
            if c.github and self._has("github") and c.kind in DATA_KINDS:
                rec = self.p["github"].lookup(c, attempts)
                if rec is not None:
                    evals.append(evaluate(c, rec, "repository", self.t))
        elif c.github and "github" in self.p:
            if self._has("github"):
                rec = self.p["github"].lookup(c, attempts)
                if rec is not None:
                    kind = "file" if c.github.get("kind") == "file" else "repository"
                    evals.append(evaluate(c, rec, kind, self.t))
            else:
                attempts.append(Attempt("github", "repository", c.url, "unavailable", None,
                                        "provider disabled for this run"))
        elif (c.title_core or c.title) and (c.kind in SEARCH_KINDS or (c.kind in DATA_KINDS | {"report"}
                                                                       and not c.url)):
            evals.extend(self._title_search(c, attempts))

        if self.web and c.url and not c.github and not self._confirmed(evals, doi_only=True) and "website" in self.p:
            if self._has("website"):
                rec = self.p["website"].fetch(c.url, attempts, expected_title=c.title_core or c.title)
                if rec is not None:
                    evals.append(evaluate(c, rec, "url", self.t))
            else:
                attempts.append(Attempt("website", "page", c.url, "unavailable", None, "provider disabled for this run"))
        elif not self.web and c.url and not c.github:
            attempts.append(Attempt("website", "page", c.url, "skipped", None, "web page fetching disabled (--no-web)"))
        return self._decide(c, evals, secondary, attempts)

    # ------------------------------------------------------------------ steps
    def _confirmed(self, evals: list[Evaluation], doi_only: bool = False) -> bool:
        return any(e.confidence in (HIGH, GOOD) and (not doi_only or e.id_match == "doi") for e in evals)

    def _registry_lookup(self, c: Citation, attempts: list) -> Record | None:
        prefix = c.doi.split("/", 1)[0]
        order = ["datacite", "crossref"] if (prefix in DATACITE_PREFIXES or c.kind in DATA_KINDS) \
            else ["crossref", "datacite"]
        for name in order:
            if name not in self.p:
                continue
            if not self.p[name].available:
                attempts.append(Attempt(name, "doi-lookup", c.doi, "unavailable", None, "provider disabled for this run"))
                continue
            rec = self.p[name].lookup_doi(c.doi, attempts)
            if rec is not None:
                return rec
        return None

    def _resolve_version(self, c: Citation, rec: Record, attempts: list) -> Record:
        if not (rec.provider == "datacite" and rec.extra.get("is_concept") and c.version
                and version_key(rec.version) != version_key(c.version) and self._has("datacite")):
            return rec
        found = self.p["datacite"].find_version(rec, c.version, attempts, self.max_version_lookups)
        if found is None:
            attempts.append(Attempt("datacite", "version-lookup", f"{c.doi}@{c.version}", "no_match", None,
                                    "cited version not found among the concept DOI's versions"))
            return rec
        found.extra["cited_concept_doi"] = c.doi
        found.extra["concept_record"] = {"doi": rec.doi, "title": rec.title, "version": rec.version,
                                         "year": rec.year}
        return found

    def _title_search(self, c: Citation, attempts: list) -> list[Evaluation]:
        order = []
        if c.kind in SEARCH_KINDS or c.kind == "report":
            order.append("crossref")
            if c.kind in BIOMEDICAL_KINDS:
                order.append("europepmc")
            order.append("openalex")
        if c.kind in DATA_KINDS | {"report", "unknown"}:
            order.append("datacite")
        found: list[Evaluation] = []
        for name in order:
            if not self._has(name):
                continue
            for rec in self.p[name].search(c, attempts, rows=self.rows):
                found.append(evaluate(c, rec, "", self.t))
            if self._confirmed(found):
                break
        kept = [e for e in found if e.confidence != UNMATCHED]
        rejected = sorted((e for e in found if e.confidence == UNMATCHED), key=lambda e: -e.title_score)[:3]
        return kept + rejected

    # ------------------------------------------------------------------ decision
    @staticmethod
    def _rank(e: Evaluation):
        registry = 1 if e.record.provider in REGISTRIES else 0
        return (CONFIDENCE_RANK[e.confidence], registry if e.confidence != UNMATCHED else 0,
                LEVEL_RANK.get(e.title_level, 0), round(e.title_score, 1), PROVIDER_PRIORITY.get(e.record.provider, 0))

    def _decide(self, c: Citation, evals: list[Evaluation], secondary: list[Record],
                attempts: list[Attempt]) -> Outcome:
        ranked = sorted(evals, key=self._rank, reverse=True)
        best = ranked[0] if ranked and ranked[0].confidence != UNMATCHED else None
        reasons: list[str] = []
        conflicts = []
        if best is not None:
            confidence = best.confidence
            same_doi = [e.record for e in ranked if e is not best and e.record.doi and best.record.doi
                        and doi_key(e.record.doi) == doi_key(best.record.doi)
                        and e.record.provider != best.record.provider]
            for other in same_doi:
                conflicts.extend(compare_records(best.record, other, self.t))
            major = [x for x in conflicts if x.severity == MAJOR]
            if any(x.field in ("title", "first author", "DOI") for x in major):
                if CONFIDENCE_RANK[confidence] > CONFIDENCE_RANK[REVIEW]:
                    confidence = REVIEW
                reasons.append("providers disagree on " + ", ".join(sorted({x.field for x in major})))
            elif major and confidence == HIGH:
                confidence = GOOD
                reasons.append("providers disagree on " + ", ".join(sorted({x.field for x in major})))
            concept = best.record.extra.get("cited_concept_doi")
            if c.doi and best.record.doi and doi_key(c.doi) != doi_key(best.record.doi) and not concept:
                if CONFIDENCE_RANK[confidence] > CONFIDENCE_RANK[REVIEW]:
                    confidence = REVIEW
                reasons.append(f"matched record has a different DOI ({best.record.doi}) than the citation ({c.doi})")
            status = VERIFIED if confidence in (HIGH, GOOD) else NEEDS_REVIEW
            if status == NEEDS_REVIEW:
                reasons.extend(r for r in best.reasons if r not in reasons)
                reasons.extend(d.text() for d in best.discrepancies if d.severity == MAJOR)
            final, origin = build_final(c, best.record, secondary)
            discrepancies = best.discrepancies
        else:
            confidence = UNMATCHED
            final, origin = build_final(c, None, [])
            discrepancies = []
            status, why = self._why_unmatched(c, ranked, attempts)
            reasons.append(why)
        transient = any(a.status == "unavailable" for a in attempts)
        if transient and status != VERIFIED and not any("unavailable" in r for r in reasons):
            down = ", ".join(sorted({a.provider for a in attempts if a.status == "unavailable"}))
            reasons.append(f"some providers were unavailable ({down}); re-run with --resume to retry")
        if origin == "citation":
            label = "Citation text (local fallback)"
        elif final.provider in ("github", "website"):
            label = f"{final.label} + citation"
        elif origin == "merged":
            label = f"{final.label} (+ citation for missing fields)"
        else:
            label = final.label
        return Outcome(citation=c, final=final, status=status, confidence=confidence, origin=origin,
                       provider_label=label, method=METHOD_LABELS.get(final.method, final.method),
                       review_reasons=_dedupe(reasons), discrepancies=discrepancies, conflicts=conflicts,
                       evaluations=ranked, attempts=attempts, transient_failure=transient)

    def _why_unmatched(self, c: Citation, ranked: list[Evaluation], attempts: list[Attempt]) -> tuple[str, str]:
        """Distinguish 'no evidence either way' (FALLBACK) from 'evidence of a problem' (UNMATCHED)."""
        dead = next((e for e in ranked if e.record.extra.get("dead")), None)
        if dead is not None:
            return STATUS_UNMATCHED, f"cited URL is dead (HTTP {dead.record.extra.get('http_status')}): {dead.record.url}"
        doi_rejected = next((e for e in ranked if e.id_match == "doi"), None)
        if doi_rejected is not None:
            return STATUS_UNMATCHED, (f"cited DOI resolves to a different work: '{doi_rejected.record.title}' "
                                      f"({doi_rejected.record.label})")
        if c.doi:
            registry_answers = {a.provider: a.status for a in attempts
                                if a.provider in REGISTRIES and a.action == "doi-lookup"}
            if registry_answers and all(v == "not_found" for v in registry_answers.values()) \
                    and len(registry_answers) == len([p for p in REGISTRIES if p in self.p]):
                return STATUS_UNMATCHED, ("DOI not registered with Crossref or DataCite (typo, or a reserved "
                                          "DOI that has not been published yet)")
        if ranked:
            return STATUS_UNMATCHED, (f"no sufficiently similar record found (best: '{ranked[0].record.title}', "
                                      f"{ranked[0].record.label}, title similarity {ranked[0].title_score:.0f})")
        down = sorted({a.provider for a in attempts if a.status == "unavailable"})
        if down:
            return FALLBACK, f"providers unavailable ({', '.join(down)}); re-run with --resume to retry"
        blocked = next((a for a in attempts if a.status == "blocked"), None)
        if blocked is not None:
            return FALLBACK, f"the web page refused automated access ({blocked.detail or blocked.http_status})"
        if any(a.status == "skipped" for a in attempts):
            return FALLBACK, "web page fetching disabled (--no-web)"
        if not attempts:
            return FALLBACK, "no enabled provider covers this kind of reference"
        return FALLBACK, "no provider returned metadata"


def _dedupe(items: list[str]) -> list[str]:
    out = []
    for x in items:
        if x and x not in out:
            out.append(x)
    return out
