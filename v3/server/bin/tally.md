# Tally Script Runbook

## Overview
The `tally.py` script is used by administrators to tally votes for all issues in a selected election. It is designed to be run interactively from the command line on the server. Results are output in text or JSON format.

## Usage
Run the script with `uv run --script tally.py [options]`.

### Options
- `--spy-on-open-elections`: Include open elections when listing interactive choices. Note that `Election.tally_issue()` currently requires a closed election (`S_CLOSED`), so attempting to tally an open election raises `ElectionBadState`.
- `--election-id <EID>`: Specify the election ID directly to skip interactive selection.
- `--issue-id <IID>`: Specify a single issue ID to tally directly (infers the election ID and skips interactive selection).
- `--db-path <PATH>`: Path to the database file (default: `../steve.db` relative to the script).
- `--output <FORMAT>`: Output format, either `text` (default) or `json`.

### Interactive Mode
If `--election-id` is not provided:
1. The script lists available elections (closed by default, or open if `--spy-on-open-elections` is used).
2. Elections are sorted by close date (most recent first).
3. The admin is prompted to select an election by number.
4. Type 'q' to quit without selecting.

### Process
1. If tampering is detected (via `election.is_tampered()`), the script fails with an error.
2. For each issue in the election, votes are tallied using `election.tally_issue()`.
3. Results are output in the specified format.
4. Any exception during tallying causes the script to fail hard (no recovery).

## Output Formats
- **Text**: Human-readable format with issue details, results, and supporting data.
- **JSON**: Structured data for integration with other tools.

## Security and Concerns
- **Misuse**: This script can reveal vote results prematurely if used with `--spy-on-open-elections`. There are no built-in restrictions on who can run it—ensure only trusted admins have access. Consider OS-level permissions or environment checks.
- **Performance**: Tallying is intentionally slow due to cryptographic operations to protect voter privacy. Do not expect web-like response times; run in a background process if needed.
- **Logging**: Diagnostics and errors are written to `stderr` via Python `logging` so `stdout` stays clean for `--output json`.
- **Tampering**: Elections are checked for tampering before tallying. If tampered, the script logs to `stderr` and exits non-zero.
- **Errors**: Exceptions during tallying are logged to `stderr` and propagated (fail hard rather than silently dropping ballots).

## Examples
- Tally a specific closed election: `uv run server/bin/tally.py --election-id ABC123`
- Tally a single issue as JSON: `uv run server/bin/tally.py --issue-id DEF456 --output json`
- Interactive with JSON output: `uv run server/bin/tally.py --output json`

## TODO
- Resolve the `--spy-on-open-elections` contract against `Election.tally_issue()`'s closed-election requirement (tracked in `v3/TODO.md`).
- Consider adding progress indicators on `stderr` for large elections.
- Evaluate owner-authorized tally workflows after election closure.
