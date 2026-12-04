This folder is the integration run on the 53 references made while building the tool,
in a cloud sandbox whose network policy blocked api.crossref.org, api.datacite.org,
api.openalex.org, www.ebi.ac.uk (Europe PMC), api.github.com and ordinary websites.

Result: 1 VERIFIED (ref 1, checked against the live GFF3 specification on
raw.githubusercontent.com, the only reachable source) and 52 FALLBACK records built
from the citation text. Every FALLBACK RIS carries an N1 "NOT VERIFIED" note.

This shows the output format and that the tool degrades safely when every provider is
down. It is NOT the verified bibliography. Run the tool on a machine with normal internet
access to get that:

    python main.py --input input/references.txt --output output --email you@university.edu
