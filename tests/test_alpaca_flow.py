"""Offline tests for the block-flow feed: Alpaca SIP trades (paging, block filter, off-exchange share), the session
window and the 5-session view built from stored blocks. No network: `requests.get` is replaced."""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: F401  (temporary CME_Data, no credentials; must come before importing config)

import shutil
import tempfile
from datetime import date, datetime, timezone
from unittest import mock

import pandas as pd

import config
from core import collect, lake, metrics, sources as src
from core.sources import SourceSession


def page(trades, token=None):
    r = mock.Mock(status_code=200)
    r.json.return_value = {"symbol": "SPY", "trades": trades, "next_page_token": token}
    return r


def trade(t, size, price=600.0, x="D"):
    return {"t": t, "p": price, "s": size, "x": x, "c": ["@"], "i": 1, "z": "B"}


class Sessions(unittest.TestCase):
    def test_latest_complete_session_skips_weekends_and_holidays(self):
        # Monday 2026-11-30 morning: the latest complete session is Friday 11-27 (Thanksgiving 11-26 is closed)
        got = src.last_sessions(datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc), 3)
        self.assertEqual([d for d, _, _ in got], [date(2026, 11, 27), date(2026, 11, 25), date(2026, 11, 24)])
        _, start, end = got[0]
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-11-27T05:00:00+00:00", "2026-11-28T05:00:00+00:00"))

    def test_a_session_younger_than_15_minutes_is_skipped(self):
        # 00:05 ET on Friday 2026-12-11: Thursday ended 5 minutes ago, so the latest usable session is Wednesday
        self.assertEqual(src.last_sessions(datetime(2026, 12, 11, 5, 5, tzinfo=timezone.utc))[0][0], date(2026, 12, 9))
        self.assertEqual(src.last_sessions(datetime(2026, 12, 11, 5, 16, tzinfo=timezone.utc))[0][0], date(2026, 12, 10))

    def test_a_session_is_never_today(self):
        # Friday 2026-12-11 after the close: still Thursday's session (today's may be inside Alpaca's 15 minutes)
        self.assertEqual(src.last_sessions(datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc))[0][0], date(2026, 12, 10))


class AlpacaTrades(unittest.TestCase):
    START, END = datetime(2026, 12, 10, 5, tzinfo=timezone.utc), datetime(2026, 12, 11, 5, tzinfo=timezone.utc)

    def test_pages_through_the_session_and_keeps_only_blocks(self):
        pages = [page([trade("2026-12-10T14:30:00.123456789Z", 100), trade("2026-12-10T14:31:00Z", 25000)], "n1"),
                 page([trade("2026-12-10T15:00:00Z", 10000, x="P")])]
        with mock.patch("requests.get", side_effect=pages) as get:
            df, scanned = src.alpaca_block_trades("k", "s", "SPY", self.START, self.END, 10000)
        self.assertEqual(scanned, 3)
        self.assertEqual(list(df["size"]), [25000, 10000])
        self.assertEqual(list(df["exchange"]), ["D", "P"])
        self.assertEqual(set(df["side"]), {"N"})
        self.assertEqual(get.call_args_list[1].kwargs["params"]["page_token"], "n1")
        self.assertEqual(get.call_args.kwargs["params"]["feed"], "sip")
        self.assertEqual(str(df.index.tz), "UTC")

    def test_corrected_and_non_regular_prints_are_not_blocks(self):
        rows = [trade("2026-12-10T14:31:00Z", 25000), {**trade("2026-12-10T14:32:00Z", 90000), "u": "canceled"},
                {**trade("2026-12-10T14:33:00Z", 500000), "c": ["W"]}, {**trade("2026-12-10T14:34:00Z", 40000), "c": ["4"]}]
        with mock.patch("requests.get", return_value=page(rows)):
            df, scanned = src.alpaca_block_trades("k", "s", "SPY", self.START, self.END, 10000)
        self.assertEqual((list(df["size"]), scanned), ([25000], 4))

    def test_rate_limit_waits_are_counted_per_page(self):
        limited = mock.Mock(status_code=429, headers={})
        pages = [limited] * 4 + [page([trade("2026-12-10T14:31:00Z", 25000)], "n1")] + [limited] * 4 + \
                [page([trade("2026-12-10T15:31:00Z", 30000)])]
        with mock.patch("requests.get", side_effect=pages), mock.patch("time.sleep") as sleep:
            df, _ = src.alpaca_block_trades("k", "s", "SPY", self.START, self.END, 10000)
        self.assertEqual((len(df), sleep.call_count), (2, 8))

    def test_an_http_error_is_source_unavailable_and_no_key_is_not_configured(self):
        with mock.patch("requests.get", return_value=mock.Mock(status_code=403)):
            with self.assertRaises(src.SourceUnavailable) as e:
                src.alpaca_block_trades("k", "s", "SPY", self.START, self.END, 10000)
        self.assertEqual(e.exception.outcome, "http_403")
        with self.assertRaises(src.SourceUnavailable) as e:
            src.alpaca_block_trades("", "", "SPY", self.START, self.END, 10000)
        self.assertEqual(e.exception.outcome, "not_configured")

    def test_an_empty_session_is_an_empty_frame(self):
        with mock.patch("requests.get", return_value=page([])):
            df, scanned = src.alpaca_block_trades("k", "s", "SPY", self.START, self.END, 10000)
        self.assertEqual((len(df), scanned), (0, 0))
        self.assertEqual(metrics.block_flow(df)["blocks"], 0)

    def test_trades_without_blocks_count_the_scanned_trades(self):
        with mock.patch("requests.get", return_value=page([trade("2026-12-10T14:31:00Z", 300)])):
            df, scanned = src.alpaca_block_trades("k", "s", "SLV", self.START, self.END, 10000)
        f = metrics.block_flow(df, scanned=scanned)
        self.assertEqual((f["trades_captured"], f["blocks"]), (1, 0))
        self.assertIn("no prints >=", f["reason"])


class FlowSessions(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="a2flow_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.conn = lake.connect(tmp / "portfolio.db")
        self.addCleanup(self.conn.close)
        lake.migrate(self.conn)
        self.sessions = src.last_sessions(datetime(2026, 12, 12, 15, tzinfo=timezone.utc), 3)   # 12-11, 12-10, 12-09

    def frame(self, rows):
        df = pd.DataFrame([{"price": p, "size": s, "exchange": x, "conditions": "", "side": "N"} for _, p, s, x in rows],
                          index=pd.to_datetime([t for t, _, _, _ in rows], utc=True))
        return df

    def store(self, df, source=collect.FLOW_SOURCE):
        recs = [lake.obs("trade.block", pd.Timestamp(ts).isoformat(), entity="SPY", source=source,
                         value={k: (v.item() if hasattr(v, "item") else v) for k, v in row.items()})
                for ts, row in df.iterrows()]
        lake.record_observations(self.conn, recs, run_id="r0")

    def test_older_sessions_come_from_stored_blocks(self):
        self.store(self.frame([("2026-12-09T15:00:00Z", 600.0, 20000, "D")]))
        self.store(self.frame([("2026-12-10T15:00:00Z", 601.0, 30000, "P")]), source="databento:DBEQ.BASIC")  # other feed
        latest = self.frame([("2026-12-11T15:00:00Z", 602.0, 10000, "D")])
        r, df = collect.flow_sessions(self.conn, "SPY", latest, self.sessions)
        self.assertEqual(r["block_volume"], 30000)
        self.assertEqual(r["session"], "2026-12-09..2026-12-11")
        self.assertEqual(r["sessions_held"], 2)
        self.assertEqual(r["status"], "partial")
        self.assertIn("no blocks for 2026-12-10", r["reason"])
        self.assertEqual(r["off_exchange_share"], 1.0)
        self.assertEqual(len(df), 2)

    def test_a_failed_latest_fetch_keeps_the_stored_sessions(self):
        self.store(self.frame([("2026-12-09T15:00:00Z", 600.0, 20000, "D")]))
        r, df = collect.flow_sessions(self.conn, "SPY", None, self.sessions)
        self.assertEqual((r["status"], r["sessions_held"], len(df)), ("partial", 1, 1))
        self.assertIn("2026-12-11", r["reason"])

    def test_nothing_stored_or_fetched_is_missing(self):
        r, df = collect.flow_sessions(self.conn, "SPY", None, self.sessions)
        self.assertEqual((r["status"], df), ("missing", None))

    def test_collect_flow_without_keys_is_missing_with_the_reason(self):
        with mock.patch.object(config, "ALPACA_API_KEY_ID", ""):
            r, df = collect.collect_flow(SourceSession(self.conn, "t"), "SLV", self.sessions[0])
        self.assertEqual((r["status"], df, r["session"]), ("missing", None, "2026-12-11"))
        self.assertIn("not_configured", r["reason"])


if __name__ == "__main__":
    unittest.main()
