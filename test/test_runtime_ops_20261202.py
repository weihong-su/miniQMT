"""2026-12-02 运行日志审查优化回归测试（P1-1 ~ P3-2）。"""
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
from dataclasses import asdict
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pandas as pd

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
_IPC_DIR = os.path.join(_ROOT, "qmt-trader")
if _IPC_DIR not in sys.path:
    sys.path.insert(0, _IPC_DIR)

import config
import data_manager as dm_mod
import logger as log_mod
import premarket_sync
from grid_database import DatabaseManager
from grid_trading_manager import GridSession, GridTradingManager, PriceTracker
from position_manager import PositionManager


class TestGridInvestmentLedgerConsistency(unittest.TestCase):
    """P1-1: 网格运行时卖出 current_investment 与 LIFO 账本 open_cost 口径一致。"""

    def setUp(self):
        self._orig_sim = config.ENABLE_SIMULATION_MODE
        config.ENABLE_SIMULATION_MODE = True
        self.db = DatabaseManager(":memory:")
        self.db.init_grid_tables()
        self.pm = Mock()
        self.pm._increment_data_version = Mock()
        self.executor = Mock()
        self.manager = GridTradingManager(
            db_manager=self.db,
            position_manager=self.pm,
            trading_executor=self.executor,
        )

    def tearDown(self):
        config.ENABLE_SIMULATION_MODE = self._orig_sim
        self.db.close()

    def _make_session(self, stock_code="001306.SZ", max_investment=40000.0, current_investment=0.0):
        session = GridSession(
            id=None,
            stock_code=stock_code,
            status="active",
            center_price=60.15,
            current_center_price=55.70,
            price_interval=0.04,
            position_ratio=0.25,
            callback_ratio=0.004,
            max_investment=max_investment,
            current_investment=current_investment,
            start_time=datetime.now(),
            end_time=datetime.now() + timedelta(days=14),
        )
        session.id = self.db.create_grid_session(asdict(session))
        self.manager.sessions[stock_code] = session
        self.manager.trackers[session.id] = PriceTracker(session_id=session.id, last_price=55.70)
        return session

    def test_profitable_sell_matches_lifo_open_cost_with_zero_rebuild_drift(self):
        """复现 2026-12-01/02 session 39：盈利卖出后 current_investment == open_cost，盘前重建零漂移。"""
        session = self._make_session()
        sig_b1 = {"stock_code": session.stock_code, "grid_level": 55.70}
        sig_b2 = {"stock_code": session.stock_code, "grid_level": 53.58}
        sig_s1 = {"stock_code": session.stock_code, "grid_level": 56.16}

        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig_b1, "BUY", 55.70, 200, "B1"))
        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig_b2, "BUY", 53.58, 100, "B2"))
        # 此时两笔未平成本 = 200*55.70 + 100*53.58 = 16498.0
        self.assertAlmostEqual(session.current_investment, 16498.0, places=2)

        # 卖出 200 股 @ 56.16（LIFO 匹配 100@53.58 + 100@55.70 = 10928，实现盈利 304）
        # 剩余未平仓应为 100@55.70 = 5570.0（旧 bug 会算出 16498 - 11232 = 5266.0，少算 304）
        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig_s1, "SELL", 56.16, 200, "S1"))
        self.assertAlmostEqual(session.current_investment, 5570.0, places=2)
        db_row = self.db.get_grid_session(session.id)
        self.assertAlmostEqual(db_row["current_investment"], 5570.0, places=2)

        # 重建账本后零漂移
        rebuilt = self.db.rebuild_grid_ledger_for_session(session.id)
        self.assertAlmostEqual(rebuilt["current_investment"], session.current_investment, places=2)
        self.assertAlmostEqual(rebuilt["realized_pnl"], 304.0, places=2)

    def test_loss_sell_releases_lifo_buy_cost_not_lower_sell_amount(self):
        """亏损卖出时也按买入成本释放占用，不会多占预算。"""
        session = self._make_session(stock_code="000001.SZ", max_investment=10000.0)
        sig = {"stock_code": session.stock_code, "grid_level": 10.0}
        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig, "BUY", 10.0, 200, "B1"))
        self.assertAlmostEqual(session.current_investment, 2000.0, places=2)

        # 9.0 亏损卖出 100 股，剩余 100@10.0 = 1000.0（旧逻辑会算出 2000 - 900 = 1100.0）
        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig, "SELL", 9.0, 100, "S1"))
        self.assertAlmostEqual(session.current_investment, 1000.0, places=2)
        rebuilt = self.db.rebuild_grid_ledger_for_session(session.id)
        self.assertAlmostEqual(rebuilt["current_investment"], 1000.0, places=2)

    def test_unmatched_base_position_sell_keeps_legacy_fallback(self):
        """无买入批次仅卖底仓时，维持原有 max(0, current - amount) 语义不回归。"""
        session = self._make_session(stock_code="000001.SZ", max_investment=10000.0, current_investment=5000.0)
        sig = {"stock_code": session.stock_code, "grid_level": 10.5}
        self.assertTrue(self.manager._record_confirmed_grid_trade(session, sig, "SELL", 10.5, 200, "S_BASE"))
        self.assertAlmostEqual(session.current_investment, 2900.0, places=2)


class TestQmtExecutorSnapshotBackoffAndVbaStyle(unittest.TestCase):
    """P1-2: 大 QMT 执行器连续快照失败退避冷却 + VBA 大小写记忆 + 纯 ASCII 守卫。"""

    def setUp(self):
        from test.test_qmt_ipc_executor import _ExecBase, ex
        self.harness = _ExecBase()
        self.harness.setUp()
        self.addCleanup(self.harness.tearDown)
        self.addCleanup(self.harness.doCleanups)
        self.ex = ex
        for name in ("_SNAPSHOT_FAILURES", "_VBA_QUERY_STYLE", "_EXPORT_STATE", "_LAST_SNAPSHOT_ATTEMPT"):
            p = patch.object(ex, name, {})
            p.start()
            self.addCleanup(p.stop)

    def test_consecutive_snapshot_failures_trigger_backoff_and_recover(self):
        acc = self.harness.acc
        with patch.object(self.ex, "_write_snapshot", return_value=False), \
             patch.object(self.ex, "SNAPSHOT_FAIL_BACKOFF_THRESHOLD", 3), \
             patch.object(self.ex, "SNAPSHOT_FAIL_BACKOFF_SEC", 300), \
             patch.object(self.ex, "SNAPSHOT_INTERVAL_SEC", 30):
            for _ in range(3):
                self.assertFalse(self.ex.write_snapshot(acc))
            # 进入退避：即使超过 30 秒常规间隔也不触发
            self.ex._LAST_SNAPSHOT_ATTEMPT[acc["account_id"]] = time.time() - 60
            self.assertFalse(self.ex._snapshot_due(acc))

            # 退避到期后允许探测
            self.ex._SNAPSHOT_FAILURES[str(acc["account_id"])]["next_attempt_at"] = time.time() - 1
            self.assertTrue(self.ex._snapshot_due(acc))

        # 成功后清除退避计数
        with patch.object(self.ex, "_write_snapshot", return_value=True):
            self.assertTrue(self.ex.write_snapshot(acc))
        self.assertNotIn(str(acc["account_id"]), self.ex._SNAPSHOT_FAILURES)

    def test_vba_query_style_cached_after_lowercase_success(self):
        acc = self.harness.acc
        calls = []

        def fake_gtdd(aid, atype, kind):
            calls.append((atype, kind))
            if kind == "ACCOUNT":
                return []
            if kind == "account":
                return [types.SimpleNamespace(
                    m_strAccountID=aid, m_dTotalAsset=100000.0, m_dAvailable=100000.0, m_dFrozen=0.0
                )]
            if kind == "position":
                return []
            return None

        with patch.object(self.ex, "_get_vba_reader", return_value=fake_gtdd):
            self.assertTrue(self.ex.write_snapshot(acc))
            self.assertEqual(self.ex._VBA_QUERY_STYLE.get(str(acc["account_id"])), "lower")
            calls.clear()
            # 第二次直接命中 lower，不再先查失败的 UPPER
            self.assertTrue(self.ex.write_snapshot(acc))
            self.assertEqual(calls, [("stock", "account"), ("stock", "position")])

    def test_executor_source_remains_pure_ascii(self):
        path = os.path.join(_IPC_DIR, "QMT_trade_executor.py")
        raw = open(path, "rb").read()
        non_ascii = [b for b in raw if b >= 128]
        self.assertEqual(non_ascii, [], "QMT_trade_executor.py 必须保持纯 ASCII")


class TestIpcReadLinearBackoffRetry(unittest.TestCase):
    """P2-1: IPC 快照读取线性退避重试。"""

    def test_transient_permission_error_linear_backoff_and_recovery(self):
        from qmt_ipc_data import read_snapshot
        tmp = tempfile.mkdtemp(prefix="ipc_retry_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        status_dir = os.path.join(tmp, "status")
        os.makedirs(status_dir, exist_ok=True)
        path = os.path.join(status_dir, "quotes.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({
                "account_id": "ACC1",
                "timestamp": datetime.now().isoformat(),
                "quotes": {"000001.SZ": {"lastPrice": 10.0}},
            }, f)

        real_open = open
        real_sleep = time.sleep
        caller_tid = threading.get_ident()
        attempts = [0]

        def flaky_open(file, *args, **kwargs):
            if threading.get_ident() == caller_tid and str(file) == path and attempts[0] < 3:
                attempts[0] += 1
                raise PermissionError(13, "Permission denied")
            return real_open(file, *args, **kwargs)

        sleeps = []

        def scoped_sleep(sec):
            if threading.get_ident() == caller_tid:
                sleeps.append(sec)
            else:
                real_sleep(sec)

        with patch("builtins.open", side_effect=flaky_open), \
             patch("qmt_ipc_data.time.sleep", side_effect=scoped_sleep):
            snap = read_snapshot(tmp, "ACC1", "quotes.json", 15.0)

        self.assertEqual(snap["account_id"], "ACC1")
        self.assertEqual(len(sleeps), 3)
        base = config.QMT_IPC_READ_RETRY_DELAY_SECONDS
        self.assertAlmostEqual(sleeps[0], base * 1, places=6)
        self.assertAlmostEqual(sleeps[1], base * 2, places=6)
        self.assertAlmostEqual(sleeps[2], base * 3, places=6)


class TestIpcStaleQuoteHealthIsolationAndGrace(unittest.TestCase):
    """P2-2: 单股停顿不扣通道健康分、统计真实拦截与最大年龄、开盘切换宽限期降级。"""

    def _make_ipc_adapter(self, tmp, acc="ACC1", quote_age=25.0):
        from qmt_ipc_data import QmtIpcDataAdapter
        status_dir = os.path.join(tmp, acc, "status")
        os.makedirs(status_dir, exist_ok=True)
        now = time.time()
        with open(os.path.join(status_dir, "quotes.json"), "w", encoding="utf-8") as f:
            json.dump({
                "account_id": acc,
                "timestamp": datetime.fromtimestamp(now).isoformat(),
                "quotes": {
                    "001306.SZ": {"lastPrice": 55.08, "time": int((now - quote_age) * 1000)},
                    "603466.SH": {"lastPrice": 16.68, "time": int(now * 1000)},
                },
            }, f)
        with patch.object(config, "QMT_IPC_ROOT", tmp):
            return QmtIpcDataAdapter(account=acc)

    def test_single_stock_quote_expired_rejects_trade_without_penalizing_health(self):
        tmp = tempfile.mkdtemp(prefix="ipc_stale_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        adapter = self._make_ipc_adapter(tmp, quote_age=25.0)
        dm = dm_mod.DataManager.__new__(dm_mod.DataManager)
        dm.xt = adapter
        dm.market_health = dm_mod.MarketDataHealthTracker()
        dm._quote_snapshot_lock = threading.Lock()
        dm._quote_snapshots = {}

        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "is_continuous_trade_time", return_value=True), \
             patch.object(config, "MARKET_HEALTH_MIN_EVENTS", 3):
            # 先有 3 次 603466 正常成功建立通道分
            for _ in range(3):
                q = dm.get_latest_data("603466")
                self.assertIsNotNone(q)
            # 连续 5 次 001306 单股 quote_expired（文件本身新鲜）
            for _ in range(5):
                self.assertIsNone(dm.get_latest_data("001306"))

        # 通道分数保持 100，不被冷门股单股停顿污染
        source_score = dm.market_health.get_score(source="QMT_IPC")
        self.assertEqual(source_score["score"], 100)
        self.assertEqual(source_score["failure_count"], 0)
        # 仍保留 001306 的最后拒绝原因
        stock_score = dm.market_health.get_score(source="QMT_IPC", stock_code="001306.SZ")
        self.assertEqual(stock_score["last_reason"], "quote_expired")
        # 停顿统计精确累计
        snap = dm.market_health.snapshot()
        stale = snap["stale_quotes"]["001306.SZ"]
        self.assertEqual(stale["reject_count"], 5)
        self.assertGreaterEqual(stale["max_age_seconds"], 25.0)
        # 心跳摘要：行情健康与单股停顿拆分为独立行，避免行情健康一行过长
        summary = dm.market_health.format_summary()
        self.assertIn("QMT_IPC=healthy(100)", summary)
        self.assertNotIn("单股停顿", summary)
        stale_summary = dm.format_stale_quote_summary()
        self.assertIn("单股停顿: 001306.SZ(5次", stale_summary)

        empty_tracker = dm_mod.MarketDataHealthTracker()
        self.assertEqual(empty_tracker.format_stale_quote_summary(), "")

    def test_snapshot_unavailable_still_counts_as_channel_failure(self):
        tmp = tempfile.mkdtemp(prefix="ipc_unavail_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        from qmt_ipc_data import QmtIpcDataAdapter
        with patch.object(config, "QMT_IPC_ROOT", tmp):
            adapter = QmtIpcDataAdapter(account="ACC1")
        dm = dm_mod.DataManager.__new__(dm_mod.DataManager)
        dm.xt = adapter
        dm.market_health = dm_mod.MarketDataHealthTracker()

        with patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "MARKET_HEALTH_MIN_EVENTS", 3):
            for _ in range(3):
                self.assertIsNone(dm.get_latest_data("001306"))

        score = dm.market_health.get_score(source="QMT_IPC")
        self.assertEqual(score["failure_count"], 3)
        self.assertLess(score["score"], 40)

    def test_session_transition_grace_period_helper(self):
        with patch("trade_calendar.is_trading_day", return_value=True):
            self.assertTrue(config.is_session_transition_grace_period(datetime(2026, 12, 2, 9, 30, 0), 10))
            self.assertTrue(config.is_session_transition_grace_period(datetime(2026, 12, 2, 9, 30, 10), 10))
            self.assertFalse(config.is_session_transition_grace_period(datetime(2026, 12, 2, 9, 30, 11), 10))
            self.assertFalse(config.is_session_transition_grace_period(datetime(2026, 12, 2, 9, 29, 59), 10))
            self.assertTrue(config.is_session_transition_grace_period(datetime(2026, 12, 2, 13, 0, 5), 10))
            self.assertFalse(config.is_session_transition_grace_period(datetime(2026, 12, 2, 13, 0, 15), 10))

    def test_monitor_downgrades_quote_expired_log_in_transition_grace(self):
        from test.test_ipc_full_chain import TestIpcRuntimeDiagnostics
        harness = TestIpcRuntimeDiagnostics()
        try:
            pm = harness._manager()
            pm.data_manager.get_latest_data.return_value = None
            pm.data_manager.xt.get_quote_status.return_value = dict(
                reason="quote_expired", message="报价来源时间过期",
                quote_asof=1796174700000, quote_age_seconds=300.4, max_age_seconds=15.0,
                exported_at="2026-12-02T09:29:59.257465",
            )
            with patch.object(config, "is_session_transition_grace_period", return_value=True):
                log = harness._run(pm, 2)
            # 过渡期内走 DEBUG(10)，且仍严格跳过信号检测
            self.assertEqual(log.log.call_args.args[0], 10)
            pm._detect_and_enqueue_dynamic_signal.assert_not_called()
        finally:
            harness.doCleanups()

    def test_monitor_downgrades_single_stock_silence_to_debug(self):
        """文件新鲜、仅单股源时间静默（冷门股常态）降为 DEBUG，仍严格跳过信号检测。"""
        from test.test_ipc_full_chain import TestIpcRuntimeDiagnostics
        harness = TestIpcRuntimeDiagnostics()
        try:
            pm = harness._manager()
            pm.data_manager.get_latest_data.return_value = None
            pm.data_manager.xt.get_quote_status.return_value = dict(
                reason="quote_expired", message="报价来源时间过期",
                quote_asof=1796264922000, quote_age_seconds=17.87, max_age_seconds=15.0,
                exported_at="2026-12-03T10:28:59.844004",
            )
            with patch.object(config, "is_session_transition_grace_period", return_value=False):
                log = harness._run(pm, 3)
            self.assertEqual(log.log.call_args.args[0], logging.DEBUG)
            self.assertIn("000001", str(log.log.call_args))
            pm._detect_and_enqueue_dynamic_signal.assert_not_called()
        finally:
            harness.doCleanups()

    def test_monitor_keeps_warning_when_snapshot_unavailable(self):
        """quotes.json 不可用/快照失效是真实故障，必须保持 WARNING。"""
        from test.test_ipc_full_chain import TestIpcRuntimeDiagnostics
        harness = TestIpcRuntimeDiagnostics()
        try:
            pm = harness._manager()
            pm.data_manager.get_latest_data.return_value = None
            pm.data_manager.xt.get_quote_status.return_value = dict(
                reason="snapshot_unavailable", message="IPC 行情快照不可用",
                quote_asof=None, quote_age_seconds=None, max_age_seconds=None,
                exported_at=None, detail="quotes.json 不可用",
            )
            with patch.object(config, "is_session_transition_grace_period", return_value=False):
                log = harness._run(pm, 3)
            self.assertEqual(log.log.call_args.args[0], logging.WARNING)
            pm._detect_and_enqueue_dynamic_signal.assert_not_called()
        finally:
            harness.doCleanups()


class TestPremarketIpcOpenSnapshotWait(unittest.TestCase):
    """P2-3: 盘前开盘快照等待 >=09:25 账户快照，避免跨集合竞价定盘边界错位。"""

    def test_waits_for_post_auction_snapshot_then_takes_once(self):
        import settlement_db
        snaps = [
            {"timestamp": "2026-12-02 09:24:49", "account_id": "25105132"},
            {"timestamp": "2026-12-02 09:25:06", "account_id": "25105132"},
        ]
        pm = types.SimpleNamespace(
            qmt_trader=types.SimpleNamespace(
                position_snapshot_valid=True,
                _read_account_snapshot=Mock(side_effect=snaps),
            )
        )
        times = [
            datetime(2026, 12, 2, 9, 25, 5),   # _take_open_snapshot_with_retry start
            datetime(2026, 12, 2, 9, 25, 5),   # wait deadline calc
            datetime(2026, 12, 2, 9, 25, 5),   # wait loop remaining
            datetime(2026, 12, 2, 9, 25, 7),   # after take_snapshot
        ]
        real_sleep = time.sleep
        caller_tid = threading.get_ident()
        sleeps = []

        def scoped_sleep(sec):
            if threading.get_ident() == caller_tid:
                sleeps.append(sec)
            else:
                real_sleep(sec)

        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "PREMARKET_IPC_OPEN_SNAPSHOT_WAIT_SECONDS", 35.0), \
             patch.object(config, "PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS", 2.0), \
             patch.object(premarket_sync, "datetime") as clock, \
             patch.object(premarket_sync.time, "sleep", side_effect=scoped_sleep), \
             patch.object(settlement_db, "take_snapshot", return_value=(3, True)) as take:
            clock.now.side_effect = times
            result = premarket_sync._take_open_snapshot_with_retry(pm)

        self.assertEqual(result, (3, True, True))
        self.assertEqual(take.call_count, 1)
        self.assertEqual(len(sleeps), 1)
        self.assertEqual(pm.qmt_trader._read_account_snapshot.call_count, 2)

    def test_wait_times_out_gracefully_and_still_takes_snapshot(self):
        import settlement_db
        pm = types.SimpleNamespace(
            qmt_trader=types.SimpleNamespace(
                position_snapshot_valid=True,
                _read_account_snapshot=Mock(return_value={"timestamp": "2026-12-02 09:24:49"}),
            )
        )
        times = [
            datetime(2026, 12, 2, 9, 25, 5),
            datetime(2026, 12, 2, 9, 25, 5),
            datetime(2026, 12, 2, 9, 25, 5),
            datetime(2026, 12, 2, 9, 25, 41),  # 超过 35 秒上限
            datetime(2026, 12, 2, 9, 25, 41),
        ]
        real_sleep = time.sleep
        caller_tid = threading.get_ident()
        sleeps = []

        def scoped_sleep(sec):
            if threading.get_ident() == caller_tid:
                sleeps.append(sec)
            else:
                real_sleep(sec)

        with patch.object(config, "ENABLE_SIMULATION_MODE", False), \
             patch.object(config, "ENABLE_QMT_IPC_FALLBACK", True), \
             patch.object(config, "PREMARKET_IPC_OPEN_SNAPSHOT_WAIT_SECONDS", 35.0), \
             patch.object(config, "PREMARKET_IPC_OPEN_SNAPSHOT_POLL_SECONDS", 2.0), \
             patch.object(premarket_sync, "datetime") as clock, \
             patch.object(premarket_sync.time, "sleep", side_effect=scoped_sleep), \
             patch.object(settlement_db, "take_snapshot", return_value=(3, True)) as take:
            clock.now.side_effect = times
            result = premarket_sync._take_open_snapshot_with_retry(pm)

        self.assertEqual(result, (3, True, True))
        self.assertEqual(take.call_count, 1)
        self.assertEqual(len(sleeps), 1)


class TestLogCleanupProtectionAndErrorHandling(unittest.TestCase):
    """P3-1: 零点日志清理保护活动主日志文件，占用错误降级 WARNING 且不截断。"""

    def test_clean_old_logs_protects_active_files_and_deletes_old_rotated(self):
        tmp = tempfile.mkdtemp(prefix="log_clean_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        logs_dir = os.path.join(tmp, "logs")
        os.makedirs(logs_dir, exist_ok=True)
        old_ts = time.time() - 40 * 86400

        files = [
            "miniqmt_autobuy.log",
            "qmt_trading.log",
            "account_25105132.log",
            "account_25105132.log.1",
            "miniqmt_autobuy.log.1",
        ]
        for fn in files:
            fp = os.path.join(logs_dir, fn)
            with open(fp, "w", encoding="utf-8") as f:
                f.write("old")
            os.utime(fp, (old_ts, old_ts))

        old_cwd = os.getcwd()
        os.chdir(tmp)
        try:
            with patch.object(log_mod, "logger") as mock_log:
                log_mod.clean_old_logs(days=30)
        finally:
            os.chdir(old_cwd)

        # 活动主日志保留
        self.assertTrue(os.path.exists(os.path.join(logs_dir, "miniqmt_autobuy.log")))
        self.assertTrue(os.path.exists(os.path.join(logs_dir, "qmt_trading.log")))
        self.assertTrue(os.path.exists(os.path.join(logs_dir, "account_25105132.log")))
        # 过期轮转日志已删除
        self.assertFalse(os.path.exists(os.path.join(logs_dir, "account_25105132.log.1")))
        self.assertFalse(os.path.exists(os.path.join(logs_dir, "miniqmt_autobuy.log.1")))
        mock_log.error.assert_not_called()

    def test_clean_old_logs_warns_without_truncation_on_winerror_32(self):
        tmp = tempfile.mkdtemp(prefix="log_lock_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        logs_dir = os.path.join(tmp, "logs")
        os.makedirs(logs_dir, exist_ok=True)
        target = os.path.join(logs_dir, "miniqmt_autobuy.log.1")
        with open(target, "w", encoding="utf-8") as f:
            f.write("locked")
        old_ts = time.time() - 40 * 86400
        os.utime(target, (old_ts, old_ts))

        full_err = "[WinError 32] 另一个程序正在使用此文件，进程无法访问完整错误信息校验"
        old_cwd = os.getcwd()
        os.chdir(tmp)
        try:
            with patch("logger.os.remove", side_effect=PermissionError(13, full_err)), \
                 patch.object(log_mod, "logger") as mock_log:
                log_mod.clean_old_logs(days=30)
        finally:
            os.chdir(old_cwd)

        mock_log.error.assert_not_called()
        mock_log.warning.assert_called_once()
        warn_msg = str(mock_log.warning.call_args)
        self.assertIn("miniqmt_autobuy.log.1", warn_msg)
        self.assertIn("完整错误信息校验", warn_msg)


class TestSlippageRoundingAndHighestPriceLogDedup(unittest.TestCase):
    """P3-2: 滑点价格精度规范化 + 最高价更新日志去重。"""

    def test_select_slippage_rounds_cleanly_without_float_tail(self):
        from _qmt_trader_base import select_slippage
        from easy_qmt_trader import easy_qmt_trader

        # 实盘曾出现 17.54 - 0.01 = 17.529999999999998 与 16.78 + 0.01 = 16.790000000000003
        self.assertEqual(str(select_slippage("603466.SH", 17.54, "sell", 0.01)), "17.53")
        self.assertEqual(str(select_slippage("603466.SH", 16.78, "buy", 0.01)), "16.79")
        # ETF / 可转债 3 位精度
        self.assertEqual(str(select_slippage("510050.SH", 2.345, "buy", 0.01)), "2.346")
        self.assertEqual(str(select_slippage("110053.SH", 112.345, "sell", 0.01)), "112.344")

        trader = easy_qmt_trader.__new__(easy_qmt_trader)
        trader.slippage = 0.01
        self.assertEqual(str(trader.select_slippage("603466.SH", 17.54, "sell")), "17.53")
        self.assertEqual(str(trader.select_slippage("603466.SH", 16.78, "buy")), "16.79")
        self.assertEqual(str(trader.select_slippage("510050.SH", 2.345, "buy")), "2.346")

        # 实盘 IPC 实际走的 QmtIpcTrader.select_slippage 覆盖了基类实现，必须同样取整
        from qmt_ipc_trader import QmtIpcTrader
        ipc = QmtIpcTrader.__new__(QmtIpcTrader)
        ipc.slippage = 0.01
        self.assertEqual(str(ipc.select_slippage("603466.SH", 16.03, "buy")), "16.04")
        self.assertEqual(str(ipc.select_slippage("603466.SH", 17.54, "sell")), "17.53")
        self.assertEqual(str(ipc.select_slippage("510050.SH", 2.345, "buy")), "2.346")

    def test_update_position_logs_highest_price_change_once(self):
        pm = PositionManager.__new__(PositionManager)
        pm.memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
        pm.memory_conn_lock = threading.RLock()
        pm.signal_lock = threading.RLock()
        pm.data_version = 0
        pm.positions_cache = None
        pm.last_position_update_time = 0
        pm._increment_data_version = Mock()
        self.addCleanup(pm.memory_conn.close)

        cursor = pm.memory_conn.cursor()
        cursor.execute("""
            CREATE TABLE positions (
                stock_code TEXT PRIMARY KEY,
                stock_name TEXT,
                volume INTEGER,
                available INTEGER,
                cost_price REAL,
                base_cost_price REAL,
                current_price REAL,
                market_value REAL,
                profit_ratio REAL,
                last_update TEXT,
                open_date TEXT,
                profit_triggered INTEGER DEFAULT 0,
                highest_price REAL,
                stop_loss_price REAL
            )
        """)
        cursor.execute("""
            INSERT INTO positions
            (stock_code, stock_name, volume, available, cost_price, base_cost_price,
             current_price, market_value, open_date, profit_triggered, highest_price, stop_loss_price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, ("603466", "风语筑", 2400, 2400, 16.48, 16.48, 17.11, 41064.0,
              "2026-12-01 14:31:41", 0, 17.11, 15.33))
        pm.memory_conn.commit()

        with patch("position_manager.logger") as mock_log:
            pm.update_position(
                stock_code="603466",
                volume=2400,
                cost_price=16.48,
                available=2400,
                current_price=17.26,
                highest_price=17.26,
                profit_triggered=False,
                open_date="2026-12-01 14:31:41",
            )

        info_msgs = [str(c.args[0]) for c in mock_log.info.call_args_list if c.args]
        high_msgs = [m for m in info_msgs if "最高价" in m]
        self.assertEqual(len(high_msgs), 1, f"最高价变化应仅记 1 条 INFO，实际: {high_msgs}")
        self.assertIn("17.11 -> 17.26", high_msgs[0])


if __name__ == "__main__":
    unittest.main()
