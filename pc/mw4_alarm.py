#!/usr/bin/env python3
"""Hourly stale alarm (Q7): read the site's heartbeat (status.json on the status branch) and, when it is unreadable, lists
failed sources, or the last check is more than 7 h old, post to #alerts through the existing tg_route.py. It also
compares the heartbeat's data_hash with the live site's and main's status.json: a copy that stays different for 2 h
means the deploy or the data pull request failed (the heartbeat alone cannot tell).

  mw4_alarm.py [--status-file PATH] [--state PATH] [--force] [--dry-run]

De-dupe: post when the state turns bad, again at most every 12 h while it stays bad, and once when it is back to normal.
--force posts a "TEST:" message whatever the state and never touches the alarm state (the proof that an alert arrives).
No credential is read here: the route script holds the bot token."""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mw4_common as C  # noqa: E402

TG_ROUTE = "/home/santo/.hermes/scripts/tg_route.py"
REPEAT_HOURS = 12
STALE_HOURS = 7   # two missed 3-hour cycles; the mw4-kick timer restarts a skipped run within ~4.5 h, so 7 h means that failed too
DRIFT_HOURS = 2   # the heartbeat is written minutes before the deploy and the data pull request: a copy that still differs after 2 h never got them
# The heartbeat only says "the refresher ran". The copies people actually use must carry the same data (job mw4-refresh-unstick:
# 11-19 -> 11-27 the refresh worked, nothing deployed, the live site stayed on 11-19 data and this alarm stayed quiet).
SITE_COPIES = {"live site": "https://miguels8.github.io/mw4-loadouts/data/status.json",
               "main": "https://raw.githubusercontent.com/miguels8/mw4-loadouts/main/site/data/status.json"}


def assess(status, now):
    """(bad, reason). Bad: unreadable record, failed sources, or the last check over 7 h ago."""
    if not status or not isinstance(status, dict):
        return True, "the site's check record could not be read"
    stamp = status.get("checked_at") or status.get("checked")
    h = C.hours_between(stamp, now)
    if h is None:
        return True, "the site's check record has no readable time"
    if status.get("failed"):
        return True, "the last refresh could not read: " + ", ".join(status["failed"])
    if h > STALE_HOURS:
        return True, f"data is {round(h)} h old (over {STALE_HOURS} h)"
    return False, None


def assess_sites(status, copies, now, drift):
    """(bad, reason, drift) for the data copies. copies: name -> that copy's status.json (None = unreadable); drift: name ->
    when it first differed from the heartbeat's data_hash. Bad when a copy has differed (or been unreadable) for DRIFT_HOURS."""
    want = (status or {}).get("data_hash")
    if not want:
        return False, None, {}
    out, why = {}, []
    for name, doc in copies.items():
        if isinstance(doc, dict) and doc.get("data_hash") == want:
            continue
        since = (drift or {}).get(name)
        since = since if C.parse_ts(since) else now
        out[name] = since
        hours = C.hours_between(since, now)
        if hours >= DRIFT_HOURS:
            if isinstance(doc, dict):
                shown = doc.get("checked_at") or doc.get("checked") or "an unknown time"
                why.append(f"the {name} still shows data checked {shown}, not the latest refresh (stuck {round(hours)} h: "
                           "the deploy or the data pull request did not happen)")
            else:
                why.append(f"the {name}'s check record could not be read for {round(hours)} h")
    return bool(why), "; ".join(why) or None, out


def decide(state, bad, reason, now, last_check_text, banner=True):
    """(post, text, new_state) from the previous alarm state. banner: the app's red banner shows this problem too."""
    state = dict(state or {})
    if bad:
        since = C.hours_between(state.get("last_post"), now)
        post = (not state.get("bad")) or since is None or since >= REPEAT_HOURS
        text = f"MW4 Loadouts: {reason} (last check {last_check_text})." + (" Site shows a red banner." if banner else "")
        return post, text, {**state, "bad": True, "reason": reason}
    if state.get("bad"):
        return True, "MW4 Loadouts: back to normal, data is fresh again.", {**state, "bad": False, "reason": None}
    return False, None, {**state, "bad": False}


def after_post(state, now):
    return {**state, "last_post": now}


def _run(cmd, text):
    return subprocess.run(cmd, check=False, timeout=60).returncode


def main(argv=None, now=None, fetch=None, run=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--status-file")
    ap.add_argument("--state", default=os.path.join(C.STATE_DIR, "alarm.json"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    now = now or C.utc_now()
    run = run or _run
    if a.status_file:
        status = C.read_json(a.status_file, None)
    else:
        status = (fetch or C.fetch_status)(C.STATUS_URL)
    status = status if isinstance(status, dict) else None
    bad, reason = assess(status, now)
    last = (status or {}).get("checked_at") or (status or {}).get("checked") or "unknown"
    drift, banner = None, True   # the copy-drift timers run whenever the heartbeat has a hash, so a failed source cannot hide a stale copy
    if not a.force and not a.status_file:
        get = fetch or C.fetch_status
        drift = C.read_json(a.state, {}).get("drift") or {}
        site_bad, site_reason, new_drift = assess_sites(status, {n: get(u) for n, u in SITE_COPIES.items()}, now, drift)
        drift = new_drift if (status or {}).get("data_hash") else drift   # an unreadable heartbeat keeps the timers running
        banner = not (site_bad and not bad)   # the app's red banner shows the heartbeat's problems, not a deploy gap
        if site_bad:
            bad, reason = True, "; ".join(x for x in (reason, site_reason) if x)
    if a.force:
        text = "TEST: " + f"MW4 Loadouts: {reason or 'forced alarm test, data is fine'} (last check {last}). Site shows a red banner."
        print(text)
        if a.dry_run:
            return 0
        return run(["python3", TG_ROUTE, "alerts", text], text)
    state = C.read_json(a.state, {})
    post, text, new_state = decide(state, bad, reason, now, last, banner=banner)
    if drift is not None:
        new_state = {**new_state, "drift": drift}
    print(text if post else f"no post (bad={bad}, reason={reason})")
    if not post:
        if new_state != state and not a.dry_run:
            C.write_json(a.state, new_state)
        return 0
    if a.dry_run:
        return 0
    code = run(["python3", TG_ROUTE, "alerts", text], text)
    if code == 0:
        C.write_json(a.state, after_post(new_state, now))
    return code


if __name__ == "__main__":
    sys.exit(main())
