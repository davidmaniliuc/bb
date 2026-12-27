This is a Blood package (`package.blood` + `.blood` files).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check src` and `blood test` after edits (both auto-sync disk). Before committing, run `tools/verify.py`.
Name `src` when checking: a bare `blood check`, and any `blood lint`, refuse the `main` of the `bjq` dependency.

## What this is

`bb` recreates the `gh` CLI for Bitbucket Cloud: same commands, flags, output and exit codes wherever Bitbucket allows it.
Read `docs/PLAN.md` before starting work. It holds the decisions, the tested findings and the build order.

## Layout

One folder per module, and the namespace follows the folder: `src/api/` is `bb.api`, `src/commands/pr/` is `bb.commands.pr`.
A module uses only those below it in this list.

| Module | Holds |
|---|---|
| `src/main.blood`, `src/commands/dispatch.blood` | Entry point, and the match from a command to its handler |
| `src/commands/<group>/` | One folder per command group, split into files by command |
| `src/custom/` | Aliases and extensions, the commands a person adds |
| `src/output/` | Tables, `--json`, `--jq` |
| `src/jira/` | Jira sites, projects and issues, in gh's words |
| `src/pipelines/` | Runs, jobs, definitions and variables of Bitbucket Pipelines, in gh's words |
| `src/pulls/` | Pull requests: reading, finding, searching across repositories, and gh's names for their fields |
| `src/repo/` | Which repository a command works on |
| `src/api/` | HTTP through `curl`, and calls to Bitbucket |
| `src/account/`, `src/secrets/` | Accounts file and credentials; the system's own store for tokens |
| `src/platform/` | Processes, git, terminal, paths, and the settings `bb config` changes. Anything that differs between systems goes here or in `src/secrets/` |
| `src/cli/` | Command tree, parser, help, support table |
| `src/json/`, `src/text/`, `src/stop.blood`, `src/bb.blood` | Helpers everything may use |

- `src/cli/command_table.blood` is generated from gh's help by `tools/gen_commands.py`. Never edit it.
- `src/cli/support.blood` says what each command can do. A command is finished once it has a row in `ready_flags` and an arm in `dispatch`.
  A flag outside that row is refused with a reason, never ignored.
- `skills/bb/SKILL.md` teaches agents to use bb. Update it when a command starts working or changes; a test checks its commands and flags.
- `install.sh` and `install.ps1` install a release. CI makes the same archives on every push (`tools/package.py`) and tries both scripts on them.
- `tests/e2e.py` runs the built `bb` against a stand-in for Bitbucket and Jira that refuses any path missing from their API specs.

## Rules

- The reference is `gh` 2.108.0. Compare with `gh <command> --help`, `gh help reference` and the source at tag `v2.108.0` of `cli/cli`.
- Cloud only (`https://api.bitbucket.org/2.0`, and Jira Cloud for issues). Data Center is out of scope.
- macOS, Linux and Windows are equal targets. Nothing may need a POSIX shell, and CI must pass on Windows.
- Send HTTPS requests through the system `curl`. Blood's TLS is unaudited, so don't use it for credentials.
- Never put a token in process arguments, logs or error messages. Pass it to `curl` over stdin.
- A `gh` command with no Bitbucket equivalent still exists: it says why on stderr, names the nearest alternative and exits non-zero.
- Leave Claude co-author trailers out of commits.
