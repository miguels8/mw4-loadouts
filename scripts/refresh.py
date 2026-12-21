#!/usr/bin/env python3
"""Daily data refresher for MW4 Loadouts. No AI, Python stdlib and curl.

  refresh.py [--data-dir data] [--offline DIR] [--today YYYY-MM-DD] [--only slug ...]

Refresh from Infil and MW4 Intel. CODMunity adds optional builds and attachment data.
Keep last verified contributions on outages. An incomplete refresh exits nonzero.
--offline DIR reads DIR/codmunity-<slug>.html and DIR/infil-<slug>.html instead of the network (tests, replays)."""
import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import calc as C  # noqa: E402
import mw4_parse as P  # noqa: E402
import variants as V  # noqa: E402

CODMUNITY = "https://codmunity.gg/weapon/mw4/{slug}"
INFIL = "https://infil.app/loadouts/{slug}/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36"
NO_BIG_SCOPE = V.NO_BIG_SCOPE
SHARE_SLOTS = {"Muzzle", "Underbarrel", "Laser", "Optic", "Rear Grip"}
GAP = 5   # a stand-in must open at least this many weapon levels before the part it covers


def part(slot, name, level, stand_in=None):
    return {"slot": slot, "name": name, "level": level, "stand_in": stand_in}


# the standing rules live in variants.py (shared by the old main/close/early builds and every variant)
apply_pick = V.apply_pick
_best_dot = V.best_dot
_apply_scope_rule = V.apply_scope_rule


def _stand_ins(parts, cand_all, old_alt, table, trust_old=False):
    """Attach a stand-in to each locked-able part: lowest unlock level that opens GAP levels early, never an optic."""
    def table_level(slot, name):
        e = table.get(name)
        return e[1] if e and e[0] == slot else None

    slots = {p[0] for p in parts}
    used_names = {p[1] for p in parts}
    used_alt_slots, out = set(), []
    for slot, name, level in parts:
        alt = None
        if level is not None and slot != "Optic":
            same = sorted((cl, cn) for (cs, cn), cl in cand_all.items()
                          if cs == slot and cl <= level - GAP and cn not in used_names)
            oa, oa_ok = old_alt.get(name.lower()), None
            if oa and oa["name"] not in used_names:
                tl = oa["level"] if trust_old else table_level(oa["slot"], oa["name"])
                if tl is not None and tl <= level - GAP and oa["slot"] != "Optic":
                    oa_ok = (oa["slot"], oa["name"], tl)
            cross = sorted((cl, cs, cn) for (cs, cn), cl in cand_all.items()
                           if cs != slot and cs not in slots and cs not in used_alt_slots
                           and cl <= level - GAP and cn not in used_names)
            if same:
                alt = (slot, same[0][1], same[0][0])
            elif oa_ok and oa_ok[0] == slot:
                alt = oa_ok
            elif cross:
                alt = (cross[0][1], cross[0][2], cross[0][0])
            elif oa_ok and oa_ok[0] not in slots and oa_ok[0] not in used_alt_slots:
                alt = oa_ok
            if alt:
                used_names.add(alt[1])
                if alt[0] != slot:
                    used_alt_slots.add(alt[0])
        out.append(part(slot, name, level, {"slot": alt[0], "name": alt[1], "level": alt[2]} if alt else None))
    return out


def _convert(reg, b, kind, url, cand_all, prev, table, optics, use, trust_old=False):
    parts, notes = _apply_scope_rule(reg, b["parts"], table, optics, use)
    if kind == "main" and reg.get("pick"):
        pk = reg["pick"]
        e = table.get(pk["name"])
        parts, n2 = apply_pick(parts, pk, e[1] if e and e[0] == pk["slot"] else None)
        notes += n2
    if b.get("levels_missing"):
        notes.append("The source page shows no unlock levels today: levels come from its attachment table or the "
                     "last check; a part with no known level says so")
    else:
        for p in b["parts"]:
            if p[2] is None:
                notes.append(f"{p[1]} is an event reward (no unlock level published)")
    return {"label": b["name"], "date": b["date"], "url": url,
            "parts": _stand_ins(parts, cand_all, _old_stand_ins(prev, kind), table, trust_old),
            "apex_on": bool(b["apex"]) and len(b["parts"]) >= 5, "notes": notes}


def _early(reg, infil, table, optics, use, url):
    e = infil["early"]
    named = []
    for sl, n, lv in e["parts"]:
        cn, tl = V.canon(table, sl, n)
        named.append([sl, cn, lv])
    parts, notes = _apply_scope_rule(reg, named, table, optics, use)
    return {"label": "Early game", "date": infil["checked"], "url": url, "complete_level": e["complete_level"],
            "parts": [part(*p) for p in parts], "apex_on": False, "notes": notes}


def _build_ok(b):
    """A source build is usable when it has at least 4 parts and no slot twice (a page bleed shows as a repeat)."""
    slots = [p[0] for p in b["parts"]]
    return len(slots) >= 4 and len(set(slots)) == len(slots)


def _fill_levels(c, prev):
    """Pages that stop showing "· Level N": take the level from the page's own attachment table, else from the
    last check of the same part. Never a guess: no source for it means the level stays None (level not published)."""
    c = copy.deepcopy(c)
    old = {}
    for b in ((prev or {}).get("builds") or {}).values():
        for p in (b or {}).get("parts", []):
            if p.get("level") is not None:
                old[(p["slot"], p["name"].lower())] = p["level"]
    for b in c["builds"]:
        if not b.get("levels_missing"):
            continue
        for p in b["parts"]:
            if p[2] is None:
                e = c["table"].get(p[1])
                p[2] = e[1] if e and e[0] == p[0] else old.get((p[0], p[1].lower()))
    return c


def _old_stand_ins(old_gun, kind):
    """Previous stand-ins by part name: this build's own first, other builds of the gun only as a fallback."""
    builds = (old_gun or {}).get("builds", {})
    out = {}
    for key in [kind] + [k for k in builds if k != kind]:
        for p in (builds.get(key) or {}).get("parts", []):
            if p.get("stand_in"):
                out.setdefault(p["name"].lower(), p["stand_in"])
    return out


def _previous_table(prev):
    """Reconstruct known slot/name levels when the attachment table is unavailable."""
    table = dict(prev.get("table", {}))

    def remember(slot, name, level):
        if level is not None and (name not in table or table[name][1] is None):
            table[name] = [slot, level]

    for slot, entries in prev.get("cands", {}).items():
        for entry in entries:
            remember(slot, entry["name"], entry.get("level"))
    for build in [*prev.get("variants", []), *prev.get("builds", {}).values()]:
        for part in (build or {}).get("parts", []):
            remember(part["slot"], part["name"], part.get("level"))
    return table


def _source_key(b):
    # CODMunity publishes multiple named builds at one URL. Intel has a URL per build.
    return b["site"], b["url"], b["name"] if b["site"] == "CODMunity" else None


def _patch_floor(c, pg, prev):
    latest = V.gun_patch_date(c.get("patch_dates"), P.infil_balance_dates(pg.get("infil") or {}))
    return max(latest or "", (prev or {}).get("patch_date") or "") or None


def _source_variants(reg, pg, c, table, optics, use, ctx, prev):
    """Reconcile contributions before applying the patch cutoff and clustering variants."""
    missing = {site for key, site in (("mw4intel_failed", "MW4 Intel"), ("dexerto_failed", "Dexerto"),
                                      ("codmunity_failed", "CODMunity"), ("infil_failed", "Infil")) if pg.get(key)}
    failed_urls = pg.get("failed_loadouts", set())

    def unavailable(b):
        return b["site"] in missing or b["url"] in failed_urls

    # A description outage must not suppress a verified Intel loadout update.
    weapon = pg.get("mw4intel_weapon") or prev.get("intel_weapon")
    page = {**pg, "codmunity": c, "mw4intel_weapon": weapon}
    patch = _patch_floor(c, pg, prev)
    prior = {_source_key(b): b for b in prev.get("source_builds", [])}
    records = {key: b for key, b in prior.items() if unavailable(b)}
    for b in V.collect(reg, page, table, ctx["bf"], ctx["modes"]):
        key = _source_key(b)
        old = prior.get(key)
        if old:
            for field in ("date", "text", "site_kit"):
                if not b.get(field):
                    b[field] = old.get(field)
            for part in b["parts"]:
                prior_part = next((p for p in old["parts"] if p[0] == part[0]
                                   and _norm(p[1]) == _norm(part[1])), None)
                if prior_part:
                    # A missing canonical table must not change the variant ID.
                    if not c["table"] or part[2] is None:
                        part[1] = prior_part[1]
                    if part[2] is None:
                        part[2] = prior_part[2]
        records[key] = b

    raw = [V.apply_rules(reg, records[k], table, optics, use) for k in sorted(records)]
    kept, dropped = V.drop_stale(raw, patch)
    variants = V.merge(reg["slug"], kept)
    # Older files have only merged variants. Never invent a failed member's parts
    # from the representative. Hold the ambiguous cluster until it can be rebuilt.
    if missing or failed_urls:
        for old in prev.get("variants", []):
            sources = old.get("sources", [])
            if sources and not any(unavailable(src) and _source_key(src) not in records for src in sources):
                continue
            if patch and (old.get("date") or "") < patch:
                continue
            keys = {_source_key(src) for src in sources}
            variants = [v for v in variants if v["id"] != old["id"]
                        and not any(_source_key(src) in keys for src in v["sources"])]
            variants.append(old)
    stale = set(missing)
    if failed_urls or pg.get("weapon_failed"):
        stale.add("MW4 Intel")
    return {"variants": variants, "patch_date": patch, "kept": kept, "dropped": dropped,
            "source_builds": [records[k] for k in sorted(records)], "intel_weapon": weapon,
            "stale_sources": sorted(stale)}


def _gun_extras(reg, pg, c, table, optics, use, ctx, prev, builds, listed0, gates):
    """Variants, published builds, candidate parts and the Q4 gate for one gun (schema 2)."""
    slug = reg["slug"]
    res = _source_variants(reg, pg, c, table, optics, use, ctx, prev or {})
    published = []
    e = builds.get("early")
    if e:
        published.append({"site": "Infil", "label": e["label"], "complete_level": e.get("complete_level"),
                          "date": e["date"], "url": e["url"],
                          "parts": [{"slot": p["slot"], "name": p["name"], "level": p["level"]} for p in e["parts"]]})
    reuse_gate = not c["table"] and prev and "calc_gate" in prev
    if reuse_gate:
        # No current stats to score. Keep the previous candidates and their gate together.
        cands = copy.deepcopy(prev.get("cands", {}))
        gate = prev["calc_gate"]
    else:
        stats = c.get("stats") or {}
        rows = {n: {"slot": en[0], "level": en[1], "stats": stats.get(n, {})} for n, en in table.items()}
        rules = {"optics": optics, "iron_sights": bool(reg.get("iron_sights"))}
        gate = C.gun_gate(rows, ctx["weights"], [[p[0], p[1]] for p in listed0["parts"]], listed0["name"], reg["type"], rules)
        gates[slug] = gate
        cands = C.cands(rows, ctx["weights"], gate["pass"])
    used = {}
    for b in res["kept"]:
        for sl, n, lv in b["parts"]:
            u = used.setdefault((sl, n), {"n": 0, "types": [], "level": lv})
            u["n"] += 1
            if b["type"] not in u["types"]:
                u["types"].append(b["type"])
    for pub in published:
        for p in pub["parts"]:
            u = used.setdefault((p["slot"], p["name"]), {"n": 0, "types": [], "level": p["level"]})
            u["n"] += 1
            if pub["label"] not in u["types"]:
                u["types"].append(pub["label"])
    for (sl, n), u in used.items():
        lst = cands.setdefault(sl, [])
        ent = next((x for x in lst if x["name"] == n), None)
        if ent is None:
            ent = {"name": n, "level": u["level"]}
            lst.append(ent)
        elif reuse_gate:
            continue
        ent["used"] = u["n"]
        ent["types"] = u["types"]
    del res["kept"]
    return {**res, "published": published, "cands": cands,
            "calc_gate": {k: gate[k] for k in ("pass", "matched", "of", "profile", "reason")}}


def build_data(registry, pages, old, today, ctx=None):
    """Pure core. registry: list of gun facts; pages: slug -> {codmunity, infil, ...} | None; old: previous weapons.json;
    ctx (optional): {bf, modes, weights} turns on schema 2 (variants, patch dates, calc gate).
    Returns {"data", "changes", "failed", "gates", "cm_dates"}."""
    old_by = {g["slug"]: g for g in old.get("guns", [])}
    optics = dict(old.get("optics", {}))
    use = {}
    for pg in pages.values():
        if not pg or not pg["codmunity"]["builds"]:
            continue
        for n, label in pg["codmunity"]["optic_labels"].items():
            cls = P.optic_class(n, label)
            if optics.get(n) != "dot":
                optics[n] = cls
        for b in pg["codmunity"]["builds"]:
            for slot, name, _lv in b["parts"]:
                if slot == "Optic":
                    use[name] = use.get(name, 0) + 1
    guns, failed, changes, gates, cm_dates = [], [], [], {}, []
    for reg in registry:
        slug, pg, prev = reg["slug"], pages.get(reg["slug"]), old_by.get(reg["slug"])
        c = pg["codmunity"] if pg else None
        table = c["table"] if c else {}
        if not table and prev:
            table = _previous_table(prev)
        primary = None
        if ctx and pg and "mw4intel" in pg:
            inf = pg.get("infil") or {}
            if not inf.get("valid"):
                pg = {**pg, "infil": None, "infil_failed": True}
            candidates = V.collect(reg, {"infil": pg["infil"], "mw4intel": pg["mw4intel"]},
                                   table, ctx["bf"], ctx["modes"])
            cutoff = _patch_floor(c, pg, prev)
            if cutoff and not c["builds"]:
                candidates = [b for b in candidates if (b.get("date") or "") >= cutoff]
            if not candidates:
                failed.append(slug)
                if pg.get("mw4intel_failed"):
                    failed.append(f"{slug}:mw4intel")
                if prev:
                    guns.append(prev)
                continue
            primary = candidates[0]
            c = {**c, "builds": [b for b in c["builds"] if _build_ok(b)]}
        if not primary and (not c or not c["builds"]):
            failed.append(slug)
            if prev:
                guns.append(prev)
            continue
        c = _fill_levels(c, prev)
        listed = [b for b in c["builds"] if b["name"] != "Apex Attachment"] or c["builds"]
        main_b = listed[0] if listed else {**primary, "levels_missing": True}
        close_b = next((b for b in c["builds"] if b["name"] == "Close Range"), None)
        if not all(_build_ok(b) for b in (main_b, close_b) if b):
            failed.append(slug)
            if prev:
                guns.append(prev)
            continue
        url = CODMUNITY.format(slug=slug) if listed else primary["url"]
        cand_all = {}
        for b in c["builds"]:
            for sl, n, lv in b["parts"]:
                if lv is not None and sl != "Optic":
                    cand_all[(sl, n)] = lv
        args = (url, cand_all, prev, table, optics, use, not c["table"])
        apex = next((b["apex"] for b in c["builds"] if b["apex"]), None)
        builds = {"main": _convert(reg, main_b, "main", *args),
                  "close": _convert(reg, close_b, "close", *args) if close_b else None, "early": None}
        if not listed and prev:
            builds["close"] = prev.get("builds", {}).get("close")
        pi = pg.get("infil")
        if pi is None or not (pi.get("absent") or pi.get("valid")):
            # Infil unreadable or not recognisable as an Infil page (error, challenge page): keep the old early build
            # and report it, never present it as freshly checked
            if not primary:
                failed.append(f"{slug}:infil")
            builds["early"] = (prev or {}).get("builds", {}).get("early")
        elif pi.get("early"):
            builds["early"] = _early(reg, pi, table, optics, use, INFIL.format(slug=reg.get("infil_slug", slug)))
        gun = {k: reg[k] for k in ("slug", "name", "type", "tier", "unlock", "line", "iron_sights") if k in reg}
        if reg.get("note"):
            gun["note"] = reg["note"]
        apex_name = apex[0] if apex else ((prev or {}).get("apex") or {}).get("name")
        apex_level = (apex[1] if apex and apex[1] else None) or ((prev or {}).get("apex") or {}).get("level") \
            or reg.get("max_level")
        gun["max_level"] = apex_level
        gun["apex"] = {"name": apex_name, "level": apex_level} if apex_name else None
        gun["builds"] = builds
        gun["table"] = {n: e for n, e in table.items() if e[0] in SHARE_SLOTS} or (prev or {}).get("table", {})
        if ctx:
            cm_dates += c.get("patch_dates") or []
            gun.update(_gun_extras(reg, pg, c, table, optics, use, ctx, prev, builds, main_b, gates))
        guns.append(gun)
        changes += diff_gun(prev, gun)
    sources = ["https://codmunity.gg/weapon/mw4/<gun>", "https://infil.app/loadouts/<gun>/"]
    if ctx:
        sources += ["https://mw4intel.app/loadouts/<page>", "https://www.dexerto.com/wikis/modern-warfare-4/weapons/"]
    data = {"schema": 2 if ctx else 1, "checked": today if not failed else old.get("checked"), "season": "Season 1",
            "sources": sources, "optics": dict(sorted(optics.items())), "guns": guns}
    return {"data": data, "changes": changes, "failed": failed, "gates": gates, "cm_dates": cm_dates}


def _txt(p):
    if p is None:
        return None
    return p["name"] if p.get("level") is None else f"{p['name']} (Lv {p['level']})"


def diff_gun(old, new):
    """Change-log entries: one per slot whose part changed, plus apex switches and builds that appeared or went."""
    out = []
    for key in ("main", "close", "early"):
        ob = ((old or {}).get("builds") or {}).get(key)
        nb = new["builds"].get(key)
        base = {"gun": new["name"], "build": key, "source_date": (nb or {}).get("date")}
        if not ob and not nb:
            continue
        if not ob or not nb:
            out.append({**base, "slot": None, "old": None if not ob else ob.get("label"),
                        "new": None if not nb else nb["label"], "kind": "added" if nb else "removed"})
            continue
        slots = []
        for p in ob["parts"] + nb["parts"]:
            if p["slot"] not in slots:
                slots.append(p["slot"])
        for slot in slots:
            o = [p for p in ob["parts"] if p["slot"] == slot]
            n = [p for p in nb["parts"] if p["slot"] == slot]
            for i in range(max(len(o), len(n))):
                op, np_ = (o[i] if i < len(o) else None), (n[i] if i < len(n) else None)
                if op and np_ and op["name"] == np_["name"] and op["level"] == np_["level"]:
                    continue
                if op and np_ and op["name"] != np_["name"]:
                    out.append({**base, "slot": slot, "old": op["name"], "new": np_["name"], "kind": "part"})
                else:
                    out.append({**base, "slot": slot, "old": _txt(op), "new": _txt(np_), "kind": "part"})
        if ob.get("apex_on") != nb.get("apex_on"):
            out.append({**base, "slot": "Apex", "old": "on" if ob.get("apex_on") else "off",
                        "new": "on" if nb.get("apex_on") else "off", "kind": "apex"})
    if old and "variants" in old and "variants" in new:   # first schema-2 run has nothing to compare: no flood of "added"
        base = {"gun": new["name"], "build": None, "slot": None}
        oid = {v["id"]: v for v in old["variants"]}
        nid = {v["id"]: v for v in new["variants"]}
        for i, v in nid.items():
            if i not in oid:
                out.append({**base, "old": None, "new": v["type"], "kind": "variant-added", "source_date": v.get("date"),
                            "sites": [x["site"] for x in v["sources"]]})
        for i, v in oid.items():
            if i not in nid:
                out.append({**base, "old": v["type"], "new": None, "kind": "variant-removed", "source_date": v.get("date"),
                            "sites": [x["site"] for x in v["sources"]]})
        if new.get("patch_date") and new.get("patch_date") != old.get("patch_date"):
            out.append({**base, "old": old.get("patch_date"), "new": new["patch_date"], "kind": "patch",
                        "source_date": new["patch_date"]})
    return out


def add_history(history, date, changes):
    """Newest first; a refresh with no changes adds nothing; a second refresh on the same day replaces its entry."""
    if not changes:
        return history
    return [{"date": date, "changes": changes}] + [h for h in history if h["date"] != date]


def exit_code(failed):
    return 1 if failed else 0


# ------------------------------------------------------------------ fetching
def fetch_status(url, tries=2, wait=1.0, *, denied=None):
    """('ok', text) | ('absent', None) for HTTP 404/410 (the site has no page) | ('error', None)."""
    host = urlsplit(url).hostname
    if denied is not None and host in denied:
        return "error", None
    argv = ["curl", "--disable", "--http2", "--silent", "--show-error", "--location",
            "--max-redirs", "4", "--proto", "=https", "--globoff", "--compressed",
            "--connect-timeout", "4", "--max-time", "12", "--user-agent", UA,
            "--header", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "--header", "Accept-Language: en", "--write-out", "\n%{response_code}", "--", url]
    last = None
    tries = min(tries, 2)
    for i in range(tries):
        try:
            result = subprocess.run(argv, capture_output=True, timeout=15)
            body, sep, code = result.stdout.rpartition(b"\n")
            if sep and code.startswith(b"4") and code not in (b"408", b"404", b"410"):
                if denied is not None and code in (b"401", b"403", b"429"):
                    denied.add(host)
                last = f"HTTP {code.decode(errors='replace')}"
                break
            if result.returncode:
                last = f"curl exit {result.returncode}: {result.stderr.decode(errors='replace').strip()}"
            elif sep and code == b"200":
                return "ok", body.decode("utf-8", errors="replace")
            elif sep and code in (b"404", b"410"):
                return "absent", None
            else:
                last = f"HTTP {code.decode(errors='replace')}"
        except (subprocess.TimeoutExpired, OSError) as e:
            last = e
        if i + 1 < tries:
            time.sleep(wait)
    print(f"  fetch failed {url}: {last}", file=sys.stderr)
    return "error", None


def fetch(url, tries=2, wait=1.0):
    return fetch_status(url, tries, wait)[1]


SAVE_DIR = None   # --save-pages DIR: keep every fetched page under the names --offline reads (replays, weight tuning)


def _save(name, text):
    if SAVE_DIR and text:
        os.makedirs(SAVE_DIR, exist_ok=True)
        with open(os.path.join(SAVE_DIR, name), "w", encoding="utf-8") as f:
            f.write(text)


def load_pages(registry, offline=None, pause=1.5, *, denied=None):
    if denied is None:
        denied = set()
    pages = {}
    for reg in registry:
        slug = reg["slug"]
        if offline:
            def read(name):
                p = os.path.join(offline, name)
                if not os.path.exists(p):
                    return None
                with open(p, encoding="utf-8") as f:
                    return f.read()
            cm, inf = read(f"codmunity-{slug}.html"), read(f"infil-{slug}.html")
            inf_status = "ok" if inf else "absent"
        else:
            _, cm = fetch_status(CODMUNITY.format(slug=slug), denied=denied)
            inf_status, inf = fetch_status(INFIL.format(slug=reg.get("infil_slug", slug)), denied=denied)
            _save(f"codmunity-{slug}.html", cm)
            _save(f"infil-{slug}.html", inf)
            time.sleep(pause)
        if inf_status == "ok":
            infil = P.parse_infil(P.html_lines(inf))
        elif inf_status == "absent":
            infil = {"absent": True, "valid": False, "checked": None, "early": None}
        else:
            infil = None   # unreadable: build_data reports it
        pages[slug] = {"codmunity": P.parse_codmunity(P.html_lines(cm or "")), "infil": infil}
    return pages


MW4INTEL_SITEMAP = "https://mw4intel.app/sitemap.xml"
MW4INTEL_WEAPON = "https://mw4intel.app/weapons/{slug}"
MW4INTEL_LOADOUT = "https://mw4intel.app/loadouts/{slug}"
INFIL_PATCHES = "https://infil.app/patches/"
DEXERTO = "https://www.dexerto.com/wikis/modern-warfare-4/weapons/{path}/"


def _norm(s):
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def assign_gun(registry, ld):
    """The registry gun a MW4 Intel loadout page belongs to, by its 'Primary:' name (case and punctuation ignored)."""
    key = _norm(ld.get("primary"))
    for g in registry:
        if key and key in (_norm(g["name"]), _norm(g["slug"])):
            return g["slug"]
    return None


def load_extras(registry, pages, offline=None, old=None, pause=0.6, *, denied=None):
    """MW4 Intel (weapon page, sitemap loadout pages), Dexerto and the Infil patch list.
    Returns {"extras": {slug: {mw4intel, mw4intel_weapon, dexerto, *_failed}}, "failed": [...], "patches": [...],
    "unmatched": n}. Offline: a missing file is a page the site does not have (absent), never an error."""
    if denied is None:
        denied = set()
    extras = {g["slug"]: {"mw4intel": [], "mw4intel_weapon": None, "dexerto": None} for g in registry}
    failed, unmatched = [], 0

    def get(name, url):
        if offline:
            p = os.path.join(offline, name)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    return "ok", f.read()
            return "absent", None
        st = fetch_status(url, denied=denied)
        _save(name, st[1])
        time.sleep(pause)
        return st

    st, txt = get("infil-patches.html", INFIL_PATCHES)
    patches = P.parse_infil_patches(P.html_lines(txt)) if st == "ok" else []
    if st == "error" or (st == "ok" and not patches):
        failed.append("infil:patches")
    st, xml = get("mi-sitemap.xml", MW4INTEL_SITEMAP)
    # A partial XML body can still contain valid-looking loadout links. Only a
    # complete sitemap is evidence that a formerly listed URL has gone away.
    warnings = []
    page_slugs = []
    try:
        root = ElementTree.fromstring(xml) if st == "ok" else None
    except ElementTree.ParseError:
        root = None
    valid = root is not None and root.tag in ("urlset", "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset")
    if valid and all(node.tag.endswith("}url") or node.tag == "url" for node in root):
        page_slugs = list(dict.fromkeys(P.parse_mw4intel_sitemap(xml)))
    if valid and not len(root) and not (root.text or "").strip():
        warnings.append("mw4intel:empty")
    elif not page_slugs:
        failed.append("mw4intel:sitemap")
        for e in extras.values():
            e["mw4intel_failed"] = True

    previous = {g["slug"]: g for g in (old or {}).get("guns", []) if g["slug"] in extras}
    owners = {}
    for gun, prev in previous.items():
        sources = [src for v in prev.get("variants", []) for src in v.get("sources", [])]
        for src in sources + prev.get("source_builds", []):
            if src["site"] == "MW4 Intel":
                owners.setdefault(src["url"], set()).add(gun)

    for slug in page_slugs:
        url = MW4INTEL_LOADOUT.format(slug=slug)
        st, txt = get(f"mi-{slug}.html", url)
        ld = P.parse_mw4intel_loadout(P.html_lines(txt)) if st == "ok" else None
        gun = assign_gun(registry, ld) if ld and _build_ok(ld) else None
        if gun:
            ld["slug"] = slug
            extras[gun]["mw4intel"].append(ld)
        elif url in owners or st == "error" or (st == "ok" and (not ld or not ld["primary"] or not _build_ok(ld))):
            failed.append(f"mw4intel:{slug}")
            for owner in owners.get(url, ()):
                extras[owner].setdefault("failed_loadouts", set()).add(url)
        elif ld:
            unmatched += 1
    for g in registry:
        slug, e = g["slug"], extras[g["slug"]]
        prev = previous.get(slug, {})
        if g.get("mw4intel_slug"):
            st, txt = get(f"mi-weapon-{slug}.html", MW4INTEL_WEAPON.format(slug=g["mw4intel_slug"]))
            if st == "ok":
                e["mw4intel_weapon"] = P.parse_mw4intel_weapon(P.html_lines(txt), g["name"])
            if st == "error" or (st == "ok" and not any(e["mw4intel_weapon"].values())) or (
                    st == "absent" and prev.get("intel_weapon")):
                failed.append(f"{slug}:mw4intel")
                e["weapon_failed"] = True
                e["mw4intel_weapon"] = None
        if g.get("dexerto_path"):
            st, txt = get(f"dx-{slug}.html", DEXERTO.format(path=g["dexerto_path"]))
            if st == "ok":
                e["dexerto"] = P.parse_dexerto(P.html_lines(txt))
            had_dexerto = any(src["site"] == "Dexerto" for v in prev.get("variants", []) for src in v["sources"])
            if st == "error" or (st == "ok" and (not e["dexerto"] or not _build_ok(e["dexerto"]))) or (
                    st == "absent" and had_dexerto):
                e["dexerto"] = None
                failed.append(f"{slug}:dexerto")
                e["dexerto_failed"] = True
    return {"extras": extras, "failed": sorted(set(failed)), "patches": patches, "unmatched": unmatched,
            "warnings": warnings}


def make_ctx(data_dir, patches, now):
    def d(n):
        return read_json(os.path.join(data_dir, n), None)
    static = d("static.json") or {"modes": []}
    return {"bf": d("bestfor.json"), "weights": d("stat_weights.json"), "patches": patches, "now": now,
            "modes": [{"id": m["id"], "name": m["name"]} for m in static["modes"]]}


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _strip(w):
    return {k: v for k, v in (w or {}).items() if k != "checked"}


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _dump(obj):
    return json.dumps(obj, indent=1, ensure_ascii=False) + "\n"


def _put(path, obj):
    """Write only when the bytes differ. Returns True when the file changed."""
    new = _dump(obj)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == new:
                return False
    except FileNotFoundError:
        pass
    write_json(path, obj)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "site", "data"))
    ap.add_argument("--offline")
    ap.add_argument("--today", default=dt.date.today().isoformat())
    ap.add_argument("--now", default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--save-pages")
    a = ap.parse_args(argv)
    global SAVE_DIR
    SAVE_DIR = a.save_pages
    d = a.data_dir
    registry = read_json(os.path.join(d, "registry.json"), {"guns": []})["guns"]
    if a.only:
        registry = [g for g in registry if g["slug"] in a.only]
    old = read_json(os.path.join(d, "weapons.json"), {"guns": []})
    try:
        old_status = read_json(os.path.join(d, "status.json"), {})
    except (json.JSONDecodeError, UnicodeDecodeError):
        old_status = {}
    if not isinstance(old_status, dict):
        old_status = {}
    denied = set()
    pages = load_pages(registry, a.offline, denied=denied)
    ex = load_extras(registry, pages, a.offline, old, denied=denied)
    for slug, e in ex["extras"].items():
        if pages.get(slug):
            pages[slug].update(e)
            inf = pages[slug].get("infil") or {}
            cm = pages[slug]["codmunity"]
            if not cm["builds"] or not all(_build_ok(b) for b in cm["builds"]):
                ex["failed"].append(f"{slug}:codmunity")
                pages[slug]["codmunity_failed"] = True
            if not inf.get("valid"):
                ex["failed"].append(f"{slug}:infil")
    ctx = make_ctx(d, ex["patches"], a.now)
    res = build_data(registry, pages, old, a.today, ctx)
    failed = sorted(set(res["failed"]) | set(ex["failed"]))
    if failed:
        res["data"]["checked"] = old.get("checked")
    if a.only:   # a partial run keeps the other guns exactly as they were
        keep = [g for g in old.get("guns", []) if g["slug"] not in a.only]
        res["data"]["guns"] = keep + res["data"]["guns"]
    hist = read_json(os.path.join(d, "changes.json"), {"history": []})["history"]
    gates = read_json(os.path.join(d, "calc_gate.json"), {})
    gates = {g["slug"]: gates[g["slug"]] for g in res["data"]["guns"] if g["slug"] in gates}
    gates.update(res["gates"])
    new_hist = {"history": add_history(hist, a.today, res["changes"])}
    # weapons.json keeps its old "checked" date when nothing but the date moved: no change, no commit, no deploy
    data = res["data"]
    if _strip(data) == _strip(old):
        data = old
    changed = _put(os.path.join(d, "weapons.json"), data)
    changed |= _put(os.path.join(d, "changes.json"), new_hist)
    changed |= _put(os.path.join(d, "calc_gate.json"), gates)
    # the freshest balance patch: Infil's recap list and every CODMunity per-gun date; never older than the last one seen
    latest = V.latest_patch(ex["patches"], res["cm_dates"])
    prev_patch = old_status.get("patch")
    if not isinstance(prev_patch, dict) or not all(isinstance(prev_patch.get(k), str) for k in ("date", "name")):
        prev_patch = None
    if latest is None or (prev_patch and prev_patch["date"] > latest["date"]):
        latest = prev_patch
    elif prev_patch and (prev_patch["date"], prev_patch["name"]) == (latest["date"], latest["name"]):
        latest = {**latest, "seen_at": prev_patch.get("seen_at", a.now)}
    else:
        latest = {**latest, "seen_at": a.now}
    guns = data["guns"]
    status = {"checked_at": a.now if not failed else old_status.get("checked_at"),
              "checked": a.today if not failed else old_status.get("checked", data.get("checked")),
              "last_attempt": a.now, "failed": failed, "guns": len(guns), "changes": len(res["changes"]),
              "codmunity_skipped": any(not any(_build_ok(b) for b in pg["codmunity"]["builds"])
                                       for pg in pages.values()),
              "source_warnings": sorted(set(ex["failed"] + ex["warnings"])), "incomplete": bool(failed),
              "data_hash": _hash(_strip(data)), "patch": latest,
              "variants": sum(len(g.get("variants", [])) for g in guns),
              "dropped": sum(len(g.get("dropped", [])) for g in guns)}
    write_json(os.path.join(d, "status.json"), status)
    print(f"refresh {a.today}: {len(guns)} guns, {status['variants']} variants, {len(res['changes'])} changes, "
          f"{len(failed)} failed {failed}, {ex['unmatched']} MW4 Intel pages matched no gun")
    print(f"DATA_CHANGED={1 if changed else 0}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
    return exit_code(failed)


if __name__ == "__main__":
    sys.exit(main())
