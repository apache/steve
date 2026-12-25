# Apache STeVe v3 Server Architecture

## Overview

Apache STeVe v3 is a web-based voting system built for the Apache Software Foundation. It provides an anonymous voting platform supporting Yes/No/Abstain motions (`yna`) and Single Transferable Vote elections (`stv`). The server is implemented in Python using `asfquart` (Quart) with a SQLite database backend.

## Directory Structure

```text
v3/
├── docs/                      # Setup, schema, and SQL guides
├── queries.yaml               # Parameterized SQL queries and cursors
├── schema.sql                 # SQLite schema and triggers
├── server/                    # Web application and CLI utilities
│   ├── api.py                 # API endpoints (currently minimal)
│   ├── bin/                   # Command-line utilities
│   │   ├── asf-load-ldap.py   # Sync ASF LDAP people into steve.db
│   │   ├── create-election.py # Atomic YAML election importer
│   │   ├── load-fakedata.py   # Populate synthetic development data
│   │   ├── mail-voters.py     # Send ballot notifications to voters
│   │   └── tally.py           # Offline tamper check and vote tally CLI
│   ├── certs/                 # Development TLS certificate instructions
│   ├── config.yaml.example    # Server configuration template
│   ├── main.py                # Standalone and ASGI (Hypercorn) entry point
│   ├── pages.py               # Web page and form mutation handlers
│   ├── static/                # Bootstrap, SortableJS, and app assets
│   └── templates/             # EZT HTML templates
├── steve/                     # Core domain model and cryptography
│   ├── crypto.py              # Salts, Argon2 tokens, HKDF/Fernet encryption
│   ├── election.py            # Election lifecycle, transactions, voter eligibility
│   ├── persondb.py            # Voter directory lookups and updates
│   └── vtypes/                # Vote type registry and validators/talliers
│       ├── __init__.py
│       ├── stv.py
│       └── yna.py
└── tests/                     # Unittest regression suite and STV fixtures
```

## Key Components

### Web Layer (`server/`)

- **Framework**: `asfquart` (asynchronous Quart) with `main.py` supporting standalone mode for local development and ASGI (Hypercorn) for production.
- **Routing**: Defined in `pages.py` (`/` home, `/voter`, `/vote-on/<eid>`, `/admin`, `/manage/<eid>`, `/manage-voters/<eid>`, `/manage-voter/<eid>/<pid>`, `/manage-stv/<eid>/<iid>`, `/docs/<iid>/<docname>`, and `/do-*` POST mutation routes).
- **Templates**: Server-rendered EZT templates loaded via `asfquart` with `ezt.FORMAT_HTML` escaping by default.
- **Middleware and decorators**: `@load_election` and `@load_election_issue` manage scoped database connections and HTTP 404/409 mapping; `@require_election_owner` enforces `owner_pid` management access; `@APP.before_request check_csrf()` enforces session CSRF tokens on all `/do-*` POST routes.

### Business Logic Layer (`steve/`)

- **Election Model (`election.py`)**: Manages election states (`editable`, `open`, `closed`), issues, `mayvote` eligibility, atomic ballot validation and recording, and tamper detection (`is_tampered()`).
- **Person Directory (`persondb.py`)**: Manages the shared `person` table (`pid`, `name`, `email`).
- **Cryptography (`crypto.py`)**: Derives `opened_key` and `vote_token` via BLAKE2b + Argon2, stretches per-vote keys with HKDF, and encrypts votestrings with Fernet.
- **Vote Types (`vtypes/`)**: Validates and tallies `yna` and `stv` ballots. `stv.py` delegates Meek STV counting to `monitoring/stv_tool.py`.

### Data Layer

- **Database**: Single SQLite database defined in `schema.sql`, opened with `PRAGMA foreign_keys = ON`.
- **Queries**: Parameterized SQL statements loaded from `queries.yaml` via `asfpy.db`.
- **Transactions**: `Election.transaction()` wraps mutations in `BEGIN IMMEDIATE` (or a `SAVEPOINT` when participating in a caller-owned transaction). `Election` and `PersonDB.open()` support context managers to close owned connections while leaving borrowed connections to their caller.

## Security

- **Authentication**: External ASF OAuth via `asfquart`; no local password store.
- **Authorization**: PMC-member role check for election creation (`R.pmc_member`), per-election `owner_pid` enforcement for all management pages and mutations, strict `eid` scoping on issue operations, and per-issue `mayvote` eligibility checks for voting and supporting documents. The `authz` column is reserved and grants no delegated access.
- **Encryption**: Votes are encrypted at rest; keys are derived with Argon2 and HKDF.
- **CSRF**: Session-scoped random CSRF tokens validated on all `/do-*` `POST` routes (`csrf_token` form field or `X-CSRFToken` header), alongside `asfquart`'s `SameSite=Strict`, `Secure`, `HttpOnly` `__Host-session` cookies.
- **Output Encoding**: Templates render through `asfquart` with `ezt.FORMAT_HTML` escaping; client-side STV data is passed via HTML-escaped JSON data attributes rather than inline `<script>` interpolation, and `doc:<filename>` links are rendered from structured segments without raw HTML.
- **HTTPS**: Enforced via TLS certificates in `certs/` for local development or an upstream reverse proxy in production.

## Development, Testing, and Deployment

- **Dependencies**: Managed with `uv` (`v3/pyproject.toml`).
- **Code Quality**: Formatted and linted with `ruff` and type-checked with `mypy` (see `AGENTS.md`).
- **Tests**: Regression suite in `v3/tests/` (`uv run python -m unittest discover -s tests -p 'test_*.py'`), run automatically by `.github/workflows/ci.yml`.
- **Deployment**: Run behind an ASGI server such as Hypercorn (`uv run python3 -m hypercorn main:steve_app`) with an HTTPS reverse proxy in front.
