# Grind Town Bot
Runs every ~10 minutes on GitHub Actions and posts to the Grind Town Discord:
- Live war card (regular wars + CWL), turning into a recap when the war ends
- Raid Weekend card and clan news (news posts are deleted after a week)
- Sunday: donation leaderboard, monthly season recap
- Member join/leave log (optional `LOG_WEBHOOK` secret)
- Leaders (optional `LEADER_WEBHOOK` secret):
  - one Kick List card, posted daily and kept current: who to kick and why, and who to leave out of the next war
  - alert when someone joins below league 25 or rushed (heroes under 60% of the previous Town Hall's max), or TH15+ with under 100 war stars

Kick rules (co-leaders and leader exempt): no activity for 7 days, 1 or fewer attacks across the last 2 wars,
or no attack above 1 star across the last 2 wars.
