"""
Grind Town Bot - runs on GitHub Actions every ~10 minutes.

Secrets (repo Settings > Secrets and variables > Actions):
  COC_TOKEN     Clash API key made for IP 45.79.218.79 (RoyaleAPI proxy)
  WAR_WEBHOOK   Discord webhook for #announcements (war cards, reminders, recaps)
  LOG_WEBHOOK   (optional) webhook for a log channel (members joining / leaving)
  DONO_WEBHOOK  (optional) webhook for the weekly donation leaderboard
                (falls back to WAR_WEBHOOK)

What it does each run:
  * Live war card (regular wars and CWL), edited in place, re-posted when the war
    changes stage; ends as a recap.
  * Raid Weekend card, clan news.
  * Sunday: donation leaderboard and (last week of the season) season recap.
  * Leaders: one Kick List card (who to kick, who to leave out of the next war) and
    an alert when someone joins rushed, with few war stars, or below the league requirement.
State lives in state.json between runs.
"""

import datetime
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

CLAN_TAG = "#2RPJ0J0CV"
API = os.environ.get("COC_API", "https://cocproxy.royaleapi.dev/v1")
TOKEN = os.environ["COC_TOKEN"]
WAR_HOOK = os.environ["WAR_WEBHOOK"].strip()
LOG_HOOK = os.environ.get("LOG_WEBHOOK", "").strip()
LEADER_HOOK = os.environ.get("LEADER_WEBHOOK", "").strip()
BASES_HOOK = os.environ.get("BASES_WEBHOOK", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DONO_HOOK = os.environ.get("DONO_WEBHOOK", "").strip() or WAR_HOOK
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

GREEN = YELLOW = RED = GREY = 0x80848E   # gray edge on every card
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
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            # rate limit is safe to retry; server errors only when nothing would be posted twice
            if attempt == 2 or not (e.code == 429 or (e.code >= 500 and method == "GET")):
                raise
            time.sleep(2 * (attempt + 1))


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
        raise RuntimeError(f"Clash API error {e.code} {reason} on {path}")


def q(tag):
    return urllib.parse.quote(tag)


def http_file(url, method, body, png):
    """Multipart request with PNG attachments. png: bytes (meter.png) or [(name, bytes)]."""
    import uuid
    files = [("meter.png", png)] if isinstance(png, bytes) else png
    b = uuid.uuid4().hex
    body = dict(body, attachments=[{"id": i, "filename": n} for i, (n, _) in enumerate(files)])
    data = (f"--{b}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
            f"Content-Type: application/json\r\n\r\n{json.dumps(body)}\r\n").encode()
    for i, (n, d) in enumerate(files):
        data += (f"--{b}\r\nContent-Disposition: form-data; name=\"files[{i}]\"; filename=\"{n}\"\r\n"
                 f"Content-Type: image/png\r\n\r\n").encode() + d + b"\r\n"
    data += f"--{b}--\r\n".encode()
    h = dict(UA, **{"Content-Type": f"multipart/form-data; boundary={b}"})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def no_footer(embeds):
    """Just Discord's own timestamp at the bottom: no footer text, no dots."""
    for e in embeds:
        e.pop("footer", None)
    return embeds


def send(hook, embeds, content=None, png=None):
    embeds = no_footer(embeds)
    body = {"embeds": embeds, "allowed_mentions": {"parse": []}}
    if content:
        body["content"] = content
    if png:
        return http_file(hook + "?wait=true", "POST", body, png)["id"]
    return http(hook + "?wait=true", "POST", body)["id"]


def edit(hook, msg_id, embeds, png=None):
    embeds = no_footer(embeds)
    if png:
        http_file(f"{hook}/messages/{msg_id}", "PATCH", {"embeds": embeds}, png)
    else:
        http(f"{hook}/messages/{msg_id}", "PATCH", {"embeds": embeds})


# ---------------------------------------------------------------- meter image
def meter_png(segments, w=1200, h=28, gap=6):
    """segments: [(fraction, (r,g,b)), ...] from the left; a segment with
    fraction None fills from the right instead. Rest is dark grey."""
    import struct, zlib
    bg, track = (0x2B, 0x2D, 0x31), (0x4E, 0x50, 0x58)
    row = [track] * w
    x = 0
    rights = [s for s in segments if s[0] is not None and s[2:] == ("right",)]
    lefts = [s for s in segments if s not in rights]
    for frac, col, *_ in lefts:
        n = round(max(0, min(1, frac)) * w)
        for i in range(x, min(w, x + n)):
            row[i] = col
        x += n
    xr = w
    for frac, col, *_ in rights:
        n = round(max(0, min(1, frac)) * w)
        for i in range(max(0, xr - n), xr):
            row[i] = col
        xr -= n
    # small dark notch between coloured blocks and the grey track
    edges = [i for i in range(1, w) if row[i] != row[i - 1]]
    for e in edges:
        for i in range(max(0, e - gap // 2), min(w, e + gap // 2)):
            row[i] = bg
    line = b"\x00" + bytes(c for px in row for c in px)
    raw = line * h
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


FONT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Anton-Regular.ttf")


def vs_banner(war):
    """Our emblem + name  VS  their emblem + name, transparent PNG. None on failure."""
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont
        W, H, B = 1200, 400, 230

        def badge(side):
            u = side.get("badgeUrls", {})
            url = u.get("large") or u.get("medium") or u.get("small")
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                im = Image.open(io.BytesIO(r.read())).convert("RGBA")
            im = im.crop(im.getbbox())
            k = B / max(im.size)
            return im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)

        def font(text, size, maxw):
            while size > 20:
                fnt = ImageFont.truetype(FONT_FILE, size)
                if fnt.getbbox(text)[2] <= maxw:
                    return fnt
                size -= 2
            return ImageFont.truetype(FONT_FILE, size)

        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(out)
        for side, cx in ((war["clan"], 270), (war["opponent"], W - 270)):
            im = badge(side)
            out.alpha_composite(im, (cx - im.width // 2, 30 + (B - im.height) // 2))
            name = side["name"].upper()
            fnt = font(name, 64, 460)
            d.text((cx, 330), name, font=fnt, fill="white", anchor="mm")
        d.text((W // 2, 30 + B // 2), "VS", font=ImageFont.truetype(FONT_FILE, 120),
               fill=(0xFB, 0xC9, 0x24), anchor="mm")
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue()
    except Exception as e:
        print(f"Banner skipped: {e!r}")
        return None


def title_banner(side, text):
    """Our emblem next to a big title, same look as the war banner. None on failure."""
    try:
        import io
        from PIL import Image, ImageDraw, ImageFont
        W, H, B = 1200, 300, 230
        u = side.get("badgeUrls", {})
        req = urllib.request.Request(u.get("large") or u.get("medium") or u.get("small"), headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            im = Image.open(io.BytesIO(r.read())).convert("RGBA")
        im = im.crop(im.getbbox())
        k = B / max(im.size)
        im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
        size = 130
        while size > 40 and ImageFont.truetype(FONT_FILE, size).getbbox(text)[2] > W - im.width - 140:
            size -= 4
        fnt = ImageFont.truetype(FONT_FILE, size)
        tw = fnt.getbbox(text)[2]
        x0 = (W - (im.width + 50 + tw)) // 2
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out.alpha_composite(im, (x0, (H - im.height) // 2))
        ImageDraw.Draw(out).text((x0 + im.width + 50, H // 2), text, font=fnt, fill="white", anchor="lm")
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue()
    except Exception as e:
        print(f"Banner skipped: {e!r}")
        return None


def styled(title, desc, fields, banner=None, meter=None, foot="", color=None, divider=True):
    """House-style card. With a banner: top box (title + banner) and bottom box
    (stats + meter). Without one: a single box. Returns (embeds, files)."""
    color = GREEN if color is None else color
    files = []
    body = {"color": color, "fields": fields, "footer": footer(foot), "timestamp": NOW.isoformat()}
    if meter or divider:
        body["image"] = {"url": "attachment://meter.png"} if meter else DIVIDER
    if meter:
        files.append(("meter.png", meter))
    if not banner:
        body["title"] = title
        if desc:
            body["description"] = desc
        return [body], files or None
    top = {"title": title, "color": color, "image": {"url": "attachment://vs.png"}}
    if desc:
        top["description"] = desc
    files.append(("vs.png", banner))
    return [top, body], files or None


def split_meter(good, total):
    total = max(total, 1)
    g = max(0, min(1, good / total))
    return meter_png([(g, (0x2B, 0xB2, 0x4C)), (1 - g, (0xFB, 0xC9, 0x24))])


def war_meter(war):
    pct = war["clan"].get("destructionPercentage", 0) / 100     # green = our destruction
    return meter_png([(pct, (0x2B, 0xB2, 0x4C)), (1 - pct, (0xFB, 0xC9, 0x24))])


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


def esc(name):
    return "".join("\\" + c if c in "\\*_~`|>[]" else c for c in str(name))


def when(iso):
    return datetime.datetime.fromisoformat(iso)


def touch(rec, moment):
    """Player was seen doing something at `moment`; never moves the timer backwards."""
    moment = min(moment, NOW)
    if "since" not in rec or moment > when(rec["since"]):
        rec["since"] = moment.isoformat()


def stars(n):
    return f"{n} star" + ("" if n == 1 else "s")


def clip(text, limit=1000):
    if len(text) <= limit:
        return text
    return text[:limit - 10].rsplit("\n", 1)[0] + "\n..."


def short_list(names, n=8):
    if len(names) <= n:
        return ", ".join(names)
    return ", ".join(names[:n]) + f" +{len(names) - n} more"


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


def score_fields(war):
    out = []
    for side in (war["clan"], war["opponent"]):
        out.append({"name": side["name"],
                    "value": f"**{side.get('stars', 0)}** stars\n{side.get('destructionPercentage', 0):.1f}%",
                    "inline": True})
    return out


# ================================================================ war embeds
def header(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    return {
        "author": {"name": f"{us['name']}  vs  {them['name']}" + ("  \u2022  CWL" if is_cwl else ""),
                   "icon_url": us.get("badgeUrls", {}).get("small")},
        "thumbnail": {"url": them.get("badgeUrls", {}).get("large") or them.get("badgeUrls", {}).get("medium")},
    }


DIVIDER = {"url": "https://raw.githubusercontent.com/flight-form/grind-town-bot/main/divider.png"}


def f(name, value, inline=True):
    return {"name": name, "value": str(value), "inline": inline}


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def avg_th(side):
    ths = [m.get("townhallLevel", 0) for m in side.get("members", [])]
    return f"{sum(ths) / len(ths):.1f}" if ths else "?"


def triples_on(side):
    return sum(1 for m in side.get("members", [])
               if (m.get("bestOpponentAttack") or {}).get("stars") == 3)


def prep_embeds(war, is_cwl):
    us, them = war["clan"], war["opponent"]
    size = war.get("teamSize", len(us.get("members", [])))
    e = header(war, is_cwl)
    e.update({
        "title": "Preparation Day",
        "description": "Set your war base and scout the enemy.",
        "color": YELLOW,
        "fields": [
            f("Battle starts", rel(war["startTime"])),
            f("Matchup", f"{size} v {size}"),
            f("Attacks each", per_member(war)),
        ],
        "image": DIVIDER,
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
    margin_txt = "" if status == "Tied" else (f" by **{plural(margin, 'star')}**"
                                              if unit == "stars" else f" by **{margin:.1f}%**")
    color = GREEN if status == "Winning" else RED if status == "Losing" else YELLOW
    atks = all_attacks(us)
    trip = sum(1 for a in atks if a.get("stars") == 3)
    avg = sum(a.get("stars", 0) for a in atks) / len(atks) if atks else 0
    waiting = sum(1 for m in us.get("members", []) if per - len(m.get("attacks", []) or []) > 0)
    max_stars = size * 3

    e = header(war, is_cwl)
    e.update({
        "title": "Battle Day",
        "description": f"**{status}**{margin_txt}",
        "color": color,
        "fields": [
            f(us["name"], f"**{us.get('stars', 0)}** stars \u2022 {us.get('destructionPercentage', 0):.0f}%"),
            f(them["name"], f"**{them.get('stars', 0)}** stars \u2022 {them.get('destructionPercentage', 0):.0f}%"),
            f("Ends", rel(war["endTime"])),
            f("Attacks", f"{used} / {total}"),
            f("Triples", trip),
            f("Waiting on", plural(waiting, "member") if waiting else "Nobody"),
        ],
        "image": DIVIDER,
        "footer": footer("battle day"),
        "timestamp": NOW.isoformat(),
    })
    return [e]


def result_embeds(war, is_cwl, clan=None):
    us, them = war["clan"], war["opponent"]
    per = per_member(war)
    size = war.get("teamSize", len(us.get("members", [])))
    status, margin, unit = standing(war)
    title = {"Winning": "Victory!", "Losing": "Defeat", "Tied": "Draw"}[status]
    color = {"Winning": GREEN, "Losing": RED, "Tied": YELLOW}[status]
    members = us.get("members", [])

    atks = all_attacks(us)
    avg = sum(a.get("stars", 0) for a in atks) / len(atks) if atks else 0
    missed = sum(max(0, per - len(m.get("attacks", []) or [])) for m in members)
    rec = (f"{clan.get('warWins', 0)}-{clan.get('warLosses', 0)}-{clan.get('warTies', 0)}"
           if clan and not is_cwl else "CWL")
    e = header(war, is_cwl)
    e.update({
        "title": title,
        "description": f"**{us.get('stars', 0)} - {them.get('stars', 0)}**",
        "color": color,
        "fields": [
            f(us["name"], f"**{us.get('stars', 0)}** stars \u2022 {us.get('destructionPercentage', 0):.0f}%"),
            f(them["name"], f"**{them.get('stars', 0)}** stars \u2022 {them.get('destructionPercentage', 0):.0f}%"),
            f("Attacks used", f"{len(atks)} / {size * per}"),
            f("Triples", sum(1 for a in atks if a.get("stars") == 3)),
            f("Missed hits", missed),
            f("Record", rec),
        ],
        "image": DIVIDER,
        "footer": footer("final"),
        "timestamp": NOW.isoformat(),
    })
    return [e]


def war_embeds(war, is_cwl, clan=None):
    s = war["state"]
    if s == "preparation":
        return prep_embeds(war, is_cwl)
    if s == "inWar":
        return battle_embeds(war, is_cwl)
    return result_embeds(war, is_cwl, clan)


# ================================================================ jobs
def job_war(state, clan=None):
    war, is_cwl = find_war()
    ws = state.setdefault("war", {})
    if not war:
        print("Not in a war.")
        return
    key, stage = war_key(war), war["state"]
    same = ws.get("key") == key
    record_war(state, war, is_cwl)

    if same and ws.get("stage") == "warEnded" and stage == "warEnded":
        print("War finished, recap already posted.")
        return

    embeds = war_embeds(war, is_cwl, clan)
    files = []
    e = embeds[0]
    banner = vs_banner(war)
    if banner:                       # top box: title + matchup banner, bottom box: stats
        top = {"title": e.pop("title"), "description": e.pop("description", ""),
               "color": e["color"], "image": {"url": "attachment://vs.png"}}
        e.pop("author", None)
        e.pop("thumbnail", None)
        embeds = [top, e]
        files.append(("vs.png", banner))
    if stage in ("inWar", "warEnded"):
        e["image"] = {"url": "attachment://meter.png"}
        files.append(("meter.png", war_meter(war)))
    png = files or None
    if same and ws.get("stage") == stage and ws.get("msg_id") and not REPOST:
        try:
            edit(WAR_HOOK, ws["msg_id"], embeds, png)
            print(f"Updated {stage} card.")
        except urllib.error.HTTPError:
            ws["msg_id"] = None
    if REPOST or not (same and ws.get("stage") == stage and ws.get("msg_id")):
        new_id = send(WAR_HOOK, embeds, png=png)
        if ws.get("msg_id"):
            delete(WAR_HOOK, ws["msg_id"])
        if not same:                                  # brand-new war: reset reminders
            for rid in ws.get("reminder_ids", []):
                delete(WAR_HOOK, rid)
            ws["reminders"], ws["reminder_ids"] = [], []
        ws.update({"key": key, "stage": stage, "msg_id": new_id})
        print(f"Posted new {stage} card.")

    if stage == "warEnded":
        for rid in ws.get("reminder_ids", []):
            delete(WAR_HOOK, rid)
        ws["reminder_ids"] = []


def record_war(state, war, is_cwl):
    """Activity from attacks, and (once per finished war) the stats the lists use."""
    act = state.setdefault("activity", {})
    ended = war["state"] == "warEnded"
    for m in war["clan"].get("members", []):
        if m.get("attacks"):
            touch(act.setdefault(m["tag"], {}), ts(war["endTime"]) if ended else NOW)
    if not ended:
        return
    key, per = war_key(war), per_member(war)
    counted = state.setdefault("counted_wars", [])
    old_key = state.get("war", {}).get("counted")
    first_time = key not in counted and key != old_key
    # filled for the war that was already counted before these lists existed
    backfill = key == old_key and "star_wars" not in state
    if not (first_time or backfill):
        return
    hist = state.setdefault("war_attacks", {})
    best = state.setdefault("star_wars", {})
    for m in war["clan"].get("members", []):
        tag, atks = m["tag"], m.get("attacks", []) or []
        # CWL gives one attack per war, so it stays out of the two-war rules
        if not is_cwl:
            if atks:
                best[tag] = (best.get(tag, []) + [[len(atks), max(a.get("stars", 0) for a in atks)]])[-2:]
            if first_time:
                hist[tag] = (hist.get(tag, []) + [len(atks)])[-2:]
    state["last_skipped"] = [m["tag"] for m in war["clan"].get("members", []) if not m.get("attacks")]
    if first_time:
        state["counted_wars"] = (counted + [key])[-20:]


def job_cwl(state):
    """CWL rounds overlap, so finished rounds are collected separately from the live card."""
    group = coc(f"/clans/{q(CLAN_TAG)}/currentwar/leaguegroup")
    if not group or group.get("state") not in ("inWar", "ended"):
        return
    for rnd in group.get("rounds", []):
        for tag in rnd.get("warTags", []):
            if tag == "#0" or tag in state.get("counted_wars", []):
                continue
            w = coc(f"/clanwarleagues/wars/{q(tag)}")
            if not w or w.get("state") != "warEnded" or NOW - ts(w["endTime"]) > datetime.timedelta(days=3):
                continue
            if w["opponent"]["tag"] == CLAN_TAG:
                w["clan"], w["opponent"] = w["opponent"], w["clan"]
            if w["clan"]["tag"] != CLAN_TAG:
                continue
            w["attacksPerMember"], w["warTag"] = 1, tag
            record_war(state, w, True)


MIN_LEAGUE = 25


def league_rank(p):
    """League rank number (e.g. 25) from a player/member dict, or 0 if unranked."""
    import re
    lg = p.get("leagueTier") or p.get("league") or {}
    m = re.search(r"(\d+)\s*$", lg.get("name", ""))
    if m:
        return int(m.group(1))
    lid = lg.get("id")
    return lid - 105000000 if isinstance(lid, int) and lid >= 105000000 else 0


# hero level caps per Town Hall (from coc.py's game data)
HERO_CAPS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hero_caps.json")
RUSHED_BELOW = 60   # percent
MIN_WAR_STARS = 100  # for Town Hall 15 and up


def hero_pct(p):
    """Hero levels as a percent of what was maxed at the PREVIOUS Town Hall.
    None when it can't be judged."""
    th = str((p.get("townHallLevel") or 0) - 1)
    with open(HERO_CAPS_FILE) as fh:
        caps = json.load(fh)
    have = {h["name"]: h.get("level", 0) for h in p.get("heroes", []) if h.get("village") == "home"}
    need = {n: c[th] for n, c in caps.items() if th in c}
    if not need:
        return None
    return int(100 * sum(min(have.get(n, 0), c) for n, c in need.items()) / sum(need.values()))


def check_new_members(clan, joined_tags):
    """Tell leaders right away when someone joins rushed, with few war stars, or below the league requirement."""
    if not LEADER_HOOK or not joined_tags:
        return
    by_tag = {m["tag"]: m for m in clan.get("memberList", [])}
    low = []
    for t in joined_tags:
        p = coc(f"/players/{q(t)}") or by_tag.get(t, {})
        rank = league_rank(p) or league_rank(by_tag.get(t, {}))
        pct = hero_pct(p)
        rushed = pct is not None and pct < RUSHED_BELOW
        ws = p.get("warStars")
        green = ws is not None and p.get("townHallLevel", 0) >= 15 and ws < MIN_WAR_STARS
        if rank < MIN_LEAGUE or rushed or green:
            war = "war opt-in" if p.get("warPreference") == "in" else "war opt-out"
            low.append(f"**{esc(p.get('name', by_tag.get(t, {}).get('name', t)))}** \u2014 "
                       f"{'league ' + str(rank) if rank else 'unranked'}, TH{p.get('townHallLevel', '?')}, {war}"
                       + (f", rushed (heroes {pct}%)" if rushed else "")
                       + (f", only {ws} war stars" if green else ""))
    if low:
        emb, fl = styled("Check these new members", f"Rushed, few war stars, or below league {MIN_LEAGUE}.",
                         [f(plural(len(low), "member"), clip("\n".join(low)), False)], divider=False)
        send(LEADER_HOOK, emb, png=fl)
        print("Posted new member check.")


def job_members(state, clan):
    if not clan:
        return clan
    now_members = {m["tag"]: m["name"] for m in clan.get("memberList", [])}
    old = state.get("members")
    state["members"] = now_members
    if old is not None:
        check_new_members(clan, [t for t in now_members if t not in old])
    if old is None or not LOG_HOOK:
        return clan
    joined = [now_members[t] for t in now_members if t not in old]
    left = [old[t] for t in old if t not in now_members]
    lines = [f"**{esc(n)}** joined the clan" for n in joined] + \
            [f"**{esc(n)}** left the clan" for n in left]
    if lines:
        send(LOG_HOOK, [{"description": clip("\n".join(lines), 3500), "color": GREY,
                         "footer": footer(f"{len(now_members)}/50 members"),
                         "timestamp": NOW.isoformat()}])
        print("Posted member changes.")
    return clan


def sunday_window():
    """Sunday 12:00 UTC to Monday 05:00 UTC (the reset). Wide, because GitHub can go
    8 hours between runs."""
    return (NOW.weekday() == 6 and NOW.hour >= 12) or (NOW.weekday() == 0 and NOW.hour < 5)


def week_id():
    return (NOW - datetime.timedelta(days=1)).strftime("%G-W%V")


def job_donations(state, clan):
    if not clan or not sunday_window():
        return
    week = week_id()
    if state.get("dono_week") == week:
        return
    members = sorted(clan.get("memberList", []), key=lambda m: m.get("donations", 0), reverse=True)
    top = [m for m in members if m.get("donations", 0) > 0][:10]
    if not top:
        state["dono_week"] = week
        return
    total = sum(m.get("donations", 0) for m in members)
    last = state.get("dono_last_total") or 0
    lines = [f"{i + 1}. **{esc(m['name'])}** \u2014 {m['donations']:,}" for i, m in enumerate(top[:5])]
    fields = [f("Clan total", f"{total:,}"),
              f("Last week", f"{last:,}" if last else "-"),
              f("Donors", f"{sum(1 for m in members if m.get('donations', 0) > 0)} / {len(members)}"),
              f("Top donors", "\n".join(lines), False)]
    emb, fl = styled("Weekly Donations", "", fields,
                     meter=split_meter(total, max(total, last)) if last else None, foot="resets Monday")
    send(DONO_HOOK, emb, png=fl)
    state["dono_last_total"] = total
    state["dono_week"] = week
    print("Posted donation leaderboard.")


# ================================================================ raid weekend
def job_raid(state, clan=None):
    data = coc(f"/clans/{q(CLAN_TAG)}/capitalraidseasons?limit=1")
    season = (data or {}).get("items", [None])[0] if data and data.get("items") else None
    rs = state.setdefault("raid", {})
    if not season:
        return
    key, live = season["startTime"], season.get("state") == "ongoing"
    if rs.get("key") == key and rs.get("done"):
        return
    if not live and rs.get("key") != key:
        return                                   # an old raid we never tracked
    raiders = sorted(season.get("members", []) or [],
                     key=lambda m: m.get("capitalResourcesLooted", 0), reverse=True)
    lines = [f"{i + 1}. **{esc(m['name'])}** \u2014 {m.get('capitalResourcesLooted', 0):,}"
             for i, m in enumerate(raiders[:3])]
    raided = {m["tag"] for m in raiders}
    roster = state.get("members") or {}
    unused = [m.get("attackLimit", 5) + m.get("bonusAttackLimit", 0) - m.get("attacks", 0) for m in raiders]
    not_yet = [n for t, n in roster.items() if t not in raided]
    atk_total = season.get("totalAttacks", 0)
    loot = season.get("capitalTotalLoot", 0)
    fields = [
        f("Gold looted", f"{loot:,}"),
        f("Attacks", atk_total),
        f("Raiders", f"{len(raiders)} / {len(roster) or 50}"),
        f("Top raiders", clip("\n".join(lines) or "Nobody yet"), False),
    ]
    if live:
        fields.append(f("Ends", rel(season["endTime"])))
        fields.append(f("Not raided", plural(len(not_yet), "member") if not_yet else "Nobody"))
        title, desc, color = "Raid Weekend", "", YELLOW
    else:
        fields += [f("Medals", f"{season.get('offensiveReward', 0) + season.get('defensiveReward', 0):,}"),
                   f("Unused attacks", sum(unused))]
        title, desc, color = "Raid Weekend Results", "", GREEN
    max_atk = (len(roster) or 50) * 6
    embeds, png = styled(title, desc, fields,
                         meter=split_meter(atk_total, max_atk), foot="raid weekend")
    if rs.get("key") == key and rs.get("live") == live and rs.get("msg_id") and not REPOST:
        try:
            edit(WAR_HOOK, rs["msg_id"], embeds, png)
            print("Updated raid card.")
            return
        except urllib.error.HTTPError:
            pass
    new_id = send(WAR_HOOK, embeds, png=png)
    if rs.get("msg_id"):
        delete(WAR_HOOK, rs["msg_id"])
    if not live:
        sea = state.setdefault("season", {})
        sea["capital"] = sea.get("capital", 0) + loot
        sea["raids"] = sea.get("raids", 0) + 1
    rs.update(key=key, live=live, msg_id=new_id, done=not live)
    print("Posted raid card.")


# ================================================================ base library
def job_bases(state):
    """Read base links members post in #bases (needs BOT_TOKEN) and keep one
    'Base Library' message there, sorted by Town Hall."""
    import hashlib
    import re
    if not (BASES_HOOK and BOT_TOKEN):
        return
    channel = http(BASES_HOOK)["channel_id"]
    msgs = http(f"https://discord.com/api/v10/channels/{channel}/messages?limit=100",
                headers={"Authorization": f"Bot {BOT_TOKEN}"}) or []
    link_re = re.compile(r"https://link\.clashofclans\.com/\S*?action=OpenLayout&id=(TH|BH)(\d+)[^\s>)]*", re.I)
    by_th, seen = {}, set()
    for m in msgs:                                    # newest first
        if m.get("webhook_id"):
            continue
        who = (m.get("member") or {}).get("nick") or m["author"].get("global_name") or m["author"]["username"]
        for match in link_re.finditer(m.get("content", "")):
            url, kind, lvl = match.group(0), match.group(1).upper(), int(match.group(2))
            if url in seen or kind != "TH":
                continue
            seen.add(url)
            by_th.setdefault(lvl, []).append(f"[{who}'s base]({url})")
    fields = []
    for lvl in sorted(by_th, reverse=True):
        fields.append(f(f"Town Hall {lvl}", clip("\n".join(by_th[lvl][:6])), False))
    desc = ("Post a base link in this channel and it shows up here, sorted by Town Hall.\n"
            "In game: open a layout, tap Share, then Copy Link.")
    digest = hashlib.sha1(json.dumps(fields).encode()).hexdigest()
    bs = state.setdefault("bases", {})
    if bs.get("digest") == digest and bs.get("msg_id") and not REPOST:
        return
    emb, fl = styled("Base Library", desc, fields[:25] or [f("No bases yet", "Be the first to post one!", False)],
                     foot=f"{len(seen)} bases")
    if bs.get("msg_id") and not REPOST:
        try:
            edit(BASES_HOOK, bs["msg_id"], emb, fl)
            bs["digest"] = digest
            print("Updated base library.")
            return
        except urllib.error.HTTPError:
            pass
    new_id = send(BASES_HOOK, emb, png=fl)
    if bs.get("msg_id"):
        delete(BASES_HOOK, bs["msg_id"])
    bs.update(msg_id=new_id, digest=digest)
    print("Posted base library.")


# ================================================================ season recap
def job_season(state, clan):
    """Monthly recap, posted Sunday night before the season reset (last Monday of the
    month, 05:00 UTC). Tracks war record changes and raid gold across the month."""
    if not clan:
        return
    sea = state.setdefault("season", {})
    rec = (clan.get("warWins", 0), clan.get("warLosses", 0), clan.get("warTies", 0))
    if "wins" not in sea:                                    # start tracking
        sea.update(wins=rec[0], losses=rec[1], ties=rec[2], since=NOW.strftime("%b %d"),
                   capital=sea.get("capital", 0), raids=sea.get("raids", 0))
        return
    reset = NOW + datetime.timedelta(days=1 if NOW.weekday() == 6 else 0)   # that Monday
    last_monday = (reset + datetime.timedelta(days=7)).month != reset.month
    month_id = reset.strftime("%Y-%m")
    if not (sunday_window() and last_monday) or state.get("season_posted") == month_id:
        return
    w, l, t = rec[0] - sea["wins"], rec[1] - sea["losses"], rec[2] - sea["ties"]
    members = clan.get("memberList", [])
    donos = sum(m.get("donations", 0) for m in members)
    top = max(members, key=lambda m: m.get("donations", 0)) if members else None
    month = (NOW - datetime.timedelta(days=1)).strftime("%B")
    emb, fl = styled(f"{month} Season Recap", f"Tracked since {sea['since']}" if sea.get("partial", True) and sea.get("since") else "", [
        f("War record", f"{w}-{l}-{t}"),
        f("Win streak", clan.get("warWinStreak", 0)),
        f("Clan level", clan.get("clanLevel", "?")),
        f("Donations", f"{donos:,}"),
        f("Top donor", top["name"] if top and top.get("donations") else "-"),
        f("Members", f"{len(members)} / 50"),
        f("Capital gold", f"{sea.get('capital', 0):,}"),
        f("Raid weekends", sea.get("raids", 0)),
    ], meter=split_meter(w, w + l + t) if (w + l + t) else None, foot="season recap")
    send(WAR_HOOK, emb, png=fl)
    state["season_posted"] = month_id
    state["season"] = {"wins": rec[0], "losses": rec[1], "ties": rec[2], "capital": 0, "raids": 0,
                       "since": NOW.strftime("%b %d"), "partial": False}
    print("Posted season recap.")


# ================================================================ clan news
def job_news(state, clan):
    """Shout-outs: TH upgrades, clan level, war league, win streak milestones."""
    if not clan:
        return
    snap = {"level": clan.get("clanLevel"), "league": (clan.get("warLeague") or {}).get("name"),
            "streak": clan.get("warWinStreak", 0),
            "th": {m["tag"]: m.get("townHallLevel") for m in clan.get("memberList", [])}}
    old = state.get("news")
    state["news"] = snap
    if not old:
        return
    lines = []
    for m in clan.get("memberList", []):
        was, now = old["th"].get(m["tag"]), m.get("townHallLevel")
        if was and now and now > was:
            lines.append(f"**{esc(m['name'])}** upgraded to Town Hall {now}")
    if snap["level"] and old.get("level") and snap["level"] > old["level"]:
        lines.append(f"The clan hit **level {snap['level']}**")
    if snap["league"] and old.get("league") and snap["league"] != old["league"]:
        lines.append(f"New war league: **{snap['league']}**")
    if snap["streak"] > old.get("streak", 0) and snap["streak"] % 5 == 0:
        lines.append(f"**{snap['streak']} war wins in a row**")
    if lines:
        emb, fl = styled("Clan News", "\n".join(lines), [])
        msg = send(WAR_HOOK, emb, png=fl)
        state.setdefault("news_msgs", []).append([msg, NOW.isoformat()])
        print("Posted clan news.")


NEWS_DAYS = 7   # clan news posts are deleted after this long


def job_news_cleanup(state):
    """Take down clan news posts once they're a week old."""
    keep = []
    for msg, posted in state.get("news_msgs", []):
        if NOW - when(posted) < datetime.timedelta(days=NEWS_DAYS):
            keep.append([msg, posted])
            continue
        try:
            http(f"{WAR_HOOK}/messages/{msg}", "DELETE")
            print("Deleted old clan news.")
        except urllib.error.HTTPError as e:
            if e.code != 404:                 # 404 = someone already deleted it
                keep.append([msg, posted])    # try again next run
        except Exception:
            keep.append([msg, posted])
    state["news_msgs"] = keep


# ================================================================ leader report
# achievements that only go up when the player actually does something
ACTIVE_ACHIEVEMENTS = {
    "Gold Grab", "Elixir Escapade", "Heroic Heist", "Friend in Need", "Conqueror", "War Hero",
    "Games Champion", "Aggressive Capitalism", "Most Valuable Clanmate", "Nice and Tidy",
    "Sharing is caring", "Siege Sharer", "Well Seasoned", "Un-Build It", "War League Legend",
    "Superb Work", "Counterspell", "Monolith Masher", "Ungrateful Child",
}


def activity_sig(p, member):
    """Numbers that only rise when the player does something. Drops are season resets."""
    ach = sum(a.get("value", 0) for a in p.get("achievements", []) if a.get("name") in ACTIVE_ACHIEVEMENTS)
    return [ach, p.get("attackWins", 0), p.get("expLevel", 0), member.get("builderBaseTrophies", 0),
            member.get("donations", 0), member.get("donationsReceived", 0),
            p.get("clanCapitalContributions", 0), p.get("townHallLevel", 0),
            p.get("builderHallLevel", 0)]


def job_activity(state, clan):
    """Track who is actually playing, then keep one short leader card: who to kick,
    and who to leave out of the next war."""
    if not clan:
        return
    act = state.setdefault("activity", {})
    members = {m["tag"]: m for m in clan.get("memberList", [])}
    for t, m in members.items():
        rec = act.setdefault(t, {})
        try:
            p = coc(f"/players/{q(t)}")
        except Exception as e:
            print(f"Player lookup skipped: {e}")
            p = None
        rec["name"], rec["role"] = m["name"], m.get("role", "member")
        rec.setdefault("since", NOW.isoformat())
        if not p:
            continue
        sig, old = activity_sig(p, m), rec.get("sig")
        # a change of signal starts a fresh baseline but keeps the timer
        if rec.get("v") == 4 and old:
            if any(n > o for n, o in zip(sig, old)) or p.get("warPreference") != rec.get("pref"):
                touch(rec, NOW)
        rec.update(sig=sig, v=4, pref=p.get("warPreference"), heroes=hero_pct(p), warstars=p.get("warStars"))

    # raid weekend attacks prove they played that weekend
    raid = coc(f"/clans/{q(CLAN_TAG)}/capitalraidseasons?limit=1")
    for season in (raid or {}).get("items", [])[:1]:
        for m in season.get("members", []) or []:
            if m.get("attacks") and m["tag"] in act:
                touch(act[m["tag"]], ts(season["startTime"]))

    for store in (act, state.get("war_attacks", {}), state.get("star_wars", {}), state.get("missed", {})):
        for t in list(store):
            if t not in members:              # left or was kicked
                del store[t]
    post_leader_list(state, members)


def post_leader_list(state, members):
    if not LEADER_HOOK:
        return

    def kickable(t):                          # leader and co-leaders are exempt
        return t in members and members[t].get("role", "member") in ("member", "admin")

    reasons, weight = {}, {}
    for t, rec in state.get("activity", {}).items():
        days = int((NOW - when(rec["since"])).total_seconds() // 86400)
        if days >= 7 and kickable(t):
            reasons.setdefault(t, []).append(f"inactive {days} days")
            weight[t] = 1000 + days
    for t, h in state.get("war_attacks", {}).items():
        if len(h) == 2 and sum(h) <= 1 and kickable(t):
            reasons.setdefault(t, []).append(f"{plural(sum(h), 'attack')} in last 2 wars")
            weight[t] = weight.get(t, 0) + 100 - sum(h)
    for t, h in state.get("star_wars", {}).items():
        # "consistently 1 starring": no attack above 1 star across two wars
        if len(h) == 2 and sum(n for n, _ in h) >= 2 and max(b for _, b in h) <= 1 and kickable(t):
            reasons.setdefault(t, []).append("1 star or less on every attack, 2 wars")
            weight[t] = weight.get(t, 0) + 50

    name = lambda t: members[t]["name"].lower()
    kick = [f"**{esc(members[t]['name'])}** \u2014 {', '.join(reasons[t])}"
            for t in sorted(reasons, key=lambda t: (-weight[t], name(t)))]
    bench = [esc(members[t]["name"]) for t in sorted(
        (t for t in state.get("last_skipped", []) if t in members and t not in reasons), key=name)]

    fields = [f("Leave out of next war", clip("\n".join(bench)), False)] if bench else []
    desc = clip("\n".join(kick), 3500) if kick else "Nobody to kick today."
    embeds, fl = styled("Kick List", desc, fields, divider=False)

    digest = hashlib.sha1(json.dumps([desc, fields]).encode()).hexdigest()
    last = state.get("report_at")
    due = (not last or (NOW - when(last)).total_seconds() > 20 * 3600
           or os.environ.get("FORCE_REPORT") == "true")
    old_id = state.get("report_msg")
    if not due:                               # same day: quietly keep it correct
        if old_id and digest != state.get("report_digest"):
            try:
                edit(LEADER_HOOK, old_id, embeds, fl)
                state["report_digest"] = digest
                print("Updated kick list.")
            except urllib.error.HTTPError:
                pass
        return
    state["report_msg"] = send(LEADER_HOOK, embeds, png=fl)
    if old_id:
        delete(LEADER_HOOK, old_id)
    state.update(report_at=NOW.isoformat(), report_digest=digest)
    print("Posted kick list.")


# ================================================================ avatar
AVATAR_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo_white.png")
AVATAR_VERSION = "white-1"
REPOST = False   # set in main(): repost cards once so they pick up a new avatar


def job_avatar(state):
    """Give every webhook the white-background logo (once per webhook)."""
    import base64
    done = state.setdefault("avatars", {})
    hooks = {n: os.environ.get(n, "").strip() for n in
             ("WAR_WEBHOOK", "RULES_WEBHOOK", "LOG_WEBHOOK", "DONO_WEBHOOK", "LEADER_WEBHOOK", "BASES_WEBHOOK")}
    img = None
    for name, url in hooks.items():
        if not url or done.get(name) == AVATAR_VERSION:
            continue
        if img is None:
            img = "data:image/png;base64," + base64.b64encode(open(AVATAR_FILE, "rb").read()).decode()
        http(url, "PATCH", {"avatar": img})
        done[name] = AVATAR_VERSION
        print(f"Set avatar on {name}.")


# ================================================================ main
def main():
    try:
        state = json.load(open(STATE_FILE))
    except Exception:
        state = {}
    state.pop("week_stars", None)
    state.pop("mvp_week", None)
    if "msg_id" in state and "war" not in state:          # migrate v1 state
        state = {"war": {"key": state.get("war_id"), "stage": state.get("stage"),
                         "msg_id": state.get("msg_id")}}

    global REPOST
    REPOST = state.get("repost") != AVATAR_VERSION
    state["repost"] = AVATAR_VERSION
    clan = coc(f"/clans/{q(CLAN_TAG)}")
    for job in (lambda: job_war(state, clan), lambda: job_cwl(state), lambda: job_members(state, clan),
                lambda: job_donations(state, clan), lambda: job_raid(state, clan),
                lambda: job_activity(state, clan), lambda: job_news(state, clan),
                lambda: job_news_cleanup(state), lambda: job_season(state, clan), lambda: job_bases(state),
                lambda: job_avatar(state)):
        try:                                   # one broken feature never stops the others
            job()
        except Exception as e:
            print(f"Job failed: {e!r}")

    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
