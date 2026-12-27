#!/usr/bin/env python3
"""Ratings as data: read the scorecard, and keep a dated history of changes.

Usage (from anywhere), after changing a rating or an "Analysis run" date:
    python3 scripts/ratings.py record                    # dated today
    python3 scripts/ratings.py record --date 2026-12-14
    python3 scripts/ratings.py check                     # exit 1 if unrecorded

The dashboard scorecard stays the single source of truth for ratings, and each
report for its run date. `record` compares them with the state the history adds
up to, and appends the differences to data/rating-history.json. It never edits
earlier events. build_pages.py publishes both datasets under docs/data/ and
fails if a change has not been recorded.

Standard library only. No network calls, no git commands.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = "index/FOCUS-Readiness-Dashboard.html"
HISTORY = "data/rating-history.json"
PROVIDERS = "data/providers.json"

SITE_URL = "https://bnelford.github.io/focus-gap-analyses/"
REPO_URL = "https://github.com/bnelford/focus-gap-analyses"
SUFFIX = "-FOCUS-Gap-Analysis"

DIMENSIONS = ("cost", "granularity", "allocation", "coverage", "focus_shape")
RATED = DIMENSIONS + ("overall",)
SCORES = ("Strong", "Partial", "Gap")
BANDS = ("Aligned", "Partially aligned", "Not yet aligned (per public docs)")
STATUS_RE = re.compile(r"(Certified Conformant|Supported) v(\d+\.\d+)")

ROW_RE = re.compile(r"<tr\b([^>]*)>(.*?)</tr>", re.S)
ID_RE = re.compile(r'\bdata-id="([^"]+)"')
NAME_RE = re.compile(r'href="(?:\.\./)?analyses/([^"#?]+)\.md"[^>]*>(.*?)</a>(?:\s*<small>(.*?)</small>)?', re.S)
CELL_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S)
RUN_RE = re.compile(r"^\*Analysis run:\s*(.+?)\s*\*\s*$", re.M | re.I)

NOTICE = ("Unofficial community readings of public documentation on each analysis_run date. Not a certification "
          "result, and not an official FOCUS, FinOps Foundation, or Linux Foundation publication.")


class RatingsError(Exception):
    pass


def plain(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())


def run_date(md_text: str, label: str) -> str:
    m = RUN_RE.search(md_text)
    try:
        return datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
    except (AttributeError, ValueError):
        raise RatingsError(f'{label}: needs a line like "*Analysis run: December 14, 2026*"') from None


def load_current() -> list[dict]:
    """One entry per scorecard row, in scorecard order."""
    rows, seen = [], set()
    for attrs, body in ROW_RE.findall((ROOT / DASHBOARD).read_text(encoding="utf-8")):
        cells = [plain(c) for c in CELL_RE.findall(body)]
        if not cells:
            continue  # header and band-heading rows
        name = NAME_RE.search(body)
        if not name or len(cells) != len(RATED):
            raise RatingsError(f"{DASHBOARD}: cannot read scorecard row: {plain(body)[:80]}")
        stem = unquote(name.group(1))
        fixed = ID_RE.search(attrs)
        row_id = fixed.group(1) if fixed else stem.replace(SUFFIX, "").lower()
        if row_id in seen:
            raise RatingsError(f'{DASHBOARD}: two rows share the id "{row_id}"; give each <tr> its own data-id')
        seen.add(row_id)
        ratings = dict(zip(RATED, cells))
        for dim in DIMENSIONS:
            if ratings[dim] not in SCORES:
                raise RatingsError(f'{DASHBOARD}: {row_id}: unknown {dim} score "{ratings[dim]}"')
        if ratings["overall"] not in BANDS and not STATUS_RE.fullmatch(ratings["overall"]):
            raise RatingsError(f'{DASHBOARD}: {row_id}: unknown overall label "{ratings["overall"]}"')
        report = ROOT / "analyses" / (stem + ".md")
        if not report.is_file():
            raise RatingsError(f"{DASHBOARD}: {row_id}: no report at analyses/{stem}.md")
        rows.append({
            "id": row_id,
            "provider": plain(name.group(2)),
            "note": plain(name.group(3) or ""),
            "stem": stem,
            "analysis_run": run_date(report.read_text(encoding="utf-8"), f"analyses/{stem}.md"),
            "ratings": ratings,
        })
    if not rows:
        raise RatingsError(f"{DASHBOARD}: no scorecard rows found")
    return rows


def load_providers(rows: list[dict]) -> dict[str, dict]:
    """Market category and FOCUS documentation link for each scorecard row, by id."""
    try:
        info = json.loads((ROOT / PROVIDERS).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RatingsError(f"{PROVIDERS}: {exc}") from exc
    ids = {r["id"] for r in rows}
    missing = sorted(i for i in ids if not info.get(i, {}).get("category"))
    if missing:
        raise RatingsError(f"{PROVIDERS}: no category for {', '.join(missing)}")
    if set(info) - ids:
        raise RatingsError(f"{PROVIDERS}: not on the scorecard: {', '.join(sorted(set(info) - ids))}")
    return info


def load_events() -> list[dict]:
    path = ROOT / HISTORY
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def replay(events: list[dict]) -> dict[str, dict]:
    """The state the history adds up to: id -> provider, analysis_run, ratings."""
    state: dict[str, dict] = {}
    last = ""
    for e in events:
        where = f"{HISTORY}: {e['date']} {e['id']}"
        if e["date"] < last:
            raise RatingsError(f"{where}: events must be in date order")
        last = e["date"]
        if e["event"] == "added":
            if e["id"] in state:
                raise RatingsError(f"{where}: added twice")
            state[e["id"]] = {"provider": e["provider"], "analysis_run": e["analysis_run"],
                              "ratings": dict(e["ratings"])}
            continue
        if e["id"] not in state:
            raise RatingsError(f"{where}: {e['event']} before it was added")
        if e["event"] == "removed":
            del state[e["id"]]
            continue
        entry = state[e["id"]]
        for field, change in e.get("changes", {}).items():
            if entry["ratings"][field] != change["from"]:
                raise RatingsError(f'{where}: {field} was "{entry["ratings"][field]}", not "{change["from"]}"')
            entry["ratings"][field] = change["to"]
        entry["analysis_run"] = e["analysis_run"]
    return state


def diff(state: dict[str, dict], rows: list[dict], on: str) -> list[dict]:
    """Events that take `state` to `rows`."""
    events = []
    for r in sorted(rows, key=lambda r: r["id"]):
        head = {"date": on, "id": r["id"], "provider": r["provider"]}
        old = state.get(r["id"])
        if old is None:
            events.append({**head, "event": "added", "analysis_run": r["analysis_run"], "ratings": r["ratings"]})
            continue
        changes = {f: {"from": old["ratings"][f], "to": r["ratings"][f]}
                   for f in RATED if old["ratings"][f] != r["ratings"][f]}
        reread = old["analysis_run"] != r["analysis_run"]
        if not changes and not reread:
            continue
        if reread:
            basis = "new_reading"
        elif set(changes) == {"overall"} and any(STATUS_RE.fullmatch(v) for v in changes["overall"].values()):
            basis = "foundation_status"
        else:
            basis = "scorecard_edit"
        event = {**head, "event": "changed" if changes else "reviewed", "basis": basis,
                 "analysis_run": r["analysis_run"]}
        if reread:
            event["previous_analysis_run"] = old["analysis_run"]
        if changes:
            event["changes"] = changes
        events.append(event)
    current = {r["id"] for r in rows}
    events += [{"date": on, "id": i, "provider": state[i]["provider"], "event": "removed"}
               for i in sorted(state) if i not in current]
    return events


def dump_events(events: list[dict]) -> str:
    """One event per line, so a git diff shows one line per change."""
    return "[\n" + ",\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n]\n"


def unrecorded(rows: list[dict], events: list[dict]) -> list[str]:
    return [f"{e['id']} ({e['event']})" for e in diff(replay(events), rows, "")]


def published_ratings(rows: list[dict], providers: dict[str, dict]) -> str:
    out = []
    for r in rows:
        overall = r["ratings"]["overall"]
        status = STATUS_RE.fullmatch(overall)
        path = f"analyses/{quote(r['stem'])}"
        out.append({
            "id": r["id"],
            "provider": r["provider"],
            "note": r["note"],
            "category": providers[r["id"]]["category"],
            "analysis_run": r["analysis_run"],
            "dimensions": {d: r["ratings"][d] for d in DIMENSIONS},
            "overall": overall,
            # Certified and Supported are Foundation statuses, not ratings from this
            # project; the scorecard shows them in place of a community band.
            "foundation_status": status.group(1) if status else None,
            "foundation_focus_version": status.group(2) if status else None,
            "community_band": None if status else overall,
            "report_url": f"{SITE_URL}{path}.html",
            "markdown_url": f"{SITE_URL}{path}.md",
            "focus_docs_url": providers[r["id"]].get("focus_docs_url"),
        })
    return json.dumps({"schema_version": 1, "notice": NOTICE, "license": "CC-BY-4.0", "source": REPO_URL,
                       "count": len(out), "ratings": out}, indent=2, ensure_ascii=False) + "\n"


def published_history(events: list[dict]) -> str:
    head = {"schema_version": 1, "notice": NOTICE, "license": "CC-BY-4.0", "source": REPO_URL, "count": len(events)}
    return json.dumps(head, indent=2, ensure_ascii=False)[:-2] + ',\n  "events": ' + dump_events(events).rstrip() + "\n}\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Record or check scorecard rating changes.")
    parser.add_argument("command", choices=("record", "check"))
    parser.add_argument("--date", type=date.fromisoformat, default=date.today(),
                        help="date to record changes under, YYYY-MM-DD (default today)")
    args = parser.parse_args()
    try:
        rows, events = load_current(), load_events()
        if args.command == "check":
            pending = unrecorded(rows, events)
            print("Not recorded: " + ", ".join(pending) if pending else "History matches the scorecard.")
            return 1 if pending else 0
        new = diff(replay(events), rows, args.date.isoformat())
        replay(events + new)  # refuse to write a history that does not add up
        if new:
            (ROOT / HISTORY).parent.mkdir(exist_ok=True)
            (ROOT / HISTORY).write_text(dump_events(events + new), encoding="utf-8")
        for e in new:
            what = "; ".join(f"{f} {c['from']} -> {c['to']}" for f, c in e.get("changes", {}).items())
            print(f"{e['event']}: {e['id']}" + (f": {what}" if what else ""))
        print(f"{len(new)} event(s) recorded.")
        return 0
    except RatingsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
