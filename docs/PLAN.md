# Plan

## Decisions

| Question | Decision |
|---|---|
| Target | Bitbucket Cloud only |
| Systems | macOS, Linux and Windows, equally |
| Language | Blood (0.0.25) |
| `issue` commands | Backed by Jira. Atlassian removed Bitbucket's own issue tracker and its API on 20 August 2026 |
| Commands with no equivalent | Explain and exit non-zero |
| HTTPS | System `curl`, with credentials over stdin |
| `--jq` | `bjq`, run in-process |

Go was considered because it could reuse gh's own code. Blood won because this is a personal project and more fun to build.

Switching language later is fine if Blood turns out to be a bad fit. Decide after step 1 of the build order, while little code depends on it.
Reasons to switch: compiler bugs that block work, a Blood update that breaks large parts of the code, or `curl` and `bjq` not holding up in real use.
Go, forked from gh, is the fallback. The command mapping and API notes below apply in any language.

## Tested

- **`bjq` as a library** works in-process, as a plain dependency (`package.blood`, `print_jq` in `src/output/json.blood`).
  `blood check` refuses bjq's own `main`, so check `src` only. No copy of bjq is needed.
- **Token storage** is the macOS keychain (`security -i`, stdin so the token never becomes an argument), Windows Credential Manager (`native/credman.c`), or Linux's Secret Service (`secret-tool`, stdin) when a daemon is running. Elsewhere the token goes in `hosts.json`, readable only by its owner.
- **`curl`** reads its whole configuration from stdin, credential included (`curl_config` in `src/api/http.blood`).
- **The command tree** has its own parser. `cli.Spec` has other help pages and error messages than gh, and matching them was the point.

## Useful in Blood's standard library

- `cli.complete` writes shell completions from a `cli.Spec`, which could be built from bb's command table.
- `std.json.Value` for JSON of unknown shape, `std.sys.spawn_io` for child processes with stdin, `std.sys.Tty.prompt_no_echo` for secrets,
  `std.sys.Stdio.is_tty` for table or tab-separated output, `std.enc.push_percent` for URLs.

## Bitbucket API

The spec is at <https://api.bitbucket.org/swagger.json> (174 paths). Use it to build a mock server for tests.

App passwords were due to be removed on 28 July 2026, so log in through the browser or with an Atlassian API token. The person chooses.

The browser login is OAuth's authorization code flow (`src/api/browser_login.blood`). Bitbucket's docs mention neither a device flow nor PKCE,
so the app's secret ships with bb, as gh's does. The app comes from `oauth-app.json` in bb's folder, else from the constants in that file, which are still empty.

Still to confirm against a real account:

- REST calls use Basic auth with the Atlassian account email and the token.
- Git over HTTPS uses the username `x-bitbucket-api-token-auth` and the token.
- Bitbucket accepts `http://localhost:8976/callback` as a callback address.
- Whether refresh tokens change on use. bb stores whichever one it gets back.
- Scopes don't imply each other: pull requests need `read:pullrequest:bitbucket` as well as `read:repository:bitbucket`.

### Searching

- `POST /workspaces/{workspace}/codesearch` searches code. Its answer names each file's repository by an ID that the spec doesn't explain,
  so bb reads the repository from the file's address. To confirm, along with whether columns count characters.
- A list of pull requests ignores `state` as soon as it has a `q`, without an error, so bb puts the states in the `q` too.
- Pull requests can be listed across a workspace only by author. Any other search asks each repository, eight at a time,
  and stops at the 100 that changed last (`src/pulls/search.blood`), because Bitbucket allows about 1000 requests an hour.

## Jira API

Version 2, because it takes plain text and version 3 only takes Atlassian's document format. The spec is at
<https://dac-static.atlassian.com/cloud/jira/platform/swagger.v3.json>.

- A token without scopes works at the site. One with scopes works only at `https://api.atlassian.com/ex/jira/{cloudId}`. `connect` in `src/jira/site.blood` tries both.
- Closing an issue means following its workflow, so `Issue.close` picks among the steps the workflow offers.
- Fields are found by the name Jira shows, in the form of the project and type (`createmeta`) or of the issue (`editmeta`): `src/jira/screen.blood`.
- Sprints are in another API, `rest/agile/1.0`, whose paths are in `tests/jira_software_paths.txt`. A token with scopes needs four more for it, and gets a 401 without them. An issue's sprint can be set without that API: by ID, or by name when an issue of the project is in it.
- Jira's API can't look up a team by name, so bb reads the teams of the 100 issues that changed last.
- `bb issue artifact` is gh's name for attachments. `bb issue clone` copies what the new form takes, and names what it couldn't.
- Moving an issue to another project isn't in version 2 of the API, so `issue transfer` points to `issue clone --to`.
- Still to confirm against a real site: both kinds of token, the direction of `Blocks` and `Cloners` links, and setting a team.

## Logging in

`bb auth login` asks for Bitbucket, Jira or both. An Atlassian token with scopes belongs to one product, so both take two tokens.
`https://NAME.atlassian.net/_edge/tenant_info` answers without a login and says whether a Jira site exists.

## Questions

Menus are drawn in `src/platform/menu.blood`, like gh's: arrows move, typing filters, and space takes one of several.
With `BB_ACCESSIBLE_PROMPTER`, or on a terminal that can't draw, they are numbered lists. A question with a fixed set of answers is always a menu.

On a terminal, descriptions, comments and READMEs are shown as Markdown through Blood's `md` package, at most 120 columns wide (`BB_MDWIDTH`). Jira's API answers in its own wiki markup, which `src/jira/wiki.blood` turns into Markdown first. Scripts get the text as it is.
While a request runs, gh's spinner turns on stderr if both stdout and stderr are terminals; `BB_SPINNER_DISABLED` turns it off.

## Updates and the skill

- `bb api --cache` keeps successful JSON answers to GET in `cache/` of bb's folder, readable only by the user. A file's name is a hash of the address, the headers and the credential.
- `bb update` isn't in gh. It downloads the newest release's own `install.sh` or `install.ps1` and runs it on the folder bb is in, so there is one way to install.
  The new bb then runs `bb skill update`.
- `bb skill install` installs only bb's own skill. The agents and folders in `src/skills/agents.blood` are those of gh 2.108.0 (`internal/skills/registry`).
- `bb skill workflow` isn't in gh. It keeps the user's text about their team in `workflow.md` of bb's folder, and the skill tells agents to run it. The text isn't copied into the installed skills: an update would overwrite it, and a project's copy could publish it.
- `bb skill update` leaves alone a copy that `gh skill` installed, which has GitHub's details in its header.

## Templates

`src/template/` is Go's `text/template` with the functions that go-gh adds, over JSON. `tests/templates.json` holds templates and what go-gh v2.17.1 made of them, and `tests/e2e.py` compares bb with it.

- JSON numbers are floats, as in Go, so 1234567 prints as `1.234567e+06`; `printf "%.0f"` prints it in full.
- bb accepts a few things that Go refuses: comparing a JSON number with a whole one (`eq .number 12`), printing one with `%d`, and `range` over a number with two variables.
- `timefmt`'s `MST` prints an offset such as `+0200`, where Go names the zone if it is the computer's own.
- `call` is missing, because JSON has nothing to call.

## Command mapping

Where Bitbucket or Jira has its own word for a command, that is its name in the help and the docs, and gh's name is an alias.
`NAMES` in `tools/gen_commands.py` lists them. Flags and JSON fields keep gh's names, so scripts written for gh still work.

| Command | Bitbucket |
|---|---|
| `pr` | Pull requests. `close` is decline. `lock` has no equivalent, and the API has no endpoint for `reopen` |
| `repo` | Repositories, forks, deploy keys. `archive` has no endpoint |
| `pipeline` (`run`), `workflow` | Pipelines: what ran, and what `bitbucket-pipelines.yml` defines. Check which operations the API really offers, such as rerun and delete |
| `cache`, `secret`, `variable` | Pipelines caches, secured variables, plain variables |
| `snippet` (`gist`) | Snippets |
| `branch-restriction` (`ruleset`) | Branch restrictions |
| `release` | A tag whose message has the title and the notes. Its files are Downloads named `TAG__NAME`, because Downloads belong to the repository and not to a tag |
| `workspace` (`org`) | Workspaces |
| `search` | Code, pull requests and repositories of the user's workspaces; issues in Jira. Commits can't be searched |
| `status` | Jira issues assigned to the user, their open pull requests, and those they are asked to review. No mentions or activity feed |
| `ssh-key`, `gpg-key` | User keys |
| `issue` | Jira. `bb auth login --hostname NAME.atlassian.net` logs in, `--repo` takes a project key, and `git config bb.jira-project KEY` sets one for a repository. Beyond gh: `--status`, `--jql`, and the fields `status`, `priority` and `dueDate`, because gh's open and closed hide the workflow |
| `label` | Jira labels, which are plain words. Only `list` has an equivalent |
| `board` (`project`) | Jira's boards, to read |
| `codespace`, `copilot`, `agent-task`, `discussion`, `attestation` | No equivalent |

## Build order

1. **Foundation (done):** command tree, config, `auth`, `api`, repo detection from git remotes, `--json`, `--jq`, tables.
2. **Core (done):** `pr` and `repo`. The tool is usable from here.
3. **Pipelines (done):** `pipeline`, `workflow`, `cache`, `secret`, `variable`.
4. **Jira (done):** `issue`, and `label list`.
5. **The rest:** `browse`, `workspace`, `alias`, `extension`, `config`, `completion`, `search`, `status`, `snippet`, `branch-restriction`, `release`, the keys and `board` (Jira's boards, to read) are done.
6. **`--template` (done):** Go's template language, in `src/template/`.

Every command and flag of gh 2.108.0 now works or says why it can't, and a test in `src/cli/support_tests.blood` keeps it so.

Testing for real needs an API token and a throwaway Bitbucket repository. Until then, `tests/e2e.py` stands in for Bitbucket.
