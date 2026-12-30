"""Repeat rules for scheduled posts: {"unit": "hours" | "days" | "weeks", "n": int}  (stored in scheduled_posts.repeat_rule)."""
import json, re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import config

LIMITS = {"seconds": 90 * 86400, "hours": 720, "days": 90, "weeks": 12}
MIN_SECONDS = 10                 # shortest allowed custom interval (Telegram allows ~20 posts/min per channel)
MAX_SECONDS = 90 * 86400
UNIT_SECONDS = {"seconds": 1, "hours": 3600, "days": 86400, "weeks": 604800}


def make(unit, n):
    return {"unit": unit, "n": int(n)}


def from_seconds(total):
    """Custom interval (hours + minutes + seconds from the Mini App) -> rule. Raises ValueError(message)."""
    total = int(total)
    if total < MIN_SECONDS:
        raise ValueError(f"The shortest repeat interval is {MIN_SECONDS} seconds.")
    if total > MAX_SECONDS:
        raise ValueError("The longest repeat interval is 90 days.")
    return make("hours", total // 3600) if total % 3600 == 0 else make("seconds", total)


def seconds(rep):
    rep = norm(rep)
    return rep["n"] * UNIT_SECONDS[rep["unit"]] if rep else 0


def _hms(total):
    h, rem = divmod(total, 3600); m, s = divmod(rem, 60)
    return " ".join(x for x in (f"{h}h" if h else "", f"{m}m" if m else "", f"{s}s" if s else "") if x)


def norm(rep):
    """Valid repeat rule dict or None. Also accepts a JSON string (some DB drivers return jsonb as text)."""
    if isinstance(rep, str):
        try: rep = json.loads(rep)
        except ValueError: return None
    if not isinstance(rep, dict): return None
    try: unit, n = rep.get("unit"), int(rep.get("n"))
    except (TypeError, ValueError): return None
    if unit not in LIMITS or n < 1: return None
    return {"unit": unit, "n": n}


def label(rep):
    rep = norm(rep)
    if not rep: return "Off"
    u, n = rep.get("unit"), int(rep.get("n", 1))
    if u == "seconds": return f"Every {_hms(n)}"
    if u == "hours": return "Every hour" if n == 1 else f"Every {n} hours"
    if u == "days": return "Daily" if n == 1 else f"Every {n} days"
    if u == "weeks": return "Weekly" if n == 1 else f"Every {n} weeks"
    return "Off"


def parse(text):
    """'6' / '6h' -> hours, '2d' -> days, '1w' -> weeks, '30m' -> minutes, '45s' -> seconds. Raises ValueError(message)."""
    m = re.fullmatch(r"\s*(\d{1,7})\s*([hdwms]?)\s*", (text or "").lower())
    if not m:
        raise ValueError("Send a number like <code>4</code> (hours), <code>30m</code> (minutes), <code>45s</code> (seconds), "
                         "<code>2d</code> (days) or <code>1w</code> (weeks).")
    n = int(m.group(1))
    if m.group(2) in ("m", "s"):
        return from_seconds(n * (60 if m.group(2) == "m" else 1))
    unit = {"": "hours", "h": "hours", "d": "days", "w": "weeks"}[m.group(2)]
    if not 1 <= n <= LIMITS[unit]:
        raise ValueError(f"Allowed range for {unit}: 1 to {LIMITS[unit]}.")
    return make(unit, n)


def next_run(run_at, rep, now=None):
    """First occurrence after `now` (missed runs, e.g. while the bot was offline, are skipped). Returns aware UTC datetime."""
    now = now or datetime.now(timezone.utc)
    n, unit = int(rep["n"]), rep["unit"]
    step = {"seconds": timedelta(seconds=n), "hours": timedelta(hours=n), "days": timedelta(days=n), "weeks": timedelta(weeks=n)}[unit]
    # hours = real elapsed time (UTC); days/weeks keep the same wall-clock time in the bot's timezone
    cur = run_at.astimezone(timezone.utc) if unit in ("hours", "seconds") else run_at.astimezone(ZoneInfo(config.TZ))
    nxt = cur + step
    if nxt <= now:                               # skip missed runs in one jump
        nxt += step * ((now - nxt) // step + 1)
    return nxt.astimezone(timezone.utc)
