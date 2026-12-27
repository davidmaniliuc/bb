# Plan

## Decisions

| Question | Decision |
|---|---|
| Target | Bitbucket Cloud only |
| Language | Blood (0.0.19 when the project started) |
| `issue` commands | Backed by Jira. Atlassian removed Bitbucket's own issue tracker and its API on 20 August 2026 |
| Commands with no equivalent | Explain and exit non-zero |
| HTTPS | System `curl`, with credentials over stdin |
| `--jq` | `bjq`, run in-process |

Go was considered because it could reuse gh's own code. Blood won because this is a personal project and more fun to build.

Switching language later is fine if Blood turns out to be a bad fit. Decide after step 1 of the build order, while little code depends on it.
Reasons to switch: compiler bugs that block work, a Blood update that breaks large parts of the code, or `curl` and `bjq` not holding up in real use.
Go, forked from gh, is the fallback. The command mapping and API notes below apply in any language.

## Tested: bjq as a library

`bjq` is Blood's jq implementation (`apps/bjq` in `anomalyco/blood`, MIT, targets jq 1.8.2).
A test program ran it in-process on Blood 0.0.19 with correct results:

```blood
pub fn jq(json: str, filter: str) -> u8 needs { std.sys.Stdio } fails { std.sys.IoError } {
    provide { std.sys.MemFs } {
        std.sys.write_text("in.json", json)?
        bjq.exec_words_sandboxed(["-r", "-c", filter.clone(), "in.json"], 1048576)
    }
}
```

It was added with:

```blood
Dep { name: "bjq", source: .Git { url: "https://github.com/anomalyco/blood.git", tag: "v0.0.19", path: "apps/bjq" }, allow_ffi: true, caps: [.Clock, .Env, .Fs, .Process, .Stdio] }
```

`blood build` passes, but `blood check` refuses bjq's own `main` because it needs `std.os.Libc`.
Untested fix: keep a copy in this repo without that `main`, along with its MIT notice.

## Useful in Blood's standard library

- `cli.Spec` builds a command tree at runtime (`cli.root`, `cli.sub_aliased`, `cli.arg`, `cli.matches`) and `cli.complete` writes shell completions.
  Idea: generate the tree from `gh help reference`, so commands and flags match gh without typing them by hand.
- `std.json.Value` for JSON of unknown shape, `std.sys.spawn_io` for child processes with stdin, `std.sys.Tty.prompt_no_echo` for secrets,
  `std.sys.Stdio.is_tty` for table or tab-separated output, `std.enc.push_percent` for URLs.

## Bitbucket API

The spec is at <https://api.bitbucket.org/swagger.json> (174 paths). Use it to build a mock server for tests.

App passwords were due to be removed on 28 July 2026, so log in with Atlassian API tokens.
Still to confirm against a real account:

- REST calls use Basic auth with the Atlassian account email and the token.
- Git over HTTPS uses the username `x-bitbucket-api-token-auth` and the token.
- Scopes don't imply each other: pull requests need `read:pullrequest:bitbucket` as well as `read:repository:bitbucket`.

## Command mapping

| gh | Bitbucket |
|---|---|
| `pr` | Pull requests. `close` is decline. `lock` has no equivalent, and the API has no endpoint for `reopen` |
| `repo` | Repositories, forks, deploy keys. `archive` has no endpoint |
| `run`, `workflow` | Pipelines. Check which operations the API really offers, such as rerun and delete |
| `cache`, `secret`, `variable` | Pipelines caches, secured variables, plain variables |
| `gist` | Snippets |
| `ruleset` | Branch restrictions |
| `release` | Tags plus Downloads, or unsupported. Not decided |
| `org` | Workspaces |
| `search` | Code search per workspace. Check the rest |
| `ssh-key`, `gpg-key` | User keys |
| `issue` | Jira |
| `label`, `project` | Not decided. Jira may cover them |
| `codespace`, `copilot`, `agent-task`, `discussion`, `attestation` | No equivalent |

## Build order

1. **Foundation:** command tree, config, `auth`, `api`, repo detection from git remotes, `--json`, `--jq`, tables.
2. **Core:** `pr` and `repo`. The tool is usable from here.
3. **Pipelines:** `run`, `workflow`, `cache`, `secret`, `variable`.
4. **Jira:** `issue`.
5. **The rest:** `gist`, `ruleset`, `search`, keys, `browse`, `status`, `alias`, `extension`, `config`, `completion`.
6. **`--template`:** a subset of Go's template language. This is the hardest part left.

Testing for real needs an API token and a throwaway Bitbucket repository. Token storage is open too: probably the macOS Keychain through `security`,
but check how to keep the token out of its arguments.
