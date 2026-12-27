This is a Blood package (`package.blood` + `.blood` files).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check src` and `blood test` after edits (both auto-sync disk). Before committing, run `tools/verify.sh`.
Name `src` when checking: a bare `blood check`, and any `blood lint`, refuse the `main` of the `bjq` dependency.

## What this is

`bb` recreates the `gh` CLI for Bitbucket Cloud: same commands, flags, output and exit codes wherever Bitbucket allows it.
Read `docs/PLAN.md` before starting work. It holds the decisions, the tested findings and the build order.

## Layout

- `src/command_table.blood` is generated from gh's help by `tools/gen_commands.py`. Never edit it.
- `src/support.blood` says what each command can do. A command is finished once it has a row in `ready_flags` and an arm in `dispatch` (`src/main.blood`).
  A flag outside that row is refused with a reason, never ignored.
- `tests/e2e.py` runs the built `bb` against a stand-in for Bitbucket that refuses any path missing from the API's spec.

## Rules

- The reference is `gh` 2.108.0. Compare with `gh <command> --help`, `gh help reference` and the source at tag `v2.108.0` of `cli/cli`.
- Cloud only (`https://api.bitbucket.org/2.0`). Data Center is out of scope.
- Send HTTPS requests through the system `curl`. Blood's TLS is unaudited, so don't use it for credentials.
- Never put a token in process arguments, logs or error messages. Pass it to `curl` over stdin.
- A `gh` command with no Bitbucket equivalent still exists: it says why on stderr, names the nearest alternative and exits non-zero.
- Leave Claude co-author trailers out of commits.
