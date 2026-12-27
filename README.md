# bb

A command-line tool for Bitbucket Cloud that works like GitHub's `gh`, written in [Blood](https://github.com/anomalyco/blood).

It's at an early stage: every command below is tested against a stand-in for Bitbucket and Jira, and few of them have been used with the real ones.

| Works | Over |
|---|---|
| `pr`, `repo`, `release`, `gist`, `ruleset`, `ssh-key`, `gpg-key`, `browse`, `org`, `search code`, `search prs`, `search repos` | Bitbucket |
| `run`, `workflow`, `cache`, `secret`, `variable` | Bitbucket Pipelines |
| `issue`, `sprint`, `project` (boards, to read), `label list`, `search issues` | Jira Cloud |
| `status` | Both |
| `auth`, `api`, `config`, `alias`, `extension`, `completion`, `skill install`, `update` | |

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

### Let an agent set it up

Paste this into your coding agent, from the folder of a repository:

```text
Set up bb, a command-line tool for Bitbucket and Jira that works like GitHub's gh.

1. If `bb --version` fails, install it.
   macOS and Linux: curl -fsSL https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.sh | sh
   Windows, in PowerShell: irm https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.ps1 | iex
   If bb still isn't found, use the full path that the installer printed, and tell me what to add to my PATH.
   If bb was already there, run `bb update`.
2. Install its skill for yourself: bb skill install --agent YOUR_ID --scope user
   `bb skill install --help` lists the IDs, such as claude-code, codex or cursor. Then read the SKILL.md it installed.
3. Run `bb auth status`. If Bitbucket or Jira is missing, ask me to run `bb auth login` in a terminal of my own, and wait.
   Never ask me for a token, and never print one.
4. If this repository has issues in Jira and `git config bb.jira-project` is empty, ask me for the project's key,
   then run `git config bb.jira-project KEY`.
5. Run `bb skill workflow`. If it prints nothing, ask me how my team works (branch names, Jira statuses, reviewers, how we merge),
   show me a short text, and save it with `bb skill workflow --body-file -`.
6. Check that `bb pr list` and `bb issue list` work, and tell me what you set up and what is left for me to do.
```

The agent never sees your tokens: you log in yourself.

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
bb run view --log-failed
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
