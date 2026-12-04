"""Metadata providers. Each returns ``Record`` objects and logs every attempt."""
from .crossref import CrossrefProvider
from .datacite import DataCiteProvider
from .europepmc import EuropePMCProvider
from .github import GitHubProvider
from .openalex import OpenAlexProvider
from .website import WebsiteProvider

ALL_PROVIDERS = ("crossref", "datacite", "openalex", "europepmc", "github", "website")

__all__ = ["ALL_PROVIDERS", "CrossrefProvider", "DataCiteProvider", "EuropePMCProvider", "GitHubProvider",
           "OpenAlexProvider", "WebsiteProvider"]
