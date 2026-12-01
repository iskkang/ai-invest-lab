"""One bad symbol or one unpublished session must not stop every later day.

Regression for the 2026-11-27 (early-close) blockage: neither live feed published
that session, every following run re-requested it inside a 300-bar history, and a
single failing symbol rolled back the whole universe.
"""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from ail import market_calendar as mc
from ail.common import DataIntegrityError
from ail.config import LIVE_PRICE_SOURCE
from ail.market_data import IngestionBlocked, ingest
from ail.pipeline import run_daily, run_settle
from ail.price_history import store_price_history
from ail.sources import _NHInconsistentOHLC

from conftest import START, ScriptedProvider, at, hold_all, orders_json
from test_engine import GapSource, NEXT, acct, count, day
from test_reconciled_ingest import Primary, bar, history, nasdaq_payload, source

HALF_DAY = date(2026, 11, 27)
MONDAY = date(2026, 11, 30)
MONDAY_AT = datetime(2026, 12, 1, 5, tzinfo=timezone.utc)
# 11-26 is a holiday; the feed published 11-24, 11-25 and 11-30 but never 11-27.
WITHOUT_HALF_DAY = [date(2026, 11, 24), date(2026, 11, 25), MONDAY]


def meta(at=MONDAY_AT):
    return {"provider": "nh_plug", "basis": "test_basis", "volume_unit": "shares",
            "observed_at": at, "queries": []}


# ───────────────────────── history gaps (fix 2)
def test_history_with_one_unpublished_session_is_stored_with_evidence(db):
    bars = history("AAPL", WITHOUT_HALF_DAY)
    with pytest.raises(DataIntegrityError, match="contiguous"):
        store_price_history(db, LIVE_PRICE_SOURCE, "AAPL", MONDAY, bars, meta())
    batch_id = store_price_history(db, LIVE_PRICE_SOURCE, "AAPL", MONDAY, bars, meta(), max_missing_sessions=1)
    evidence = db.execute("select evidence, bar_count from price_history_batches where id=%s",
                          (batch_id,)).fetchone()
    assert evidence["bar_count"] == 3
    assert evidence["evidence"]["missing_sessions"] == [HALF_DAY.isoformat()]


def test_gap_allowance_never_excuses_final_session_duplicates_or_too_many_gaps(db):
    with pytest.raises(DataIntegrityError, match="end on its requested"):
        store_price_history(db, LIVE_PRICE_SOURCE, "AAPL", MONDAY,
                            history("AAPL", [date(2026, 11, 24), date(2026, 11, 25)]), meta(), 5)
    dup = history("AAPL", [date(2026, 11, 25), date(2026, 11, 25), MONDAY])
    with pytest.raises(DataIntegrityError, match="contiguous"):
        store_price_history(db, LIVE_PRICE_SOURCE, "AAPL", MONDAY, dup, meta(), 5)
    sparse = history("AAPL", [date(2026, 11, 20), MONDAY])   # 4 sessions missing
    with pytest.raises(DataIntegrityError, match="contiguous"):
        store_price_history(db, LIVE_PRICE_SOURCE, "AAPL", MONDAY, sparse, meta(), 3)


def test_live_ingest_after_unpublished_half_day_succeeds_and_records_gap(db):
    primary = Primary({s: history(s, WITHOUT_HALF_DAY) for s in ("AAPL", "SPY")})
    with pytest.raises(IngestionBlocked) as caught:
        ingest(db, source(primary, [], MONDAY_AT), ["AAPL", "SPY"], MONDAY, MONDAY_AT, 3)
    assert {i["code"] for i in caught.value.detail["issues"]} == {"history_gap"}

    report = ingest(db, source(primary, [], MONDAY_AT), ["AAPL", "SPY"], MONDAY, MONDAY_AT, 3,
                    max_history_gaps=3)
    assert report["history_gaps"] == {"AAPL": [HALF_DAY.isoformat()], "SPY": [HALF_DAY.isoformat()]}
    assert "quarantined" not in report
    stored = {r["trade_date"] for r in db.execute(
        "select trade_date from stock_prices where symbol='AAPL' and source=%s", (LIVE_PRICE_SOURCE,)).fetchall()}
    assert stored == set(WITHOUT_HALF_DAY)


# ───────────────────────── per-symbol quarantine (fix 1)
def _broken_mrk():
    raw = tuple(Decimal(v) for v in ("142.49", "142.27", "138.3003", "140.29"))
    broken = nasdaq_payload("MRK", history("MRK", WITHOUT_HALF_DAY, "nasdaq_historical"))
    broken["data"]["tradesTable"]["rows"][-1]["open"] = "106"
    return _NHInconsistentOHLC("MRK", MONDAY, raw, raw), broken


def test_one_bad_symbol_is_quarantined_and_the_rest_commit(db):
    error, broken = _broken_mrk()
    primary = Primary({"GOOD": history("GOOD", WITHOUT_HALF_DAY), "MRK": error,
                       "SPY": history("SPY", WITHOUT_HALF_DAY)})
    report = ingest(db, source(primary, [broken], MONDAY_AT), ["GOOD", "MRK", "SPY"], MONDAY, MONDAY_AT, 3,
                    max_quarantined=1, max_history_gaps=1)
    assert report["quarantined"]["symbols"] == ["MRK"]
    assert report["quarantined"]["issues"][0]["symbol"] == "MRK"
    assert set(report["providers"]) == {"GOOD", "SPY"}
    rows = {r["symbol"] for r in db.execute("select symbol from stock_prices").fetchall()}
    assert rows == {"GOOD", "SPY"}
    batches = {r["symbol"] for r in db.execute("select symbol from price_history_batches").fetchall()}
    assert batches == {"GOOD", "SPY"}


def test_benchmark_failure_or_too_many_failures_still_block_everything(db):
    error, broken = _broken_mrk()
    primary = Primary({"GOOD": history("GOOD", WITHOUT_HALF_DAY), "MRK": error,
                       "SPY": DataIntegrityError("primary missing requested final session")})
    spy_missing = nasdaq_payload("SPY", history("SPY", WITHOUT_HALF_DAY[:-1], "nasdaq_historical"))
    with pytest.raises(IngestionBlocked) as caught:
        ingest(db, source(primary, [broken, spy_missing, spy_missing], MONDAY_AT), ["GOOD", "MRK", "SPY"],
               MONDAY, MONDAY_AT, 3, max_quarantined=5, max_history_gaps=1)
    assert {i["symbol"] for i in caught.value.detail["issues"]} == {"MRK", "SPY"}
    assert db.execute("select count(*) as n from stock_prices").fetchone()["n"] == 0

    error, broken = _broken_mrk()
    primary = Primary({"GOOD": history("GOOD", WITHOUT_HALF_DAY), "MRK": error,
                       "BAD": DataIntegrityError("primary missing requested final session")})
    bad_missing = nasdaq_payload("BAD", history("BAD", WITHOUT_HALF_DAY[:-1], "nasdaq_historical"))
    with pytest.raises(IngestionBlocked):
        ingest(db, source(primary, [broken, bad_missing, bad_missing], MONDAY_AT), ["GOOD", "MRK", "BAD"],
               MONDAY, MONDAY_AT, 3, max_quarantined=1, max_history_gaps=1)
    assert db.execute("select count(*) as n from stock_prices").fetchone()["n"] == 0
    assert db.execute("select count(*) as n from price_history_batches").fetchone()["n"] == 0


def test_engine_continues_with_quarantined_symbol_and_expires_its_order(db, settings, source):
    """A held, ordered symbol without a bar: order expires, mark is the last close, day is verified."""
    buy_msft = ScriptedProvider({"gpt": lambda p: orders_json(p, [("MSFT", "BUY", 3)]),
                                 "claude": hold_all, "gemini": hold_all, "deepseek": hold_all})
    day(db, settings, source, buy_msft, START)
    missing = GapSource(drop=("MSFT", NEXT))
    r = run_daily(db, settings, missing, buy_msft, at(NEXT, "08:30"))
    assert r["round"]["status"] == "decided"

    settled = run_settle(db, settings, missing, at(NEXT, "17:30"))
    receipt = settled["settlement_receipt"]
    assert settled["settle"]["ingest"]["quarantined"]["symbols"] == ["MSFT"]
    assert receipt["verified"] is True
    assert receipt["quarantined_symbols"] == ["MSFT"] and receipt["missing_price_symbols"] == ["MSFT"]
    gpt = acct(db, "gpt")
    order = db.execute("select status, reject_reason from orders where account_id=%s and session_date=%s"
                       " and symbol='MSFT'", (gpt, NEXT)).fetchone()
    assert order["status"] == "EXPIRED" and order["reject_reason"].startswith("NO_OPEN_PRICE")
    eq = db.execute("select stale_marks from portfolio_snapshots s join portfolio_accounts a on a.id=s.account_id"
                    " where a.ai_model_id='gpt' and s.session_date=%s", (NEXT,)).fetchone()
    assert eq["stale_marks"] == ["MSFT"]

    # The next round runs with MSFT excluded instead of aborting the whole day.
    third = mc.next_session(NEXT)
    r = run_daily(db, settings, missing, ScriptedProvider(), at(third, "08:30"))
    assert r["status"] == "succeeded" and r["round"]["status"] == "decided"
    payload = db.execute("select payload from market_snapshots order by id desc limit 1").fetchone()["payload"]
    assert [e["symbol"] for e in payload["excluded"]] == ["MSFT"]
    assert "MSFT" not in {row["symbol"] for row in payload["investable"]}

    # Once the feed recovers, the missing day is backfilled and settlement continues normally.
    after = run_settle(db, settings, source, at(third, "17:30"))
    assert after["settlement_receipt"]["verified"] is True
    assert after["settlement_receipt"]["quarantined_symbols"] == []
    assert count(db, "select count(*) as n from stock_prices where symbol='MSFT' and trade_date=%s", NEXT) == 1


def test_quarantine_disabled_keeps_the_old_all_or_nothing_rule(db, settings, source):
    settings.max_quarantined_symbols = 0
    day(db, settings, source, ScriptedProvider(), START)
    with pytest.raises(IngestionBlocked, match="missing bars"):
        run_settle(db, settings, GapSource(drop=("MSFT", NEXT)), at(NEXT, "17:30"))


def test_nasdaq_older_row_with_missing_value_becomes_a_recorded_gap_not_a_failure(db):
    """The log showed SPY failing on a malformed Nasdaq number; the benchmark is never quarantined."""
    payload = nasdaq_payload("SPY", history("SPY", [date(2026, 11, 25), HALF_DAY, MONDAY], "nasdaq_historical"))
    payload["data"]["tradesTable"]["rows"][1]["volume"] = "N/A"
    primary = Primary({"SPY": DataIntegrityError("primary missing requested final session")})
    quotes = source(primary, [payload], MONDAY_AT)
    report = ingest(db, quotes, ["SPY"], MONDAY, MONDAY_AT, 3, max_history_gaps=1)
    assert report["providers"] == {"SPY": "nasdaq_historical"}
    assert report["history_gaps"] == {"SPY": [HALF_DAY.isoformat()]}
    evidence = db.execute("select evidence from price_history_batches").fetchone()["evidence"]
    assert evidence["skipped_rows"] == [{"trade_date": HALF_DAY.isoformat(), "reason": "malformed_number"}]
    assert evidence["missing_sessions"] == [HALF_DAY.isoformat()]

    # The requested final session itself is never excused.
    tuesday, tuesday_at = date(2026, 12, 1), datetime(2026, 12, 2, 5, tzinfo=timezone.utc)
    final_bad = nasdaq_payload("SPY", history("SPY", [HALF_DAY, MONDAY, tuesday], "nasdaq_historical"))
    final_bad["data"]["tradesTable"]["rows"][-1]["close"] = "N/A"
    primary = Primary({"SPY": DataIntegrityError("primary missing requested final session")})
    with pytest.raises(IngestionBlocked) as caught:
        ingest(db, source(primary, [final_bad], tuesday_at), ["SPY"], tuesday, tuesday_at, 3,
               max_history_gaps=3)
    assert caught.value.detail["issues"][0]["code"] == "nasdaq_invalid_number"
