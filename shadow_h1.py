"""The first-half tips we would have sent, had they not stopped on 18 Dec 2026.

First halves stopped after Pinnacle's first-half close priced 48 NBA first-half
tips at about -2% (advice.py, PERIODS). Every first-half line is still priced and
settled, so this keeps a side record of them, to see whether stopping was right.

A "shadow tip" uses the rules advice.py used for first halves: NBA or NCAA men,
centre from DraftKings, odds 1.40-3.50, the model's chance blended 3:1 with the
bookmaker's no-vig one, +8% value or more (the Telegram bar), and the best such
line per game. It is judged on the line's LAST pricing before the start - not
the first moment it crossed the bar, as a real tip would be - so it is only a
rough guide, and the odds are the latest ones, not necessarily bettable ones.

    python shadow_h1.py              # since 18 Dec 2026
    python shadow_h1.py 2026-12-01   # from another date
    python shadow_h1.py -v           # each tip listed
"""
import sys

from dotenv import load_dotenv

from bpoints import db

SINCE = next((a for a in sys.argv[1:] if not a.startswith("-")), "2026-12-18")
BLEND, BAR, MIN_ODDS, MAX_ODDS = 0.75, 0.08, 1.40, 3.50

QUERY = """
WITH c AS (
  SELECT e.our_league, e.team1, e.team2, e.kickoff, p.bookmaker, p.market, p.team, p.side,
         p.line::float AS line, p.price::float AS odds, p.result, p.actual::float AS actual,
         (%(blend)s * p.p_model + (1 - %(blend)s) * p.p_book) * p.price - 1 AS edge,
         coalesce(e.our_league || ':' || e.game_id, p.bookmaker || ':' || p.event_id) AS game
    FROM bpoints.priced p JOIN bpoints.bk_event e USING (bookmaker, event_id)
   WHERE p.period = 'h1' AND e.our_league IN ('nba', 'ncaam') AND p.centre_from = 'draftkings'
     AND p.p_book IS NOT NULL AND p.price BETWEEN %(lo)s AND %(hi)s
     AND e.kickoff >= %(since)s::date AND e.kickoff < now())
SELECT DISTINCT ON (game) * FROM c WHERE edge >= %(bar)s ORDER BY game, edge DESC"""


def main():
    load_dotenv()
    with db.open_conn() as conn:
        cur = conn.execute(QUERY, dict(blend=BLEND, lo=MIN_ODDS, hi=MAX_ODDS, since=SINCE, bar=BAR))
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    done = [r for r in rows if r["result"] in ("won", "lost")]
    print(f"First-half shadow tips since {SINCE}: {len(rows)} ({len(rows) - len(done)} not settled)")
    for lg in ("nba", "ncaam", None):
        x = [r for r in done if lg is None or r["our_league"] == lg]
        if not x:
            continue
        won = sum(r["result"] == "won" for r in x)
        pl = sum(r["odds"] - 1 if r["result"] == "won" else -1 for r in x)
        need = sum(1 / r["odds"] for r in x) / len(x)
        print(f"  {lg or 'all':6} {len(x):4} tips, {won} won ({won / len(x):.0%}, "
              f"needed {need:.0%}), {pl:+.2f} units, ROI {pl / len(x):+.1%}")
    if "-v" in sys.argv:
        for r in sorted(done, key=lambda r: r["kickoff"]):
            print(f"  {r['kickoff']:%d %b} {r['our_league']:5} {r['team1']} - {r['team2']}: "
                  f"{r['market']} {r['side']} {r['line']} @ {r['odds']:.2f} ({r['edge']:+.0%}) "
                  f"-> {r['result']} ({r['actual']:g})")


if __name__ == "__main__":
    main()
