---
name: bb
description: Use the bb command-line tool to work with Bitbucket Cloud and Jira - pull requests, repositories, Pipelines and their logs, variables, code search and issues. Use it when a repository's remote is on bitbucket.org, when the user mentions Bitbucket, or when you would reach for gh and the project isn't on GitHub.
license: 0BSD
---

# bb

`bb` is GitHub's `gh` for Bitbucket Cloud: same commands, flags, `--json` fields and exit codes. If you know the `gh` command, type `bb` instead.
What Bitbucket can't do fails with exit code 1 and says what to use instead. Read that message rather than guessing.

## Before you start

- Run `bb skill workflow`. It prints how the user's team works, such as branch names, statuses and reviewers. Follow it over the examples below; the project's own instructions come first. No output means nothing is written.
  When the user explains a habit of their team that should last, offer to add it: `bb skill workflow --body-file -` replaces the whole text, so send the old one with it.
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

`--path` and `--line` comment on a line of the diff, and `--old-line` on one that was removed. Inline comments include `path`, `line` and `originalLine` in `--json comments`:

```sh
bb pr comment 12 --path src/cart.py --line 42 --body "Off by one"
bb pr view 12 --json comments --jq '.comments[] | select(.path) | {path, line, originalLine, body}'
```

## Pipelines

```sh
bb pipeline list --branch main --limit 5
bb pipeline view 123 --log-failed
bb pipeline watch 123 --exit-status
bb workflow list
bb workflow run NAME --ref main
bb variable list
bb secret set NAME --env production < value.txt
```

To fix a failing build: `bb pr checks`, then `bb pipeline view NUMBER --log-failed`.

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

```sh
bb sprint list --json id,name,state
bb issue list --sprint @current --json id,title,status,sprint,team
bb issue view SHOP-12 --json transitions,customFields,links,attachments
bb issue create --title "Pay by card" --body "" --priority High --due-date 2026-12-31 --component Cart --sprint @current --team Checkout --field "Story Points=3" --link "relates to=SHOP-3"
bb issue edit SHOP-12 --field "Severity=Major" --add-link "is blocked by=SHOP-9"
bb issue comment SHOP-12 --body "The log" --attach build.log
bb issue artifact download SHOP-12 --dir files
bb issue clone SHOP-12 --to KEYS --link-type "relates to"
bb issue worklog SHOP-12 1h30m --body "Fixed the total"
bb timer start SHOP-12
bb timer pause
bb timer status
bb timer stop
```

`--field` takes any field by the name Jira shows, and an empty value clears it. A wrong name or value changes nothing and lists the right ones.
`transitions` lists the statuses an issue can move to now. Attachments are `bb issue artifact`. `--milestone` is Jira's fix version, not the sprint.
A copy "clones" the original unless `--link-type` or `--no-link` says otherwise.
`git config bb.jira-team NAME` sets the team that new issues of this repository get.
`bb timer` tracks time locally and pauses automatically on inactivity or sleep. Start it when work on an issue begins (such as moving it to in progress), pause when stepping away, and stop it when work is ready for review. `bb timer stop` never writes to Jira: propose the elapsed duration to the user and run `bb issue worklog` only after they approve it.

For the rest of Jira, use its API. `bb auth status` shows the site's address:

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
For pull requests, Bitbucket ignores `state=OPEN` next to a `q`: write `state = "OPEN"` inside the `q`.

## Releases, snippets and rules

```sh
bb release create v1.2.0 dist/app.zip --title "1.2.0" --notes-file notes.md
bb release download v1.2.0 --pattern "*.zip" --dir dist
bb snippet create notes.md --desc "Deploy notes"
bb branch-restriction check main
bb search prs --review changes_requested --repo WORKSPACE/REPO
bb board item-list 7 --format json
```

## Differences from gh

- `closed` includes declined and superseded pull requests. A declined one can't be reopened.
- Pull requests have reviewers but no labels, assignees, milestones or projects.
- `--template` takes the same Go templates as gh's, after `--json`; `bb help formatting` lists their functions.
- A release is a tag with a message, and its files are repository downloads named `TAG__NAME`. There are no drafts or pre-releases, and `bb release delete` needs `--cleanup-tag`.
- Some commands have Bitbucket's or Jira's name, and gh's is an alias: `snippet` (`gist`), `workspace` (`org`), `pipeline` (`run`), `branch-restriction` (`ruleset`), `board` (`project`).
  `bb workflow` is what `bitbucket-pipelines.yml` defines, and `bb pipeline` what ran.
- A snippet's ID is `WORKSPACE/ID`.
- `bb board` reads Jira's boards: `list`, `view` and `item-list`.

Exit codes: 0 success, 1 failure, 2 cancelled, 4 not logged in, 8 checks still running (`bb pr checks`).
