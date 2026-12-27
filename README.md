# bb

A command-line tool for Bitbucket Cloud that works like GitHub's `gh`, written in [Blood](https://github.com/anomalyco/blood).

It's at an early stage: every command below is tested against a stand-in for Bitbucket and Jira, and not yet against the real ones.

| Works | Over |
|---|---|
| `pr`, `repo`, `browse`, `org`, `search code`, `search prs`, `search repos` | Bitbucket |
| `run`, `workflow`, `cache`, `secret`, `variable` | Bitbucket Pipelines |
| `issue`, `label list`, `search issues` | Jira Cloud |
| `status` | Both |
| `auth`, `api`, `config`, `alias`, `extension`, `completion` | |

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

Run it again to update. The first lines of each script list its settings, such as the version and the folder. bb needs `git` and `curl`, and on a Mac, macOS 15 or later.

### For AI agents

[skills/bb](skills/bb/SKILL.md) is a skill that teaches coding agents to use bb. The installer adds it for Claude Code and for the agents that read `~/.agents/skills`:

```sh
curl -fsSL https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.sh | BB_SKILL=1 sh
```

On Windows, run `$env:BB_SKILL = 1` first. For other agents, or a single project, use `gh skill install davidmaniliuc/bb bb`.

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
bb run view --log-failed
bb api 'repositories/{workspace}/{repo}/pullrequests' --paginate --jq '.values[].title'
```

`bb auth login` asks whether to log in through your browser or with an Atlassian API token.
`bb auth login --help` says where to create a token and which scopes it needs.
For `bb issue`, log in to your Jira site too: `bb auth login --hostname NAME.atlassian.net`.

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
