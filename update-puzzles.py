#!/usr/bin/env python3
"""
Fill in every missing official puzzle in puzzles.js, up to today's.

    ./update-puzzles.py             # add whatever is missing
    ./update-puzzles.py --dry-run   # report only, write nothing
    ./update-puzzles.py --check 700 816   # compare existing entries to the web

Boards come from three independent answer sites. A board is only used if it is
well formed and has exactly one solution. Sites that disagree about a board
cause it to be skipped; a board only one site has is added, with a note.

Existing entries are never modified. Standard library only.
Exit status: 0 = up to date, 1 = some puzzles could not be added.
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

PUZZLES_JS = Path(__file__).resolve().parent / "puzzles.js"
ANCHOR_NUMBER, ANCHOR_DATE = 655, date(2026, 2, 14)  # same anchor as queens.html
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) queens-puzzle-updater"
DELAY = 0.3  # seconds between requests, to be polite


def puzzle_date(number):
    return ANCHOR_DATE + timedelta(days=number - ANCHOR_NUMBER)


def latest_number():
    """Today's puzzle number. New puzzles appear at midnight Pacific."""
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    return ANCHOR_NUMBER + (today - ANCHOR_DATE).days


# ── Sources: each takes a puzzle number and returns a grid, or None ──────────

def fetch(url):
    time.sleep(DELAY)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def to_rows(cells, n):
    return [cells[i * n:(i + 1) * n] for i in range(n)]


def from_thewordfinder(number):
    """Page state is JSON. Unknown numbers redirect to the latest puzzle."""
    html = fetch(f"https://www.thewordfinder.com/linkedin-games-hub/queens-hints/{number}/")
    m = re.search(r'<script id="ng-state"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    stack = [json.loads(m[1])]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("puzzle_number") == number and isinstance(node.get("game"), dict):
                return node["game"].get("regions")
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def from_zipgameonline(number):
    """Only 8 colors are used, so regions are traced from thick cell borders."""
    html = fetch(f"https://zipgameonline.com/linkedin-queens-answers/day-{number}")
    m = re.search(r'aria-label="Solved Queens board".*?repeat\((\d+),(.*?)</section>', html, re.S)
    if not m:
        return None
    n = int(m[1])
    cells = []
    for attrs in re.findall(r"<div ([^>]*cell-color-\d[^>]*)>", m[2]):
        side = {s: int(w) for s, w in re.findall(r"border-(\w+)-width:(\d+)px", attrs)}
        cells.append((re.search(r"cell-color-(\d+)", attrs)[1], side))
    if len(cells) != n * n or any(len(side) != 4 for _, side in cells):
        return None
    label = [None] * (n * n)
    count = 0
    for start in range(n * n):
        if label[start] is not None:
            continue
        label[start], stack = count, [start]
        while stack:
            i = stack.pop()
            r, c = divmod(i, n)
            for side, ok, j in (("top", r > 0, i - n), ("bottom", r < n - 1, i + n),
                                ("left", c > 0, i - 1), ("right", c < n - 1, i + 1)):
                if (ok and label[j] is None and cells[i][1][side] < 2
                        and cells[i][0] == cells[j][0]):
                    label[j] = count
                    stack.append(j)
        count += 1
    return to_rows(label, n)


def from_awa(number):
    """Every region has its own fill color. Goes all the way back to #1."""
    html = fetch(f"https://awa.games/linkedin-games/queens/{number}/")
    m = re.search(rf'--cols:(\d+);--rows:\d+" role="img" aria-label="Queens {number}: ', html)
    if not m:
        return None
    n = int(m[1])
    fills = re.findall(r'<span class="c[^"]*" style="--f:(#\w+)">', html[m.end():])[:n * n]
    return to_rows(fills, n) if len(fills) == n * n else None


SOURCES = {
    "thewordfinder.com": from_thewordfinder,
    "zipgameonline.com": from_zipgameonline,
    "awa.games": from_awa,
}


# ── Validation ───────────────────────────────────────────────────────────────

def normalize(grid):
    """Renumber regions 0..n-1 in reading order, so equal boards compare equal."""
    ids = {}
    return [[ids.setdefault(cell, len(ids)) for cell in row] for row in grid]


def count_solutions(grid, limit=2):
    n = len(grid)

    def place(row, prev, cols, regions):
        if row == n:
            return 1
        total = 0
        for col in range(n):
            region = grid[row][col]
            if col in cols or region in regions or abs(col - prev) < 2:
                continue
            total += place(row + 1, col, cols | {col}, regions | {region})
            if total >= limit:
                break
        return total

    return place(0, -9, frozenset(), frozenset())


def problem_with(grid):
    """Return why a normalized grid is not a valid puzzle, or None if it is.

    Contiguity is not required: #336 (April 1, 2025) had split regions.
    """
    n = len(grid)
    if not 4 <= n <= 20 or any(len(row) != n for row in grid):
        return "not a square grid"
    regions = len({cell for row in grid for cell in row})
    if regions != n:
        return f"{regions} regions on a {n}x{n} board"
    solutions = count_solutions(grid)
    if solutions != 1:
        return "no solution" if solutions == 0 else "more than one solution"
    return None


def look_up(number):
    """Return (grid or None, message)."""
    votes, notes = {}, []
    for name, source in SOURCES.items():
        try:
            grid = source(number)
            if grid:
                grid = normalize(grid)
                problem = problem_with(grid)
                if problem:
                    notes.append(f"{name}: {problem}")
                else:
                    votes.setdefault(json.dumps(grid), []).append(name)
        except Exception as e:  # one broken site must not stop the others
            if getattr(e, "code", None) != 404:
                notes.append(f"{name}: {type(e).__name__}: {e}")
    extra = f" ({'; '.join(notes)})" if notes else ""
    if not votes:
        return None, "not found" + extra
    ranked = sorted(votes.items(), key=lambda kv: -len(kv[1]))
    if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
        return None, "sources disagree: " + " vs ".join("+".join(v) for _, v in ranked) + extra
    grid, names = ranked[0]
    message = "SINGLE SOURCE: " if len(names) == 1 else "agreed: "
    message += ", ".join(names)
    if len(ranked) > 1:
        message += "; outvoted: " + ", ".join(ranked[1][1])
    return json.loads(grid), message + extra


# ── puzzles.js ───────────────────────────────────────────────────────────────

ENTRY = re.compile(r"^[ \t]*\{\s*number:\s*(\d+),", re.M)


def existing_grids(text):
    grids = {}
    for m in ENTRY.finditer(text):
        body = text[text.index("regions:", m.end()) + len("regions:"):]
        rows = re.match(r"\s*(\[\s*(?:\[[\d,\s]*\],?\s*)+\])", body)[1]
        number = int(m[1])
        if number in grids:
            sys.exit(f"puzzles.js lists #{number} twice; fix that first.")
        grids[number] = json.loads(re.sub(r",(\s*\])", r"\1", rows))
    # Guard against hand-edited entries this parser cannot see, which would
    # otherwise look missing and be added a second time.
    expected = len(re.findall(r"^(?!\s*//).*?\bnumber:\s*\d", text, re.M))
    if expected != len(grids):
        sys.exit(f"Only understood {len(grids)} of {expected} entries in puzzles.js; not touching it.")
    return grids


def format_entry(number, grid):
    rows = ",\n".join("      [" + ",".join(map(str, row)) + "]" for row in grid)
    return f"  {{\n    number: {number},\n    size: {len(grid)},\n    regions: [\n{rows}\n    ]\n  }}"


def insert(text, number, grid):
    """Insert before the first older puzzle, keeping newest-first order."""
    entry = format_entry(number, grid)
    for m in ENTRY.finditer(text):
        if int(m[1]) < number:
            return text[:m.start()] + entry + ",\n" + text[m.start():]
    end = text.rindex("];")
    head = text[:end].rstrip()
    comma = "" if head.endswith(("[", ",")) else ","
    return f"{head}{comma}\n{entry}\n{text[end:]}"


def write_atomically(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def main():
    ap = argparse.ArgumentParser(description="Add missing puzzles to puzzles.js.")
    ap.add_argument("--dry-run", action="store_true", help="look up puzzles but write nothing")
    ap.add_argument("--check", nargs="+", type=int, metavar="N",
                    help="compare these existing puzzles with the web; writes nothing")
    args = ap.parse_args()

    text = PUZZLES_JS.read_text(encoding="utf-8")
    have = existing_grids(text)

    if args.check:
        ok = True
        for number in args.check:
            grid, message = look_up(number)
            same = grid is not None and number in have and normalize(have[number]) == grid
            ok &= same
            print(f"#{number} {'matches' if same else 'DOES NOT MATCH'} ({message})")
        return 0 if ok else 1

    missing = [n for n in range(1, latest_number() + 1) if n not in have]
    if not missing:
        print(f"puzzles.js is up to date (#{max(have)}).")
        return 0

    added, failed = 0, 0
    for number in missing:
        grid, message = look_up(number)
        print(f"#{number} {puzzle_date(number)} {'ok  ' if grid else 'SKIP'} {message}", flush=True)
        if grid:
            text = insert(text, number, grid)
            added += 1
        else:
            failed += 1

    if added and not args.dry_run:
        existing_grids(text)  # re-parse as a sanity check before saving
        write_atomically(PUZZLES_JS, text)
    verb = "Would add" if args.dry_run else "Added"
    print(f"{verb} {added} puzzle(s); {failed} still missing.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
