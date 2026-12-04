Test fixtures
=============

Canned API responses used by the offline test suite. They follow the real response
structure of each API (Crossref /works, DataCite /dois, OpenAlex /works, Europe PMC
/search resultType=core, GitHub REST v3), but are trimmed and partly synthetic
(e.g. shortened author lists, invented version DOIs for the Zenodo version-walk test).
They test the program's logic; they are not a source of bibliographic truth.
