"""
Grind Town live war card - runs on GitHub Actions every ~10 minutes.

Secrets (repo Settings > Secrets and variables > Actions):
  COC_TOKEN     Clash API key made for IP 45.79.218.79 (RoyaleAPI proxy)
  WAR_WEBHOOK   Discord webhook link for #announcements

Each run checks the current war and keeps ONE card in Discord up to date:
- same stage  -> edits the card (stars, destruction, countdown, who's left)
- new stage   -> posts a new card (notifies people) and deletes the old one
State is saved in state.json in this repo between runs.
"""

import datetime
import json
import os
import urllib.error
import urllib.parse
import urllib.request

CLAN_TAG = "#2RPJ0J0CV"
API = os.environ.get("COC_API", "https://cocproxy.royaleapi.dev/v1")
TOKEN = os.environ["COC_TOKEN"]
WEBHOOK = os.environ["WAR_WEBHOOK"].strip()
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

GREEN, YELLOW, RED = 0x2BB24C, 0xFBC924, 0xE5484D
UA = {"User-Agent": "GrindTownBot/1.0"}


def http(url, method="GET", body=None, headers=None):
    h = dict(UA)
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def current_war():
    url = f"{API}/clans/{urllib.parse.quote(CLAN_TAG)}/currentwar"
    try:
        return http(url, headers={"Authorization": f"Bearer {TOKEN}"})
    except urllib.error.HTTPError as e:
        try:
            reason = json.load(e).get("reason", "")
        except Exception:
            reason = ""
        raise SystemExit(f"Clash API error {e.code} {reason}. "
                         "Is the key made for 45.79.218.79 and the war log public?")


def unix(ts):
    dt = datetime.datetime.strptime(ts, "%Y%m%dT%H%M%S.%fZ")
    return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())


def fields(war):
    us, them, state = war["clan"], war["opponent"], war["state"]
    size = war.get("teamSize", len(us.get("members", [])))
    per = war.get("attacksPerMember", 2)
    f = [{"name": "Matchup", "value": f"{size} v {size}", "inline": True},
         {"name": "Opponent", "value": f"Level {them.get('clanLevel', '?')}", "inline": True}]
    if state == "preparation":
        f.append({"name": "Battle day starts", "value": f"<t:{unix(war['startTime'])}:R>", "inline": True})
        return f
    f += [{"name": "Ends" if state == "inWar" else "Ended",
           "value": f"<t:{unix(war['endTime'])}:R>", "inline": True},
          {"name": "Stars", "value": f"**{us.get('stars', 0)}** - {them.get('stars', 0)}", "inline": True},
          {"name": "Destruction",
           "value": f"**{us.get('destructionPercentage', 0):.1f}%** - {them.get('destructionPercentage', 0):.1f}%",
           "inline": True},
          {"name": "Attacks used", "value": f"{us.get('attacks', 0)} / {size * per}", "inline": True}]
    if state == "inWar":
        left = [f"{m['mapPosition']}. {m['name']} ({per - len(m.get('attacks', []))} left)"
                for m in sorted(us.get("members", []), key=lambda m: m.get("mapPosition", 0))
                if per - len(m.get("attacks", [])) > 0]
        text = "\n".join(left) or "Everyone has attacked!"
        if len(text) > 1000:
            text = text[:990].rsplit("\n", 1)[0] + "\n..."
        f.append({"name": "Still need to attack", "value": text, "inline": False})
    return f


def embed(war):
    us, them, state = war["clan"], war["opponent"], war["state"]
    if state == "preparation":
        title, desc, color = "Preparation day", "War found! Scout the enemy base and plan your hits.", YELLOW
    elif state == "inWar":
        title, desc, color = "Battle day is live", "Attacks are open. Use **both attacks** and hit your assigned base first.", RED
    else:
        a, b = us.get("stars", 0), them.get("stars", 0)
        if a == b:
            a, b = us.get("destructionPercentage", 0), them.get("destructionPercentage", 0)
        title, desc, color = (("Victory!", "We won the war. GG everyone!", GREEN) if a > b else
                              ("War over", "We lost this one. On to the next!", RED) if a < b else
                              ("War over", "It's a tie!", YELLOW))
    return {"author": {"name": f"{us['name']} vs {them['name']}", "icon_url": us.get("badgeUrls", {}).get("small")},
            "thumbnail": {"url": them.get("badgeUrls", {}).get("medium")},
            "title": title, "description": desc, "color": color, "fields": fields(war),
            "footer": {"text": "Live \u2022 last checked"},
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}


def load_state():
    try:
        return json.load(open(STATE_FILE))
    except Exception:
        return {}


def main():
    war = current_war()
    state = load_state()
    if war.get("state") in (None, "notInWar"):
        print("Not in a war.")
        return

    war_id = war.get("preparationStartTime", "")
    stage = war["state"]
    same_war = state.get("war_id") == war_id
    if same_war and state.get("stage") == "warEnded" and stage == "warEnded":
        print("War already finished and posted.")
        return

    card = embed(war)
    if same_war and state.get("stage") == stage and state.get("msg_id"):
        try:
            http(f"{WEBHOOK}/messages/{state['msg_id']}", "PATCH", {"embeds": [card]})
            print("Updated card.")
            return
        except urllib.error.HTTPError:
            print("Old card gone, posting a new one.")

    msg = http(WEBHOOK + "?wait=true", "POST", {"embeds": [card], "allowed_mentions": {"parse": []}})
    print("Posted new card:", card["title"])
    if state.get("msg_id"):
        try:
            http(f"{WEBHOOK}/messages/{state['msg_id']}", "DELETE")
        except Exception:
            pass
    json.dump({"war_id": war_id, "stage": stage, "msg_id": msg["id"]}, open(STATE_FILE, "w"))


if __name__ == "__main__":
    main()
