"""开盘基准质量回归：虚拟时钟、临时数据库与假 IPC，不访问真实交易通道。"""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

import asset_valuation
import config
import db_migrate
import premarket_sync
import settlement_db as sdb


START = datetime(2026, 12, 14, 9, 25)
END = START + timedelta(minutes=5)
ACCOUNT = "OPEN_QUALITY_TEST"


def snapshot(second=1, total=511103.68, market_value=150646.0):
    raw = dict(account_id=ACCOUNT, timestamp=(START + timedelta(seconds=second)).isoformat(),
        total_asset=total, available=361187.68, frozen=0.0, market_value=market_value,
        positions=[
            dict(stock="001306", volume=400, available=400, cost=52.96,
                 market_price=66.8, market_value=26720.0, name="夏厦精密"),
            dict(stock="300792", volume=4200, available=4200, cost=24.1,
                 market_price=20.98, market_value=88116.0, name="壹网壹创"),
            dict(stock="603466", volume=2200, available=2200, cost=15.69,
                 market_price=16.45, market_value=36190.0, name="风语筑"),
        ])
    # 模拟分股市值尚未追上定盘价，保持源快照的分项合计与总市值一致。
    raw["positions"][0]["market_value"] += market_value - sum(p["market_value"] for p in raw["positions"])
    return raw


def quotes():
    stamp = int(START.timestamp() * 1000)
    return {code: dict(lastPrice=price, time=stamp) for code, price in
            (("001306", 66.8), ("300792", 20.98), ("603466", 16.45))}


def valuation_args(raw):
    account = dict(account_id=raw["account_id"], timestamp=raw["timestamp"],
        total_asset=raw["total_asset"], available=raw["available"],
        frozen_cash=raw["frozen"], market_value=raw["market_value"])
    positions = [dict(stock_code=p["stock"], volume=p["volume"],
                      position_asof=raw["timestamp"]) for p in raw["positions"]]
    return account, positions


class TestOpenValuation(unittest.TestCase):
    def evaluate(self, raw=None, reference=None, now=None):
        account, positions = valuation_args(raw or snapshot())
        return asset_valuation.build_open_account_valuation(
            account, positions, quotes() if reference is None else reference,
            target_time=START, window_end=END, now=now or START + timedelta(seconds=70))

    def test_original_730_gap_is_not_accepted(self):
        value = self.evaluate()
        self.assertEqual(value["status"], "unexplained")
        self.assertEqual(value["broker_identity_diff"], -730)
        self.assertEqual(value["quote_identity_diff"], -1110)

    def test_fresh_but_old_valuation_is_not_accepted(self):
        value = self.evaluate(snapshot(62))
        self.assertEqual(value["status"], "unexplained")

    def test_auction_quote_remains_valid_inside_open_window(self):
        raw = snapshot(62, 512213.68, 151026)
        self.assertEqual(self.evaluate(raw)["status"], "consistent")
        account, positions = valuation_args(raw)
        intraday = asset_valuation.build_account_valuation(
            account, positions, quotes(), now=START + timedelta(seconds=70),
            is_trade_time=True)
        self.assertEqual(intraday["status"], "unavailable")

    def test_market_value_agreement_alone_cannot_hide_quote_gap(self):
        raw = snapshot(62, 511833.68, 150646)
        self.assertNotEqual(self.evaluate(raw)["status"], "consistent")

    def test_missing_quote_stays_unavailable(self):
        reference = quotes()
        reference.pop("603466")
        self.assertEqual(self.evaluate(reference=reference)["status"], "unavailable")

    def test_before_auction_quote_is_rejected(self):
        reference = quotes()
        reference["603466"]["time"] = int((START - timedelta(seconds=1)).timestamp() * 1000)
        self.assertEqual(self.evaluate(reference=reference)["status"], "unavailable")

    def test_future_quote_is_rejected(self):
        reference = quotes()
        reference["603466"]["time"] = int((START + timedelta(minutes=4)).timestamp() * 1000)
        self.assertEqual(self.evaluate(reference=reference)["status"], "unavailable")

    def test_previous_day_account_is_rejected(self):
        raw = snapshot()
        raw["timestamp"] = (START - timedelta(days=1)).isoformat()
        self.assertEqual(self.evaluate(raw)["status"], "unavailable")

    def test_window_end_is_not_a_late_open_baseline(self):
        self.assertEqual(self.evaluate(now=END)["status"], "unavailable")

    def test_nonfinite_and_negative_money_is_rejected(self):
        for key, value in (("total_asset", float("nan")), ("market_value", float("inf")),
                           ("available", -1), ("frozen", -1), ("available", True)):
            with self.subTest(key=key, value=value):
                raw = snapshot()
                raw[key] = value
                self.assertEqual(self.evaluate(raw)["status"], "unavailable")

    def test_cash_only_account_can_be_consistent(self):
        raw = snapshot(62, 361187.68, 0)
        raw["positions"] = []
        self.assertEqual(self.evaluate(raw, reference={})["status"], "consistent")


class TestOpenSnapshotFlow(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="open_quality_")
        self.addCleanup(self.temporary.cleanup)
        self.db = os.path.join(self.temporary.name, "open_test.db")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE trade_records(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "stock_code TEXT, stock_name TEXT, trade_time TEXT, trade_type TEXT, "
                         "price REAL, volume INTEGER, amount REAL, trade_id TEXT, "
                         "commission REAL, strategy TEXT, account TEXT)")
            conn.execute("CREATE TABLE positions(stock_code TEXT PRIMARY KEY, base_cost_price REAL)")
            conn.executemany("INSERT INTO positions VALUES (?,?)",
                             [("001306", 57.11), ("300792", 23.29), ("603466", 16.48)])
        db_migrate.migrate_settlement_schema(self.db, do_backup=False)
        self.owner_thread = threading.get_ident()
        self.real_sleep, self.real_time = time.sleep, time.time
        settings = SimpleNamespace(**{name: value for name, value in vars(config).items()
                                      if not name.startswith("__")})
        settings.ENABLE_SIMULATION_MODE = False
        settings.ENABLE_QMT_IPC_FALLBACK = True
        settings.ENABLE_ASSET_IDENTITY_ALERT = False
        settings.PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS = 2.0
        settings.PREMARKET_OPEN_STABLE_SAMPLES = 2
        for module in (premarket_sync, sdb):
            item = patch.object(module, "config", settings)
            item.start()
            self.addCleanup(item.stop)
        original_connect, original_account = sdb._connect, sdb.get_account_id
        def connect(db_path=None):
            if db_path is None and threading.get_ident() == self.owner_thread:
                db_path = self.db
            return original_connect(db_path)
        item = patch.object(sdb, "_connect", side_effect=connect)
        item.start()
        self.addCleanup(item.stop)
        item = patch.object(sdb, "get_account_id", side_effect=lambda:
                            ACCOUNT if threading.get_ident() == self.owner_thread
                            else original_account())
        item.start()
        self.addCleanup(item.stop)
        self.now = START + timedelta(seconds=4)
        self.reference = quotes()
        self.frames = [snapshot()]
        self.before_sleep = None
        self.counts_during_wait = []
        self.reader_calls = 0
        self.pm = SimpleNamespace(
            qmt_trader=SimpleNamespace(_read_account_snapshot=self.read_snapshot,
                                      position_snapshot_valid=True),
            data_manager=SimpleNamespace(get_cached_quotes=lambda: deepcopy(self.reference)),
            get_account_info=self.account_info,
            get_all_positions_with_all_fields=self.position_frame,
            refresh_positions_from_broker=lambda **kwargs: True)

    def read_snapshot(self):
        self.reader_calls += 1
        available = [raw for raw in self.frames
                     if datetime.fromisoformat(raw["timestamp"]) <= self.now]
        return deepcopy(available[-1] if available else self.frames[0])

    def account_info(self):
        raw = self.read_snapshot()
        return valuation_args(raw)[0]

    def position_frame(self):
        return pd.DataFrame([dict(stock_code=p["stock"], stock_name=p["name"],
            volume=p["volume"], available=p["available"], cost_price=p["cost"],
            base_cost_price=p["cost"], current_price=p["market_price"],
            market_value=p["market_value"], profit_ratio=0)
            for p in self.read_snapshot()["positions"]])

    def query(self, sql, args=()):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, args)]

    def sleep(self, seconds):
        self.counts_during_wait.append(len(self.query("SELECT * FROM account_equity_daily")))
        self.now += timedelta(seconds=seconds)
        if self.before_sleep:
            self.before_sleep()

    def scoped_sleep(self, seconds):
        if threading.get_ident() == self.owner_thread:
            return self.sleep(seconds)
        return self.real_sleep(seconds)

    def scoped_time(self):
        if threading.get_ident() == self.owner_thread:
            return self.now.timestamp()
        return self.real_time()

    def run_flow(self):
        owner = self
        class Clock(datetime):
            @classmethod
            def now(cls):
                return owner.now if threading.get_ident() == owner.owner_thread else datetime.now()
        with patch.object(premarket_sync, "datetime", Clock), \
             patch.object(premarket_sync.time, "sleep", side_effect=self.scoped_sleep):
            return premarket_sync._take_open_snapshot_with_retry(self.pm)

    def stable_frames(self):
        self.frames = [snapshot(), snapshot(31, 511445.68, 151026),
                       snapshot(62, 512213.68, 151026), snapshot(93, 512213.68, 151026)]

    def test_waits_for_two_new_consistent_snapshots_with_alerts_disabled(self):
        self.stable_frames()
        self.assertEqual(self.run_flow(), (3, True, True))
        self.assertGreaterEqual(self.now, START + timedelta(seconds=93))
        row = self.query("SELECT * FROM account_equity_daily")[0]
        self.assertEqual(row["total_asset"], 512213.68)
        self.assertEqual(row["validation_status"], "valid")
        self.assertEqual(row["identity_diff"], 0)
        self.assertLess(datetime.fromisoformat(row["observed_at"]), START + timedelta(seconds=93))
        self.assertTrue(all(count == 0 for count in self.counts_during_wait))
        positions = self.query("SELECT * FROM position_snapshot")
        self.assertEqual(sum(p["market_value"] for p in positions), 151026)
        self.assertEqual(next(p["base_cost_price"] for p in positions if p["code"] == "603466"), 16.48)

    def test_same_source_snapshot_cannot_count_twice(self):
        self.frames = [snapshot(1, 512213.68, 151026)]
        self.assertEqual(self.run_flow(), (3, True, False))
        self.assertEqual(self.now, END)
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "pending_review")

    def test_timeout_preserves_first_observation_without_rewriting_it(self):
        self.assertEqual(self.run_flow(), (3, True, False))
        row = self.query("SELECT * FROM account_equity_daily")[0]
        self.assertEqual(row["total_asset"], 511103.68)
        self.assertEqual(row["identity_diff"], -730)
        self.assertEqual(row["validation_status"], "pending_review")
        self.assertTrue(all(count == 0 for count in self.counts_during_wait))

    def test_missing_quote_never_accepts_a_mathematically_balanced_account(self):
        self.stable_frames()
        self.reference.pop("603466")
        self.assertEqual(self.run_flow(), (3, True, False))
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "pending_review")

    def test_cash_change_refuses_later_baseline(self):
        self.stable_frames()
        for raw in self.frames[2:]:
            raw["available"] += 100
            raw["total_asset"] += 100
        self.assertEqual(self.run_flow(), (3, True, False))
        row = self.query("SELECT * FROM account_equity_daily")[0]
        self.assertEqual(row["cash"], 361187.68)
        self.assertEqual(row["total_asset"], 511103.68)

    def test_quantity_change_refuses_later_baseline(self):
        self.stable_frames()
        for raw in self.frames[2:]:
            raw["positions"][0]["volume"] += 100
            raw["positions"][0]["available"] += 100
        self.assertEqual(self.run_flow(), (3, True, False))
        self.assertEqual(self.query("SELECT volume FROM position_snapshot WHERE code='001306'")[0]
                         ["volume"], 400)

    def test_new_trade_refuses_later_baseline_even_if_quantities_match(self):
        self.stable_frames()
        inserted = []
        def trade():
            if self.now >= START + timedelta(seconds=50) and not inserted:
                with closing(sqlite3.connect(self.db)) as conn, conn:
                    conn.execute("INSERT INTO trade_records(stock_code,trade_time,trade_type,"
                                 "price,volume,amount,account) VALUES (?,?,?,?,?,?,?)",
                                 ("600000", "2026-12-14 09:25:50", "SELL", 10, 100, 1000, ACCOUNT))
                inserted.append(True)
        self.before_sleep = trade
        self.assertEqual(self.run_flow(), (3, True, False))
        self.assertEqual(self.query("SELECT total_asset FROM account_equity_daily")[0]
                         ["total_asset"], 511103.68)

    def test_existing_baseline_is_not_overwritten(self):
        self.stable_frames()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO account_equity_daily(account,date,snapshot_type,total_asset,"
                         "market_value,cash,frozen_cash,validation_status,observed_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (ACCOUNT, "2026-12-14", "open", 400000,
                         0, 400000, 0, "pending_review", "2026-12-14 09:25:00"))
        before = self.query("SELECT * FROM account_equity_daily")
        self.assertFalse(self.run_flow()[2])
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), before)
        self.assertEqual(self.query("SELECT * FROM position_snapshot"), [])

    def test_paired_write_rolls_back_when_equity_write_fails(self):
        self.stable_frames()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TRIGGER reject_open BEFORE INSERT ON account_equity_daily "
                         "BEGIN SELECT RAISE(ABORT,'测试拒绝写入'); END")
        self.assertFalse(self.run_flow()[1])
        self.assertEqual(self.query("SELECT * FROM position_snapshot"), [])
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])

    def test_original_anomaly_is_preserved_in_audit_events(self):
        self.stable_frames()
        self.assertTrue(self.run_flow()[2])
        events = self.query("SELECT detail FROM run_events WHERE event_type='open_snapshot_observation'")
        self.assertTrue(any("511103.68" in row["detail"] and "-730" in row["detail"]
                            for row in events))
        self.assertEqual(len(events), len(self.frames))
        first = json.loads(events[0]["detail"])
        self.assertEqual(first["raw_snapshot"], self.frames[0])
        self.assertEqual(first["quotes"]["001306"]["lastPrice"], 66.8)
        self.assertNotEqual(first["raw_snapshot"]["positions"][0]["market_value"],
                            first["positions"][0]["market_value"])

    def test_trade_before_first_post_auction_frame_cannot_create_a_late_baseline(self):
        self.stable_frames()
        self.frames[0]["timestamp"] = (START - timedelta(seconds=1)).isoformat()
        inserted = []
        def trade():
            if self.now >= START + timedelta(seconds=20) and not inserted:
                with closing(sqlite3.connect(self.db)) as conn, conn:
                    conn.execute("INSERT INTO trade_records(stock_code,trade_time,trade_type,"
                                 "price,volume,amount,account) VALUES (?,?,?,?,?,?,?)",
                                 ("600000", "2026-12-14 09:25:20", "SELL", 10, 100, 1000, ACCOUNT))
                inserted.append(True)
        self.before_sleep = trade
        self.assertEqual(self.run_flow(), (-1, False, False))
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])

    def test_last_moment_trade_downgrades_the_transaction(self):
        self.stable_frames()
        original = sdb.write_open_snapshot
        def write(candidate, confirmed):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("INSERT INTO trade_records(stock_code,trade_time,trade_type,"
                             "price,volume,amount,account) VALUES (?,?,?,?,?,?,?)",
                             ("600000", "2026-12-14 09:26:34", "SELL", 10, 100, 1000, ACCOUNT))
            return original(candidate, confirmed)
        with patch.object(sdb, "write_open_snapshot", side_effect=write):
            self.assertFalse(self.run_flow()[2])
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "pending_review")

    def test_audit_failure_prevents_accepting_a_baseline(self):
        self.stable_frames()
        with patch.object(sdb, "log_event", return_value=False):
            self.assertFalse(self.run_flow()[2])
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])

    def test_invalid_reference_price_is_not_persisted_as_infinity(self):
        self.stable_frames()
        self.reference["603466"]["lastPrice"] = float("inf")
        self.assertEqual(self.run_flow(), (3, True, False))
        row = self.query("SELECT * FROM position_snapshot WHERE code='603466'")[0]
        self.assertEqual(row["current_price"], 16.45)
        self.assertEqual(row["market_value"], 36190)

    def test_general_equity_recheck_is_independent_of_alerts(self):
        from unittest.mock import Mock
        first = valuation_args(snapshot())[0]
        good = valuation_args(snapshot(62, 512213.68, 151026))[0]
        manager = SimpleNamespace(get_account_info=Mock(side_effect=[first, good]))
        with patch.object(sdb.time, "sleep", side_effect=lambda seconds:
                          None if threading.get_ident() == self.owner_thread else self.real_sleep(seconds)):
            self.assertTrue(sdb.write_equity_snapshot(manager, sdb.SNAPSHOT_OPEN,
                            snapshot_date="2026-12-14", db_path=self.db))
        self.assertEqual(manager.get_account_info.call_count, 2)
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "valid")

    def use_real_ipc_files(self, include_quotes=True, quote_time=None):
        from qmt_ipc_trader import QmtIpcTrader
        ipc_root = os.path.join(self.temporary.name, "ipc")
        trader = QmtIpcTrader(account=ACCOUNT, ipc_root=ipc_root)
        trader._ensure_dirs()
        path = Path(trader._dir("status", "account.json"))
        quote_path = Path(trader._dir("status", "quotes.json"))
        def publish():
            path.write_text(json.dumps(self.read_snapshot()), encoding="utf-8")
            if include_quotes:
                quote_path.write_text(json.dumps(dict(account_id=ACCOUNT,
                    timestamp=(quote_time or self.now).isoformat(), quotes=self.reference)),
                    encoding="utf-8")
        publish()
        self.before_sleep = publish
        self.pm.qmt_trader = trader
        self.pm.data_manager.get_cached_quotes = lambda: {}

    def test_real_ipc_file_reader_uses_fixed_source_snapshots(self):
        self.stable_frames()
        self.use_real_ipc_files()
        with patch("qmt_ipc_data.time.time", side_effect=self.scoped_time):
            self.assertEqual(self.run_flow(), (3, True, True))
        self.assertEqual(self.query("SELECT total_asset FROM account_equity_daily")[0]
                         ["total_asset"], 512213.68)

    def test_missing_ipc_quote_file_preserves_pending_original_observation(self):
        self.stable_frames()
        self.use_real_ipc_files(include_quotes=False)
        with patch("qmt_ipc_data.time.time", side_effect=self.scoped_time):
            self.assertEqual(self.run_flow(), (3, True, False))
        row = self.query("SELECT * FROM account_equity_daily")[0]
        self.assertEqual((row["total_asset"], row["validation_status"]),
                         (511103.68, "pending_review"))

    def test_stale_quote_export_cannot_accept_a_baseline(self):
        self.stable_frames()
        self.use_real_ipc_files(quote_time=START - timedelta(seconds=30))
        with patch("qmt_ipc_data.time.time", side_effect=self.scoped_time):
            self.assertEqual(self.run_flow(), (3, True, False))
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "pending_review")

    def test_acceptance_never_rereads_position_or_account_from_live_getters(self):
        self.stable_frames()
        with patch.object(self.pm, "get_account_info", side_effect=AssertionError("禁止二次取账户")), \
             patch.object(self.pm, "get_all_positions_with_all_fields",
                          side_effect=AssertionError("禁止混入其他源持仓")):
            self.assertTrue(self.run_flow()[2])

    def test_wrong_account_cannot_write_a_baseline(self):
        self.stable_frames()
        for raw in self.frames:
            raw["account_id"] = "OTHER_ACCOUNT"
        self.assertEqual(self.run_flow(), (-1, False, False))
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])

    def test_final_audit_failure_rolls_back_both_snapshots(self):
        self.stable_frames()
        original = sdb.log_event
        def audit(kind, *args, **kwargs):
            if kind == "asset_valuation_diagnostic":
                return False
            return original(kind, *args, **kwargs)
        with patch.object(sdb, "log_event", side_effect=audit):
            self.assertEqual(self.run_flow(), (-1, False, False))
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])
        self.assertEqual(self.query("SELECT * FROM position_snapshot"), [])

    def test_after_window_does_not_write_an_open_snapshot(self):
        self.now = END
        self.assertEqual(self.run_flow(), (-1, False, False))
        self.assertEqual(self.query("SELECT * FROM account_equity_daily"), [])

    def test_healthy_cash_only_baseline_is_supported(self):
        self.frames = [snapshot(1, 361187.68, 0), snapshot(31, 361187.68, 0)]
        for raw in self.frames:
            raw["positions"] = []
        self.reference = {}
        self.assertEqual(self.run_flow(), (0, True, True))
        self.assertEqual(self.query("SELECT * FROM position_snapshot"), [])
        self.assertEqual(self.query("SELECT validation_status FROM account_equity_daily")[0]
                         ["validation_status"], "valid")


if __name__ == "__main__":
    unittest.main()
