"""Write bpoints.advice - the basketball tips - from the model's prices
(bpoints.priced).

    python advice.py            # after price.py --store

The rules, as for the tennis and CS2 tips:

  - the expected points sit where Betano's own ladder puts them, moved only a
    little towards the model (price.py) - for the American leagues they sit on
    DraftKings' line instead, much the sharper market; the chance is then blended 3:1 with
    Betano's own for the line itself (margin taken out), so a tip needs the
    model AND some room against the market;
  - a tip needs EDGE (+6%) on that blended chance, odds between MIN_ODDS and
    MAX_ODDS, and a price on both sides of the line (to take the margin out);
  - none at a bookmaker whose own line moved away from the sharp one in the last
    hour (HOLD): it has often seen team news that DraftKings has yet to price;
  - at most one tip per game and period (whole game, first half): the line
    with the best blended edge among the total and both teams' points, at
    whichever bookmaker (Betano, Chance, SazkaBet, Fortuna) has it - a ladder's lines, a total
    and its team totals, and the same line at two bookmakers are one bet;
  - stake: quarter Kelly on the chance blended half and half with the
    bookmaker's, scaled down above odds of 3.0, 1-10 tenths of a unit, and the
    tips on one game share the largest single stake between them.

Until tip-off a tip is rewritten each run, and one no longer advised is kept
with backed = false (withdrawn). From tip-off the database refuses changes.
"""

import json
import os
import subprocess
import sys
from collections import defaultdict

import psycopg
from dotenv import load_dotenv

from bpoints import db

EDGE = 0.06
MIN_ODDS, MAX_ODDS = 1.40, 3.50
BLEND = 0.75
# Full games only (from 18 Dec 2026). A first half's centre is a fixed share of
# DraftKings' full-game line (price.py H1_SHARE); Pinnacle's own first-half close,
# on 48 NBA first-half tips, sat 0.7 points from Betano's/SazkaBet's first-half
# line and 3.0 from ours (it differs from 50.2% of its own full-game total by
# 2.95), and priced the tips at -2%. The first-half "edges" were the share's
# error, not the bookmakers'.
PERIODS = ["ft"]
# No full-game tips in these leagues (from 27 Nov 2026). For the NCAA, DraftKings'
# line is no sharper than Betano's - over 204 full games its close missed the
# total by 13.45 points on average, Betano's own centre by 13.40 - and the model
# scored worse than Betano's no-vig chances on its full-game lines (~550 games),
# so an NCAA full-game "edge" is noise. Its full-game tips: 4 won of 13.
# NBA full games are where the model does beat Betano (64-86 games), so their
# overs are back (off 26 Nov 2026 on 1 won of 6).
NO_FT_LEAGUES = ["ncaaw"]   # ncaaw: full games lost ~10u on ~44 (price.py)
# NCAA men's full-game totals back from 20 Dec 2026 (paper), main lines only.
# Pinnacle's close on 51 past full-game total candidates sat 0.7 points from our
# (DraftKings) centre and 3.1 from the bookmaker's - the books were off the sharp
# market, not us. Most of those candidates were alternative lines at ~2.70, whose
# value rests on the spread around the centre, which Pinnacle cannot confirm; the
# ones at 2.20 or less won 54 of 84 lines (32 games). Team points stay off: there
# Pinnacle sat only halfway between us and the book.
NCAAM_FT = {"market": "total", "max_odds": 2.20}
# Only where the centre is a sharp line - DraftKings' (ESPN), or for the EuroLeague
# Pinnacle's or the European books' median (The Odds API). Lines centred on the
# bookmaker's own ladder are priced and settled (the admin page) but not tipped.
# NCAA women: off 16 Dec 2026. On 1,368 settled lines its chances scored worse
# than Betano's own no-vig ones (log loss 0.709 vs 0.692) and its tips went 4 of 11;
# still priced, so it can be judged again.
# From 18 Dec 2026 the NBA alone: NCAA men have no full-game tips (above), and
# Pinnacle priced the European books within a point of its own line (56 games), so
# the EuroLeague and NBL lines centred on The Odds API (oddsapi_lines.py) are
# priced but not tipped. WNBA (full games against DraftKings, like the NBA) can
# come back in May. NCAA men: full-game totals from 20 Dec (NCAAM_FT above).
LEAGUES = ["nba", "ncaam"]
SHARP_CENTRES = ["draftkings", "oddsapi"]


def code_version():
    try:
        return subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], capture_output=True,
                              text=True, check=True,
                              cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip() or None
    except Exception:
        return None


def stake(p: float, odds: float) -> int:
    p = (p + 1 / odds) / 2
    b = odds - 1
    kelly = (p * odds - 1) / b if b > 0 else 0.0
    quarter = max(kelly, 0.0) / 4 * min(1.0, 3.0 / odds)
    return max(1, min(10, round(quarter * 100)))


# Lines from a scrape (chance_pipeline.py twice a day, or chance_import.py) are only as
# fresh as that scrape: older than this, they are not tipped (and a tip on them
# is withdrawn). Betano is read every 10 minutes, but only from the PC at home: while
# that sleeps the server keeps pricing its last lines. On 22 Dec 2026 a 15:42 price of
# 2.47 (Golden State under 110.5) was still a "+25%" tip at 01:50, DraftKings having moved.
MAX_AGE = {"betano": "1 hour",
           "chance": "6 hours",   # scraped at 15:00 and 21:00: covers each evening
           "fortuna": "6 hours",  # the same (fortuna_pipeline.py)
           "sazka": "3 hours"}    # read every run; older means the reads stopped

# A bookmaker whose own line has just moved AWAY from the sharp one has usually
# seen team news first: on 26 Dec 2026 Betano cut Oklahoma City from 107.5 to about
# 101 points as their star was ruled out, ESPN's DraftKings line still said 107, and
# the "+32%" went to Telegram the same minute; DraftKings then moved to 101 too. So
# its tips wait HOLD: DraftKings follows and the edge is gone, or it stays and the
# tip goes out then. A bookmaker moving towards the sharp line, or standing still
# while that moves, is not held. The gaps are measured from today's sharp line, so
# only the bookmaker's own movement counts. HOLD is a judgement, not a measurement.
HOLD = "60 minutes"
HOLD_MOVE = 1.5     # points
HELD = """
    WITH now_at AS (
        SELECT DISTINCT p.bookmaker, p.event_id, p.market, p.period, p.team, p.mu_book, p.mu_ref
          FROM bpoints.priced p JOIN bpoints.bk_event e USING (bookmaker, event_id)
         WHERE e.kickoff > now() AND p.period = 'ft'
           AND p.mu_book IS NOT NULL AND p.mu_ref IS NOT NULL)
    SELECT DISTINCT n.bookmaker, n.event_id
      FROM now_at n JOIN bpoints.book_centre c USING (bookmaker, event_id, market, period, team)
     WHERE abs(n.mu_book - n.mu_ref) >= abs(c.mu_book - n.mu_ref) + %(move)s
       -- where the ladder stood during the last HOLD: every move in it, and the one before
       AND c.at >= coalesce((SELECT max(b.at) FROM bpoints.book_centre b
                              WHERE (b.bookmaker, b.event_id, b.market, b.period, b.team)
                                  = (c.bookmaker, c.event_id, c.market, c.period, c.team)
                                AND b.at <= now() - %(hold)s::interval), '-infinity')"""

CANDIDATES = """
    SELECT p.bookmaker, p.event_id, e.kickoff, e.league, e.team1, e.team2,
           coalesce(e.our_league || ':' || e.game_id, p.bookmaker || ':' || p.event_id),
           p.market, p.period, p.team, p.side, p.line::float, p.price::float,
           p.p_model::float, p.p_book::float
      FROM bpoints.priced p
      JOIN bpoints.bk_event e USING (bookmaker, event_id)
     WHERE e.kickoff > now() AND p.period = ANY(%s) AND e.our_league = ANY(%s)
       AND p.p_book IS NOT NULL AND p.centre_from = ANY(%s)
       AND NOT EXISTS (SELECT 1 FROM jsonb_each_text(%s::jsonb) a
                        WHERE a.key = e.bookmaker AND e.last_seen < now() - a.value::interval)"""


def main():
    load_dotenv()
    version = code_version()
    with db.open_conn() as conn, conn.cursor() as cur:
        # A placed tip is locked, and so is one Telegram has announced: the
        # announcement is the bet, sent once and never revised (40% of the
        # first 158 announced were later withdrawn as prices moved, which no
        # one could follow). Its game and period are taken: another
        # bookmaker's line there would be the same bet a second time.
        cur.execute("""SELECT coalesce(e.our_league || ':' || e.game_id, a.bookmaker || ':' || a.event_id),
                              a.period
                         FROM bpoints.advice a JOIN bpoints.bk_event e USING (bookmaker, event_id)
                        WHERE (a.placed OR a.told_at IS NOT NULL) AND a.backed AND a.kickoff > now()""")
        placed = set(cur.fetchall())
        cur.execute(CANDIDATES, (PERIODS, LEAGUES, SHARP_CENTRES, json.dumps(MAX_AGE)))
        candidates = cur.fetchall()
        cur.execute(HELD, {"move": HOLD_MOVE, "hold": HOLD})
        held, waiting = set(cur.fetchall()), set()
        best, events = {}, {}
        for (bk, ev, kickoff, league, t1, t2, game, market, period, team, side, line, price,
             p_raw, p_book) in candidates:
            events[(bk, ev)] = (kickoff, league, t1, t2)
            if not (MIN_ODDS <= price <= MAX_ODDS):
                continue
            if period == "ft" and game.split(":")[0] in NO_FT_LEAGUES:
                continue
            if period == "ft" and game.split(":")[0] == "ncaam" and (
                    market != NCAAM_FT["market"] or price > NCAAM_FT["max_odds"]):
                continue
            p = BLEND * p_raw + (1 - BLEND) * p_book
            edge = p * price - 1
            if edge < EDGE:
                continue
            # One tip per game and period: the total and the two teams' points
            # move together (a fast game lifts all three), so they are one bet -
            # and the same bet at another bookmaker is still the same bet, so the
            # game is the results feed's (Betano and Chance both pair to it).
            k = (game, period)
            if k in placed:
                continue
            if (bk, ev) in held:
                waiting.add(f"{bk} {t1} - {t2}")
                continue
            if k not in best or edge > best[k]["edge"]:
                best[k] = {"bk": bk, "ev": ev, "market": market, "period": period, "team": team,
                           "side": side, "line": line, "odds": price, "p": p, "p_raw": p_raw,
                           "edge": edge}

        by_match = defaultdict(list)
        for k, t in best.items():
            t["own"] = stake(t["p"], t["odds"])
            by_match[k[0]].append(t)
        for tips in by_match.values():
            budget, want = max(t["own"] for t in tips), sum(t["own"] for t in tips)
            for t in tips:
                t["rating"] = max(1, round(t["own"] * budget / want))

        for t in best.values():
            bk, ev, slot = t["bk"], t["ev"], t["period"]
            kickoff, league, t1, t2 = events[(bk, ev)]
            cur.execute("""
                INSERT INTO bpoints.advice (bookmaker, event_id, slot, kickoff, league, team1, team2,
                                            market, period, team, side, line, odds, p_model, p_raw,
                                            edge, rating, backed, code_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)
                ON CONFLICT (bookmaker, event_id, slot) DO UPDATE SET
                  kickoff=EXCLUDED.kickoff, market=EXCLUDED.market, period=EXCLUDED.period,
                  team=EXCLUDED.team, side=EXCLUDED.side, line=EXCLUDED.line, odds=EXCLUDED.odds,
                  p_model=EXCLUDED.p_model, p_raw=EXCLUDED.p_raw, edge=EXCLUDED.edge,
                  rating=EXCLUDED.rating, backed=true, code_version=EXCLUDED.code_version,
                  advised_at=now()
                WHERE bpoints.advice.kickoff > now() AND NOT bpoints.advice.placed
                  AND bpoints.advice.told_at IS NULL""",
                        (bk, ev, slot, kickoff, league, t1, t2, t["market"], t["period"],
                         t["team"], t["side"], t["line"], t["odds"], t["p"], t["p_raw"],
                         t["edge"], t["rating"], version))

        keep = [f"{t['bk']}|{t['ev']}|{t['period']}" for t in best.values()]
        cur.execute("""
            UPDATE bpoints.advice SET backed = false, advised_at = now()
             WHERE backed AND kickoff > now() AND NOT placed AND told_at IS NULL
               AND NOT (bookmaker || '|' || event_id || '|' || slot = ANY(%s))""", (keep,))
        withdrawn = cur.rowcount
        cur.execute("""
            UPDATE bpoints.advice a SET kickoff = e.kickoff
              FROM bpoints.bk_event e
             WHERE (e.bookmaker, e.event_id) = (a.bookmaker, a.event_id)
               AND a.kickoff > now() AND a.kickoff <> e.kickoff""")
        moved = cur.rowcount
    print(f"{len(best)} tips on {len(by_match)} games, {withdrawn} withdrawn, {moved} start times moved")
    if waiting:
        print(f"held, the bookmaker has just moved away from the sharp line: {'; '.join(sorted(waiting))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
