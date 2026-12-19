# Grind Town Bot
Runs every ~10 minutes on GitHub Actions and posts to the Grind Town Discord:
- Live war card (regular wars + CWL): scoreboard, open targets, who still needs to attack, latest attacks
- Reminders at 4h and 1h left
- End-of-war recap with MVP and missed attacks
- Weekly donation leaderboard (Sunday night)
- Member join/leave log (optional `LOG_WEBHOOK` secret)
- Raid Weekend card (live, then results)
- Daily leader report: inactive members + repeat war-missers (optional `LEADER_WEBHOOK` secret)
