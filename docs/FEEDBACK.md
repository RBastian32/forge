# Sharing Forge feedback

Open a project and choose **Feedback → Enable for this project**. This is optional. The setting applies to this project folder on this computer. Nothing is sent automatically.

## Record a result

Try the first result before correcting it. Open **Feedback**, choose the answers you know and press **Save feedback**. One rating covers a goal, even if it took several attempts. Include work you stopped or could not finish. Count your time explaining, checking and fixing, excluding time spent waiting.

For example, suppose Forge says an import is complete but a file is missing. Choose **No** for the first try, **Yes** for the completion claim and **Wrong result** for the obstacle. If you fix the import and use it, select **Used after fixes**.

After 48 hours, use **Edit goal** to record whether the original goal needed another correction. Leave this unknown if you cannot tell. You can also delete a rating from the edit screen.

## Review and share

Choose **Review report**. Read the text and decide if you're comfortable sharing it. Use **Copy report**, or **Download report** in a browser, then share it yourself. The recipient can read it as plain text. Each new report for the same project includes previous totals. Keep only the latest when counting results.

- The first-try count includes tested goals. The failed completion count includes only tested goals where you said Forge claimed completion. A denominator of zero means there is no evidence yet. The average uses only goals with recorded minutes.
- The project totals count session outcomes and review returns appended to Forge's existing logs since you enabled feedback. A session already underway can finish during this period. Totals include unrated work. A review return or interruption alone does not establish that a user had a problem.
- Forge checks logs when you use Feedback. If it detects a replaced or shortened log, it marks the affected totals unavailable. Changes between checks that leave no sign of lost entries can still go undetected.
- The report shows the Forge version used to export it. It excludes individual ratings, dates, project names, identifiers, prompts, code, paths and raw logs. Small totals may still reveal details about your work.

## Stop and delete

Choose **Turn off and delete** to remove this project's ratings and log starting positions. The original Forge logs and any copies you shared or saved stay in place. Re-enabling starts a new reporting period.

Local files live under `~/.forge/feedback/`, outside project repositories. Moving or replacing a project folder can detach its ratings. Turn feedback off before moving the folder if you want to delete them. To clear all projects including detached ones, close Forge and remove just the `~/.forge/feedback/` folder.
