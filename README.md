# StudyRank — First-to-DONE Edition

## What changed
Members now simply type `DONE` in the channel where an active competition was created.
The bot records the first DONE message per member, timestamps it, and displays the raw finish position.
No XP is awarded automatically. A moderator decides the amount.

## New commands
- `/competition_create title question` — creates a competition in the current channel.
- `DONE` — type this as a normal message in that competition channel.
- `/done_status competition_id` — view submission order and moderation status.
- `/award_done submission_id amount reason` — moderator awards any XP amount, including 0.
- `/reject_done submission_id reason` — moderator rejects a submission.
- `/rank`, `/profile`, `/leaderboard` — member progression commands.
- `/daily_set`, `/daily`, `/daily_submit`, `/daily_approve`, `/daily_reject`, `/streak` — daily challenge features.

## Deploy / update
1. Replace the old `bot.py` in your GitHub repository with this updated file.
2. Commit and push the change.
3. Railway should redeploy automatically.
4. Keep the same Railway Variables and `/data` persistent Volume.
5. Restart the service if it does not redeploy automatically.

## Permissions
Moderators need Discord's **Manage Messages** permission to use moderator commands.
The bot needs View Channels, Send Messages, Embed Links, Manage Roles, and Server Members Intent.
Place the bot's role above the level reward roles.

## Important behavior
- One DONE submission per member per competition.
- A competition accepts DONE messages only in the channel where it was created.
- The bot does not inspect answers or require photos.
- XP is only awarded when a moderator uses `/award_done`.
- The original timestamp determines finish order, even if a moderator reviews later.
- The SQLite database must remain on Railway's persistent Volume at `/data/studyrank.db`.
