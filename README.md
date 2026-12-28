# bb

A command-line tool for Bitbucket Cloud that works like GitHub's `gh`, written in [Blood](https://github.com/anomalyco/blood).

It's at an early stage: every command below is tested against a stand-in for Bitbucket and Jira, and few of them have been used with the real ones.

| Works | Over |
|---|---|
| `pr`, `repo`, `release`, `snippet`, `branch-restriction`, `ssh-key`, `gpg-key`, `browse`, `workspace`, `search code`, `search prs`, `search repos` | Bitbucket |
| `pipeline`, `workflow`, `cache`, `secret`, `variable` | Bitbucket Pipelines |
| `issue`, `sprint`, `board` (to read), `label list`, `search issues` | Jira Cloud |
| `status` | Both |
| `auth`, `api`, `config`, `alias`, `extension`, `completion`, `skill install`, `update` | |

Where Bitbucket or Jira has its own word, bb uses it, and `gh`'s name is an alias that works the same:

| bb | Alias, from `gh` |
|---|---|
| `bb snippet` | `bb gist` |
| `bb workspace` | `bb org` |
| `bb pipeline` | `bb run` |
| `bb branch-restriction` | `bb ruleset` |
| `bb board` (Jira) | `bb project` |

`bb workflow` keeps its name: it is for what `bitbucket-pipelines.yml` defines, and `bb pipeline` for what ran.

Every other `gh` command exists too: it says that it isn't ready yet, or why Bitbucket can't do it and what to use instead. Flags work the same way.
[docs/PLAN.md](docs/PLAN.md) has the build order.

## Install

macOS and Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.sh | sh
```

Windows, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.ps1 | iex
```

`bb update` gets the newest release later. The first lines of each script list its settings, such as the version and the folder. bb needs `git` and `curl`, and on a Mac, macOS 15 or later.

Windows support is experimental, because Blood's is. Every change is tested on Windows too, but expect more rough edges there.

Or paste this prompt into your coding agent:

```text
Set up bb from https://github.com/davidmaniliuc/bb and read its skill.
```

Agents: follow [docs/agent-setup.md](docs/agent-setup.md). The user logs in themselves, so you never need their tokens.

### For AI agents

bb comes with [a skill](skills/bb/SKILL.md) that teaches coding agents to use it:

```sh
bb skill install
```

It asks which agents you use, and knows about 40 of them. In a script, name them: `bb skill install --agent claude-code,codex --scope user`.
`bb update` updates the skill too.

Tell your agents how your team works, such as branch names, Jira statuses and reviewers:

```sh
bb skill workflow --edit
```

The skill has them read it before they start. The text stays on your computer, serves all your projects, and updates leave it alone.
To share one with your team, save a file with `bb skill workflow --body-file team.md`.

## Build

You need Blood 0.0.25, Clang 16 or newer, `git` and `curl`.

```sh
blood build bb.main -o ./bb
```

## Use

```sh
bb auth login
bb repo clone WORKSPACE/REPO
bb pr create --fill
bb pr checks --watch
bb pipeline view --log-failed
bb api 'repositories/{workspace}/{repo}/pullrequests' --paginate --jq '.values[].title'
```

`bb auth login` takes you through logging in to Bitbucket and to Jira, where the issues are: which tokens to create, with which scopes,
and which Jira project belongs to the repository. `bb auth login --help` has the same for scripts.

### The browser login's app

The browser login needs an app registered with Bitbucket, and bb doesn't have one built in yet. Until then, bb only offers the token,
unless you register an app of your own:

1. In a workspace you administer, open the settings, then **OAuth consumers**, then **Add consumer**.
2. Set the callback URL to `http://localhost:8976/callback` and make it a private consumer.
3. Give it these permissions: account write, repositories admin and delete, pull requests write, pipelines write and variables, snippets write.
4. Save its key and secret as `{"key": "...", "secret": "..."}` in `~/.config/bb/oauth-app.json`, or `%APPDATA%\bb\oauth-app.json` on Windows.

## Test

```sh
tools/verify.py
```

The end-to-end tests use a stand-in for Bitbucket on your machine and a throwaway keychain, so they never touch your account.

## Release

Set the version in `src/bb.blood` and `package.blood`, then push a tag such as `v0.1.0`. CI tests the archives and publishes them.

## License

[0BSD](LICENSE): do what you like with it. [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) covers the parts from other projects.
