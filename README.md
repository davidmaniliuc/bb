# bb

A command-line tool for Bitbucket Cloud that works like GitHub's `gh`, written in [Blood](https://github.com/anomalyco/blood).

It's at an early stage. `bb auth` and `bb api` work. Every other `gh` command exists too: it says that it isn't ready yet, or why Bitbucket can't do it.
[docs/PLAN.md](docs/PLAN.md) has the build order.

## Build

You need Blood 0.0.25, Clang 16 or newer, `git` and `curl`.

```sh
blood build bb.main -o ./bb
```

## Use

```sh
bb auth login
bb api user --jq .display_name
bb api 'repositories/{workspace}/{repo}/pullrequests' --paginate --jq '.values[].title'
```

`bb auth login` asks for an Atlassian API token. `bb auth login --help` says where to create one and which scopes it needs.

## Test

```sh
tools/verify.py
```

The end-to-end tests use a stand-in for Bitbucket on your machine and a throwaway keychain, so they never touch your account.
