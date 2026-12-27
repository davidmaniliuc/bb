---
name: bb
description: Use the bb command-line tool to work with Bitbucket Cloud and Jira - pull requests, repositories, Pipelines runs and logs, variables, code search and issues. Use it when a repository's remote is on bitbucket.org, when the user mentions Bitbucket, or when you would reach for gh and the project isn't on GitHub.
license: 0BSD
---

# bb

`bb` is GitHub's `gh` for Bitbucket Cloud: same commands, flags, `--json` fields and exit codes. If you know the `gh` command, type `bb` instead.
What Bitbucket can't do fails with exit code 1 and says what to use instead. Read that message rather than guessing.

## Before you start

- `git remote -v` shows bitbucket.org? Use `bb`, not `gh`. It finds the repository from the remotes; elsewhere pass `-R WORKSPACE/REPO`.
- `bb auth status` fails when there is no login, and other commands then exit with code 4. Ask the user to run `bb auth login` themselves.
  Never ask for a token, and never print one (`bb auth token`, `--show-token`).
- `bb <command> --help` lists the flags, the JSON fields, and the `gh` flags that don't work here with the reason.

## Pull requests

```sh
bb pr list --json number,title,headRefName --jq '.[] | [.number, .title] | @tsv'
bb pr view 12 --comments
bb pr diff 12
bb pr checkout 12
bb pr create --title "Fix the cart" --body-file notes.md --base main --reviewer "Ana Pop"
bb pr checks 12 --watch
bb pr review 12 --request-changes --body "The total is still wrong."
bb pr comment 12 --body "Done."
bb pr merge 12 --squash --delete-branch
```

Push the branch before `bb pr create`. Pass `--title` and `--body` (or `--fill`): without a terminal bb can't ask.
`bb pr merge` needs one of `--merge`, `--squash` or `--rebase`. Merging, declining and deleting change things for others, so do them only when asked.

There is no command for comments on a line of the diff. Use the API:

```sh
bb api repositories/{workspace}/{repo}/pullrequests/12/comments --paginate --jq '.values[] | select(.inline) | {path: .inline.path, line: .inline.to, text: .content.raw}'
bb api repositories/{workspace}/{repo}/pullrequests/12/comments --raw-field 'content[raw]=Off by one' --raw-field 'inline[path]=src/cart.py' --field 'inline[to]=42'
```

## Pipelines

```sh
bb run list --branch main --limit 5
bb run view 123 --log-failed
bb run watch 123 --exit-status
bb workflow list
bb workflow run NAME --ref main
bb variable list
bb secret set NAME --env production < value.txt
```

To fix a failing build: `bb pr checks`, then `bb run view NUMBER --log-failed`.

## Issues

They live in Jira, so names are keys such as `SHOP-12` and `--repo` takes a project's key, not a repository.

```sh
bb issue list --assignee @me --json id,title,status,priority,dueDate
bb issue list --status "In Review,QA Failed"
bb search issues --jql "assignee = currentUser() AND statusCategory != Done ORDER BY priority DESC, due ASC"
bb issue edit SHOP-12 --status "In Review"
bb issue view SHOP-12 --comments
bb issue create --repo SHOP --title "Cart total is wrong" --body "Steps to repeat it" --type Bug
bb issue close SHOP-12 --comment "Fixed in #12"
```

`state` is only OPEN or CLOSED. The column of the workflow is `status`, and its names differ between projects.
`--search` looks for words; a JQL query goes in `--jql`. `bb issue list` stays within one project and `bb search issues` covers all of them.
Moving an issue changes it for the whole team, so do it only when asked.

For the rest of Jira, such as sprints and custom fields, use its API. `bb auth status` shows the site's address:

```sh
bb api --hostname NAME.atlassian.net "rest/api/3/issue/SHOP-12?fields=*all"
```

## Search

```sh
bb status
bb search prs --review-requested @me --state open
bb search code parse_total --language python --repo WORKSPACE/REPO
bb search repos cart --owner WORKSPACE
bb search issues "wrong total" --state open
```

## Anything else

`bb api` reaches every endpoint of <https://developer.atlassian.com/cloud/bitbucket/rest/>, under `https://api.bitbucket.org/2.0/`:

```sh
bb api repositories/{workspace}/{repo}/refs/tags --paginate --jq '.values[].name'
```

`{workspace}`, `{repo}` and `{branch}` are filled in from the current repository. Lists are under `.values`, not at the top as on GitHub.
Fields make it a POST, so add `--method GET` to send them as a query.

## Differences from gh

- `closed` includes declined and superseded pull requests. A declined one can't be reopened.
- Pull requests have reviewers but no labels, assignees, milestones or projects.
- No `--template` yet; use `--json` with `--jq`.
- `gist`, `release`, `ruleset`, `ssh-key` and `gpg-key` don't work yet.

Exit codes: 0 success, 1 failure, 2 cancelled, 4 not logged in, 8 checks still running (`bb pr checks`).
