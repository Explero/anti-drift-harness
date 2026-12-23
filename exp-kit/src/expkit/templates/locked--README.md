# locked/
Coordinator-owned read-only invariants and negative fixtures live here.
`pre-commit` protects this directory and runs `locked/tests` when present.
`expkit freeze` records its tree hash, and `expkit launch` checks it.
