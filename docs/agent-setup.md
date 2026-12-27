# Setting up bb, for coding agents

Follow these steps when someone asks you to set up bb. Work from the folder of their repository.

1. If `bb --version` works, run `bb update`. Otherwise install bb:
   - macOS and Linux: `curl -fsSL https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.sh | sh`
   - Windows, in PowerShell: `irm https://raw.githubusercontent.com/davidmaniliuc/bb/main/install.ps1 | iex`

   If `bb` still isn't found, use the full path that the installer printed, and tell the user what to add to their PATH.
2. Install the skill for yourself: `bb skill install --agent YOUR_ID --scope user`.
   `bb skill install --help` lists the IDs, such as `claude-code`, `codex` or `cursor`. Then read the SKILL.md it installed.
3. Run `bb auth status`. If Bitbucket or Jira is missing, ask the user to run `bb auth login` in a terminal of their own, and wait.
   Never ask for a token, and never print one.
4. If the repository's issues are in Jira and `git config bb.jira-project` is empty, ask for the project's key,
   then run `git config bb.jira-project KEY`.
5. Run `bb skill workflow`. If it prints nothing, ask how the team works (branch names, Jira statuses, reviewers, how they merge),
   show the user a short text, and save it with `bb skill workflow --body-file -`.
6. Check that `bb pr list` works, and `bb issue list` if they use Jira. Then say what you set up and what is left for the user to do.
