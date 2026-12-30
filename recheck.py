"""Read a tip's game again when its price is old, before it is announced or kept.

    python recheck.py             # re-read the stale tips' games, re-price, re-advise
    python recheck.py --dry-run   # which games it would read; no jobs, no credits

Chance and Fortuna are read through webscraper.io twice a day, so a tip can
appear hours after its price was read: DraftKings' line moves (team news), and
the bookmaker's old price looks like value it no longer offers (Bulls v
Pacers, 28 Nov 2026: Chance's 2.29 read at 15:04, tipped at 20:34, long gone).
notify.py only announces a tip whose game was read in the last FRESH, so such
a tip waits here first: its game's page is read again (a credit), priced and
advised on what the bookmaker shows now, and notify.py then announces it if it
still clears its bar, at today's odds.

Tips under notify.py's bar are read again too: they are never announced and the
record does not count them, but the site lists them (Dartmouth v Stonehill, 29 Dec 2026: Chance's
2.12 read at 15:13, tipped at 19:45 and won, never checked). Such a tip is read
again every FRESH until its game starts.
"""

import argparse
import logging
import os
import subprocess
import sys

from dotenv import load_dotenv
from psycopg.rows import dict_row

log = logging.getLogger("recheck")

FRESH = "1 hour"          # notify.py's bar for a price fresh enough to send
CUTOFF = "5 minutes"      # a read, price and advice take a minute or so
MAX_GAMES = 10            # credits per run, at most
MIN_CREDITS = 500         # kept for posession's football and tennis odds

STALE = f"""
    SELECT DISTINCT a.bookmaker, a.event_id, e.url, e.kickoff, e.our_league, e.team1, e.team2
      FROM bpoints.advice a JOIN bpoints.bk_event e USING (bookmaker, event_id)
     WHERE a.backed AND a.told_at IS NULL AND a.edge >= %s
       AND a.bookmaker IN ('chance', 'fortuna')
       AND a.kickoff > now() + interval '{CUTOFF}'
       AND e.last_seen < now() - interval '{FRESH}'
     ORDER BY e.kickoff
     LIMIT {MAX_GAMES}"""


def main():
    ap = argparse.ArgumentParser(description="Re-read stale Chance/Fortuna tips before they are sent.")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    load_dotenv(".env")
    from bpoints import db
    from advice import EDGE

    with db.open_conn(row_factory=dict_row) as conn:
        stale = conn.execute(STALE, (EDGE,)).fetchall()
    if not stale:
        log.info("no tip waiting on an old price")
        return 0
    for s in stale:
        log.info("  %s  %s - %s  (%s)", s["bookmaker"], s["team1"], s["team2"], s["kickoff"])
    if args.dry_run:
        log.info("would read %d game page(s), a credit each", len(stale))
        return 0

    from bpoints import webscraper as ws
    try:
        credits = ws.credits_left()
    except SystemExit as e:          # no token here: the tips simply wait
        log.warning("%s - not re-read", e)
        return 0
    if credits is not None and credits < MIN_CREDITS:
        log.warning("only %d credits left - not re-read", credits)
        return 0

    import chance_pipeline
    import fortuna_pipeline
    readers = {"chance": (chance_pipeline.read_games, "https://www.chance.cz"),
               "fortuna": (fortuna_pipeline.read_games, fortuna_pipeline.SITE)}
    read = 0
    for bk, (read_games, site) in readers.items():
        picked = [(s["our_league"], site + s["url"], {"tipoff": s["kickoff"]}, None)
                  for s in stale if s["bookmaker"] == bk and s["url"]]
        if picked:
            n = read_games(picked)
            log.info("%s: %s of %d game(s) read again", bk, n, len(picked))
            read += n or 0
    if not read:
        return 0
    # Price and advise on what was just read; notify.py runs next.
    py = sys.executable
    env = dict(os.environ)
    for step in (["price.py", "--store", "--top", "0"], ["advice.py"]):
        subprocess.run([py, *step], check=False, env=env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
