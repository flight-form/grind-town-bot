"""
Grind Town Bot - runs on GitHub Actions every ~10 minutes.

Secrets (repo Settings > Secrets and variables > Actions):
  COC_TOKEN     Clash API key made for IP 45.79.218.79 (RoyaleAPI proxy)
  WAR_WEBHOOK   Discord webhook for #announcements (war cards, reminders, recaps)
  LOG_WEBHOOK   (optional) webhook for a log channel (members joining / leaving)
  DONO_WEBHOOK  (optional) webhook for the weekly donation leaderboard
                (falls back to WAR_WEBHOOK)

What it does each run:
  * Live war card (regular wars AND CWL): one card, edited in place, re-posted
    when the war changes stage so people get notified.
  * Reminders at 4h and 1h left listing who still has attacks.
  * End-of-war recap: result, MVP, best attacks, missed attacks.
  * Weekly donation leaderboard (Sunday night, US Eastern).
  * Member join / leave log (only if LOG_WEBHOOK is set).
State lives in state.json between runs.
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
WAR_HOOK = os.environ["WAR_WEBHOOK"].strip()
LOG_HOOK = os.environ.get("LOG_WEBHOOK", "").strip()
DONO_HOOK = os.environ.get("DONO_WEBHOOK", "").strip() or WAR_HOOK
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

GREEN, YELLOW, RED, GREY = 0x2BB24C, 0xFBC924, 0xE5484D, 0x5865F2
UA = {"User-Agent": "GrindTownBot/2.0"}
NOW = datetime.datetime.now(datetime.timezone.utc)


# ================================================================ HTTP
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


def coc(path):
    url = API + path
    try:
        return http(url, headers={"Authorization": f"Bearer {TOKEN}"})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        try:
            reason = json.load(e).get("reason", "")
        except Exception:
            reason = ""
        raise SystemExit(f"Clash API error {e.code} {reason} on {path}")


def q(tag):
    return urllib.parse.quote(tag)


def send(hook, embeds, content=None):
    body = {"embeds": embeds, "allowed_mentions": {"parse": []}}
    if content:
        body["content"] = content
    return http(hook + "?wait=true", "POST", body)["id"]


def edit(hook, msg_id, embeds):
    http(f"{hook}/messages/{msg_id}", "PATCH", {"embeds": embeds})


def delete(hook, msg_id):
    try:
        http(f"{hook}/messages/{msg_id}", "DELETE")
    except Exception:
        pass


# ================================================================ helpers
def ts(s):
    dt = datetime.datetime.strptime(s, "%Y%m%dT%H%M%S.%fZ")
    return dt.replace(tzinfo=datetime.timezone.utc)


def rel(s):
    return f"<t:{int(ts(s).timestamp())}:R>"


def bar(pct, width=14):
    filled = round(max(0, min(100, pct)) / 100 * width)
    return "\u2588" * filled + "\u2591" * (width - filled)


def stars(n):
    return "\u2605" * n + "\u2606" * (3 - n)


def clip(text, limit=1000):
    if len(text) <= limit:
        return text
    return text[:limit - 10].rsplit("\n", 1)[0] + "\n..."


def footer(extra=""):
    sep = " \u2022 "
    return {"text": "Grind Town Bot" + (sep + extra if extra else "") + sep + "updated"}


# ================================================================ war data
def find_war():
    """Return (war, is_cwl). Regular war first, then CWL."""
    war = coc(f"/clans/{q(CLAN_TAG)}/currentwar")
    if war and war.get("state") not in (None, "notInWar"):
        return war, False
    group = coc(f"/clans/{q(CLAN_TAG)}/currentwar/leaguegroup")
    if not group or group.get("state") not in ("preparation", "inWar"):
        return None, False
    found = {}
    for rnd in reversed(group.get("rounds", [])):
        for tag in rnd.get("warTags", []):
            if tag == "#0":
                continue
            w = coc(f"/clanwarleagues/wars/{q(tag)}")
            if not w:
                continue
            if w["opponent"]["tag"] == CLAN_TAG:            # always show us as "clan"
                w["clan"], w["opponent"] = w["opponent"], w["clan"]
            if w["clan"]["tag"] != CLAN_TAG:
                continue
            w["attacksPerMember"] = 1
            w["warTag"] = tag
            found.setdefault(w["state"], w)
        if "inWar" in found:
            break
    war = found.get("inWar") or found.get("preparation") or found.get("warEnded")
    return war, bool(war)


def war_key(war):
    return war.get("warTag") or war.get("preparationStartTime", "")


def per_member(war):
    return war.get("attacksPerMember", 2)


def all_attacks(side):
    out = []
    for m in side.get("members", []):
        for a in m.get("attacks", []) or []:
            out.append({**a, "attacker": m})
    return out


def standing(war):
    us, them = war["clan"], war["opponent"]
    a, b = us.get("stars", 0), them.get("stars", 0)
    if a != b:
        return ("Winning", a - b, "stars") if a > b else ("Losing", b - a, "stars")
    da, db = us.get("destructionPercentage", 0), them.get("destructionPercentage", 0)
    if abs(da - db) < 0.01:
        return ("Tied", 0, "")
    return ("Winning", da - db, "%") if da > db else ("Losing", db - da, "%")


def scoreboard(war):
    us, them = war["clan"], war["opponent"]
    n1, n2 = us["name"][:14], them["name"][:14]
    w = max(len(n1), len(n2))
    rows = []
    for name, side in ((n1, us), (n2, them)):
        d = side.get("destructionPercentage", 0)
        rows.append(f"{name:<{w}}  \u2605{side.get('stars', 0):>3}  {bar(d)} {d:5.1f}%")
    return "```\n" + "\n".join(rows) + "\n```"


# ================================================================ war embeds
def header(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    return {
        "author": {"name": f"{us['name']}  vs  {them['name']}" + ("  \u2022  CWL" if is_cwl else ""),
                   "icon_url": us.get("badgeUrls", {}).get("small")},
        "thumbnail": {"url": them.get("badgeUrls", {}).get("large") or them.get("badgeUrls", {}).get("medium")},
    }


def prep_embeds(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    size = war.get("teamSize", len(us.get("members", [])))
    th_us = sorted((m.get("townhallLevel", 0) for m in us.get("members", [])), reverse=True)
    th_them = sorted((m.get("townhallLevel", 0) for m in them.get("members", [])), reverse=True)

    def th_mix(ths):
        counts = {}
        for t in ths:
            counts[t] = counts.get(t, 0) + 1
        return "  ".join(f"TH{t}\u00d7{c}" for t, c in sorted(counts.items(), reverse=True)) or "?"

    e = header(war, is_cwl)
    e.update({
        "title": "Preparation Day",
        "description": f"War found! Battle day starts {rel(war['startTime'])}.\n"
                       f"Scout the enemy, set your war base, and plan your hits.",
        "color": YELLOW,
        "fields": [
            {"name": "Matchup", "value": f"{size} v {size}", "inline": True},
            {"name": "Enemy clan", "value": f"Level {them.get('clanLevel', '?')}", "inline": True},
            {"name": "Attacks each", "value": str(per_member(war)), "inline": True},
            {"name": "Our lineup", "value": th_mix(th_us), "inline": False},
            {"name": "Their lineup", "value": th_mix(th_them), "inline": False},
        ],
        "footer": footer("prep day"),
        "timestamp": NOW.isoformat(),
    })
    return [e]


def battle_embeds(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    per = per_member(war)
    size = war.get("teamSize", len(us.get("members", [])))
    total = size * per
    used = us.get("attacks", 0)
    status, margin, unit = standing(war)
    margin_txt = "" if status == "Tied" else (f" by **{margin}** star{'s' if margin != 1 else ''}"
                                              if unit == "stars" else f" by **{margin:.1f}%**")
    color = GREEN if status == "Winning" else RED if status == "Losing" else YELLOW

    our_atk = all_attacks(us)
    breakdown = {3: 0, 2: 0, 1: 0, 0: 0}
    for a in our_atk:
        breakdown[a.get("stars", 0)] += 1

    # enemy bases we haven't 3-starred yet
    open_targets = []
    for m in sorted(them.get("members", []), key=lambda m: m.get("mapPosition", 0)):
        best = m.get("bestOpponentAttack")
        if not best or best.get("stars", 0) < 3:
            have = best.get("stars", 0) if best else 0
            open_targets.append(f"`#{m['mapPosition']:>2}` TH{m.get('townhallLevel', '?')} {stars(have)}")
    # who still has attacks
    left = []
    for m in sorted(us.get("members", []), key=lambda m: m.get("mapPosition", 0)):
        n = per - len(m.get("attacks", []) or [])
        if n > 0:
            left.append(f"`#{m['mapPosition']:>2}` {m['name']} (TH{m.get('townhallLevel', '?')}) \u2014 {n} left")

    e = header(war, is_cwl)
    e.update({
        "title": "Battle Day",
        "description": f"**{status}**{margin_txt} \u2022 ends {rel(war['endTime'])}\n{scoreboard(war)}",
        "color": color,
        "fields": [
            {"name": "Attacks used", "value": f"{used} / {total}", "inline": True},
            {"name": "Our hits", "value": f"3\u2605 {breakdown[3]}  2\u2605 {breakdown[2]}  1\u2605 {breakdown[1]}  0\u2605 {breakdown[0]}", "inline": True},
            {"name": "Their attacks", "value": f"{them.get('attacks', 0)} / {total}", "inline": True},
            {"name": f"Open targets ({len(open_targets)})",
             "value": clip("\n".join(open_targets) or "Every base is 3-starred!"), "inline": True},
            {"name": f"Still need to attack ({len(left)})",
             "value": clip("\n".join(left) or "Everyone has attacked!"), "inline": True},
        ],
        "footer": footer("battle day"),
        "timestamp": NOW.isoformat(),
    })

    # recent attacks feed (both sides)
    names = {m["tag"]: m for m in us.get("members", []) + them.get("members", [])}
    feed = []
    for a in all_attacks(us) + all_attacks(them):
        feed.append(a)
    feed.sort(key=lambda a: a.get("order", 0), reverse=True)
    lines = []
    for a in feed[:8]:
        ours = a["attacker"]["tag"] in {m["tag"] for m in us.get("members", [])}
        d = names.get(a.get("defenderTag"), {})
        arrow = "\u2694\ufe0f" if ours else "\U0001f6e1\ufe0f"
        lines.append(f"{arrow} **{a['attacker']['name']}** \u2192 #{d.get('mapPosition', '?')} "
                     f"{stars(a.get('stars', 0))} {a.get('destructionPercentage', 0)}%")
    embeds = [e]
    if lines:
        embeds.append({"title": "Latest attacks", "description": clip("\n".join(lines), 2000),
                       "color": color})
    return embeds


def result_embeds(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    per = per_member(war)
    status, margin, unit = standing(war)
    title = {"Winning": "Victory!", "Losing": "Defeat", "Tied": "Draw"}[status]
    color = {"Winning": GREEN, "Losing": RED, "Tied": YELLOW}[status]

    members = us.get("members", [])
    def score(m):
        atks = m.get("attacks", []) or []
        return (sum(a.get("stars", 0) for a in atks),
                sum(a.get("destructionPercentage", 0) for a in atks))
    mvp = max(members, key=score) if members else None
    triples = [a for a in all_attacks(us) if a.get("stars") == 3]
    missed = [f"{m['name']} ({per - len(m.get('attacks', []) or [])})"
              for m in members if per - len(m.get("attacks", []) or []) > 0]

    e = header(war, is_cwl)
    e.update({
        "title": title,
        "description": scoreboard(war),
        "color": color,
        "fields": [
            {"name": "MVP", "value": (f"**{mvp['name']}** \u2014 {score(mvp)[0]}\u2605, "
                                      f"{score(mvp)[1]:.0f}% total") if mvp else "\u2014", "inline": True},
            {"name": "3-star hits", "value": str(len(triples)), "inline": True},
            {"name": "Attacks used", "value": f"{us.get('attacks', 0)} / {len(members) * per}", "inline": True},
            {"name": f"Missed attacks ({len(missed)})",
             "value": clip(", ".join(missed) or "Nobody, perfect war!"), "inline": False},
        ],
        "footer": footer("final"),
        "timestamp": NOW.isoformat(),
    })
    return [e]


def war_embeds(war, is_cwl):
    s = war["state"]
    if s == "preparation":
        return prep_embeds(war, is_cwl)
    if s == "inWar":
        return battle_embeds(war, is_cwl)
    return result_embeds(war, is_cwl)


# ================================================================ jobs
def job_war(state):
    war, is_cwl = find_war()
    ws = state.setdefault("war", {})
    if not war:
        print("Not in a war.")
        return
    key, stage = war_key(war), war["state"]
    same = ws.get("key") == key

    if same and ws.get("stage") == "warEnded" and stage == "warEnded":
        print("War finished, recap already posted.")
        return

    embeds = war_embeds(war, is_cwl)
    if same and ws.get("stage") == stage and ws.get("msg_id"):
        try:
            edit(WAR_HOOK, ws["msg_id"], embeds)
            print(f"Updated {stage} card.")
        except urllib.error.HTTPError:
            ws["msg_id"] = None
    if not (same and ws.get("stage") == stage and ws.get("msg_id")):
        new_id = send(WAR_HOOK, embeds)
        if ws.get("msg_id"):
            delete(WAR_HOOK, ws["msg_id"])
        if not same:                                  # brand-new war: reset reminders
            for rid in ws.get("reminder_ids", []):
                delete(WAR_HOOK, rid)
            ws["reminders"], ws["reminder_ids"] = [], []
        ws.update({"key": key, "stage": stage, "msg_id": new_id})
        print(f"Posted new {stage} card.")

    # reminders at 4h and 1h left
    if stage == "inWar":
        hours_left = (ts(war["endTime"]) - NOW).total_seconds() / 3600
        per = per_member(war)
        left = [f"{m['name']} ({per - len(m.get('attacks', []) or [])})"
                for m in sorted(war["clan"].get("members", []), key=lambda m: m.get("mapPosition", 0))
                if per - len(m.get("attacks", []) or []) > 0]
        for mark in (1, 4):          # smallest window that applies, so the title is right
            if hours_left <= mark and mark not in ws.get("reminders", []) and left:
                rid = send(WAR_HOOK, [{
                    "title": f"{mark} hour{'s' if mark > 1 else ''} left in war!",
                    "description": f"War ends {rel(war['endTime'])}. If your name is here, attack now:\n\n"
                                   + clip("\n".join(left), 3500),
                    "color": RED, "footer": footer("reminder"), "timestamp": NOW.isoformat()}])
                for old in ws.get("reminder_ids", []):
                    delete(WAR_HOOK, old)
                ws["reminders"] = ws.get("reminders", []) + [m for m in (1, 4) if m >= mark]
                ws["reminder_ids"] = [rid]
                print(f"Sent {mark}h reminder.")
                break
    if stage == "warEnded":
        for rid in ws.get("reminder_ids", []):
            delete(WAR_HOOK, rid)
        ws["reminder_ids"] = []


def job_members(state):
    clan = coc(f"/clans/{q(CLAN_TAG)}")
    if not clan:
        return clan
    now_members = {m["tag"]: m["name"] for m in clan.get("memberList", [])}
    old = state.get("members")
    state["members"] = now_members
    if old is None or not LOG_HOOK:
        return clan
    joined = [now_members[t] for t in now_members if t not in old]
    left = [old[t] for t in old if t not in now_members]
    lines = [f"\u2795 **{n}** joined the clan" for n in joined] + \
            [f"\u2796 **{n}** left the clan" for n in left]
    if lines:
        send(LOG_HOOK, [{"description": clip("\n".join(lines), 3500), "color": GREY,
                         "footer": footer(f"{len(now_members)}/50 members"),
                         "timestamp": NOW.isoformat()}])
        print("Posted member changes.")
    return clan


def job_donations(state, clan):
    # Sunday 8pm-midnight US Eastern (UTC-5): Mon 01:00-05:00 UTC, before the Monday reset
    if not clan or NOW.weekday() != 0 or not (1 <= NOW.hour < 5):
        return
    week = NOW.strftime("%G-W%V")
    if state.get("dono_week") == week:
        return
    members = sorted(clan.get("memberList", []), key=lambda m: m.get("donations", 0), reverse=True)
    top = [m for m in members if m.get("donations", 0) > 0][:10]
    if not top:
        state["dono_week"] = week
        return
    medals = ["\U0001f947", "\U0001f948", "\U0001f949"]
    lines = [f"{medals[i] if i < 3 else f'`{i + 1:>2}.`'} **{m['name']}** \u2014 "
             f"{m['donations']:,} given / {m.get('donationsReceived', 0):,} received"
             for i, m in enumerate(top)]
    total = sum(m.get("donations", 0) for m in members)
    send(DONO_HOOK, [{
        "title": "Weekly Donation Leaderboard",
        "description": "\n".join(lines),
        "color": YELLOW,
        "fields": [{"name": "Clan total this week", "value": f"{total:,} troops", "inline": True}],
        "footer": footer("resets Monday"), "timestamp": NOW.isoformat()}])
    state["dono_week"] = week
    print("Posted donation leaderboard.")


# ================================================================ main
def main():
    try:
        state = json.load(open(STATE_FILE))
    except Exception:
        state = {}
    if "msg_id" in state and "war" not in state:          # migrate v1 state
        state = {"war": {"key": state.get("war_id"), "stage": state.get("stage"),
                         "msg_id": state.get("msg_id")}}

    job_war(state)
    clan = job_members(state)
    job_donations(state, clan)

    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
