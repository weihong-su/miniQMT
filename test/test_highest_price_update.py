"""
专项测试：最高价更新机制（缓存历史高点 + 实时tick不缓存）
验证点：
1. 历史高点在TTL内复用缓存，避免频繁行情请求
2. 缓存过期后重新拉取历史高点
3. tick数据每次调用都会从接口获取（不缓存）
"""

import sys
import os
import time
import sqlite3
import threading
import unittest
import pandas as pd
from unittest.mock import patch, MagicMock

# 添加父目录到路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test.test_base import TestBase
from position_manager import PositionManager
from logger import get_logger

logger = get_logger("test_highest_price_update")


class TestHighestPriceUpdate(TestBase):
    """最高价更新机制专项测试"""

    def setUp(self):
        super().setUp()
        with patch.object(PositionManager, "start_sync_thread", return_value=None):
            self.pm = PositionManager()
        # 停止同步线程，避免后台影响测试
        self.pm.stop_sync_thread()

        # 清理内存持仓，确保用例隔离
        cursor = self.pm.memory_conn.cursor()
        cursor.execute("DELETE FROM positions")
        self.pm.memory_conn.commit()

        # 插入一条持仓到内存数据库
        stock_code = "000001.SZ"
        cost_price = 10.0
        open_date = "2026-02-01 09:30:00"
        cursor = self.pm.memory_conn.cursor()
        cursor.execute("""
            INSERT OR REPLACE INTO positions
            (stock_code, volume, available, cost_price, current_price,
             open_date, profit_triggered, highest_price, stop_loss_price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            stock_code, 1000, 1000, cost_price, cost_price,
            open_date, 0, cost_price, cost_price * (1 + 0.0)
        ))
        self.pm.memory_conn.commit()

        # 缩短缓存TTL，便于测试
        self.pm.history_high_cache_ttl = 1

        # 用独立 Mock 替换 data_manager 单例引用，防止其他 PM 线程的调用污染计数
        mock_dm = MagicMock()
        mock_dm.get_history_data_from_db.return_value = pd.DataFrame()
        mock_dm.download_history_data.return_value = pd.DataFrame()
        mock_dm.get_latest_data.return_value = {"high": 12.5, "lastPrice": 12.4}
        self.pm.data_manager = mock_dm

    def tearDown(self):
        try:
            self.pm.stop_sync_thread()
            self.pm.memory_conn.close()
        finally:
            super().tearDown()

    def test_history_cache_and_tick_no_cache(self):
        """
        验证：
        - 历史高点在TTL内使用缓存
        - 缓存过期后重新拉取历史数据
        - tick数据每次调用均实时获取
        """
        stock_code = "000001.SZ"

        # 历史高点模拟数据（11.5）
        history_df = pd.DataFrame({"high": [11.0, 11.5]})

        # mock_tick / mock_db 已在 setUp 中注册到 self.pm.data_manager（独立 Mock，与全局单例隔离）
        mock_tick = self.pm.data_manager.get_latest_data
        mock_history = self.pm.data_manager.download_history_data
        mock_history.return_value = history_df

        history_calls = mock_history.call_count
        tick_calls = mock_tick.call_count

        # 第一次调用：应拉取历史数据 + tick
        self.pm.update_all_positions_highest_price()
        self.assertEqual(mock_history.call_count - history_calls, 1, "首次应拉取历史数据")
        self.assertEqual(mock_tick.call_count - tick_calls, 1, "tick数据应实时获取")

        # 最高价应更新到tick高点 12.5
        cursor = self.pm.memory_conn.cursor()
        cursor.execute("SELECT highest_price FROM positions WHERE stock_code=?", (stock_code,))
        row = cursor.fetchone()
        self.assertIsNotNone(row, "持仓应存在")
        self.assertAlmostEqual(row[0], 12.5, places=2, msg="最高价应更新为tick高点")

        history_calls = mock_history.call_count
        tick_calls = mock_tick.call_count

        # TTL内再次调用：历史数据不应重复拉取，tick仍应获取
        self.pm.update_all_positions_highest_price()
        self.assertEqual(mock_history.call_count - history_calls, 0, "TTL内不应重复拉取历史数据")
        self.assertEqual(mock_tick.call_count - tick_calls, 1, "tick数据每次应实时获取")

        # 让缓存过期
        self.pm.history_high_cache[stock_code]["ts"] = time.time() - 2
        history_calls = mock_history.call_count
        tick_calls = mock_tick.call_count

        self.pm.update_all_positions_highest_price()
        self.assertEqual(mock_history.call_count - history_calls, 1, "缓存过期后应重新拉取历史数据")
        self.assertEqual(mock_tick.call_count - tick_calls, 1, "tick数据每次应实时获取")

        logger.info("最高价更新机制专项测试通过")

    def test_intraday_new_position_skips_unfinished_daily_history(self):
        """当天建仓且今日日线未完成时，不拉日线历史，直接用实时 high 校准最高价"""
        stock_code = "000001.SZ"
        cursor = self.pm.memory_conn.cursor()
        cursor.execute(
            "UPDATE positions SET open_date=?, highest_price=?, current_price=? WHERE stock_code=?",
            ("2026-07-23 13:25:00", 10.0, 10.0, stock_code),
        )
        self.pm.memory_conn.commit()
        self.pm.history_high_cache.clear()

        self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame()
        self.pm.data_manager.download_history_data.reset_mock()
        self.pm.data_manager.get_latest_data.return_value = {"high": 12.97, "lastPrice": 12.84}
        self.pm.data_manager._get_completed_history_end_date.return_value = "20260722"
        self.pm.data_manager._normalize_date_arg.return_value = "2026-07-22"

        self.pm.update_all_positions_highest_price()

        self.pm.data_manager.download_history_data.assert_not_called()
        self.pm.data_manager.get_latest_data.assert_called()

        cursor.execute("SELECT highest_price FROM positions WHERE stock_code=?", (stock_code,))
        row = cursor.fetchone()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row[0], 12.97, places=2)



class TestHighestPriceWriteSafety(unittest.TestCase):
    """真实内存库验证浮点噪音、版本通知与旧快照写回。"""

    def setUp(self):
        self.pm = PositionManager.__new__(PositionManager)
        self.pm.memory_conn = sqlite3.connect(":memory:")
        self.pm.memory_conn_lock = threading.RLock()
        self.pm.memory_conn.execute(
            "CREATE TABLE positions (stock_code TEXT PRIMARY KEY, highest_price REAL, "
            "open_date TEXT, last_update TEXT)")
        self.pm.memory_conn.execute(
            "INSERT INTO positions VALUES (?, ?, ?, ?)",
            ("001306", 72.07, "2026-11-20 14:43:45", "未更新"))
        self.pm.memory_conn.commit()
        self.pm.get_all_positions = self.positions
        self.pm.history_high_cache = {}
        self.pm.history_high_cache_ttl = 3600
        self.pm.data_manager = MagicMock()
        self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame({"high": [72.07]})
        self.pm._increment_data_version = MagicMock()
        self.trade_time = patch("position_manager.config.is_trade_time", return_value=False)
        self.trade_time.start()
        self.addCleanup(self.trade_time.stop)
        self.addCleanup(self.pm.memory_conn.close)

    def positions(self):
        with self.pm.memory_conn_lock:
            return pd.read_sql_query("SELECT * FROM positions", self.pm.memory_conn)

    def price(self):
        return self.pm.memory_conn.execute("SELECT highest_price FROM positions").fetchone()[0]

    def test_float_tail_does_not_write_or_log_unchanged_price(self):
        self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame(
            {"high": [72.07000000000001]})
        before = self.pm.memory_conn.total_changes
        with patch("position_manager.logger.info") as output:
            for _ in range(3):
                self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 72.07)
        self.assertEqual(self.pm.memory_conn.total_changes, before)
        self.pm._increment_data_version.assert_not_called()
        output.assert_not_called()

    def test_new_high_is_written_once_and_notifies_version(self):
        self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame({"high": [72.08]})
        with patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
            self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 72.08)
        self.pm._increment_data_version.assert_called_once_with()
        self.assertEqual(output.call_count, 1)

    def test_live_tick_tail_notifies_only_on_first_new_high(self):
        self.pm.data_manager.get_latest_data.return_value = {"high": 72.08000000000001}
        with patch("position_manager.config.is_trade_time", return_value=True), \
             patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
            self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 72.08)
        self.assertEqual(self.pm.data_manager.get_latest_data.call_count, 2)
        self.pm._increment_data_version.assert_called_once_with()
        self.assertEqual(output.call_count, 1)

    def test_stale_snapshot_cannot_lower_a_concurrent_new_high(self):
        def history(**kwargs):
            with self.pm.memory_conn_lock:
                self.pm.memory_conn.execute("UPDATE positions SET highest_price=75.12")
                self.pm.memory_conn.commit()
            return pd.DataFrame({"high": [73.52]})
        self.pm.data_manager.get_history_data_from_db.side_effect = history
        with patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 75.12)
        self.pm._increment_data_version.assert_not_called()
        output.assert_not_called()

    def test_concurrent_equal_high_does_not_emit_duplicate_change(self):
        def history(**kwargs):
            with self.pm.memory_conn_lock:
                self.pm.memory_conn.execute("UPDATE positions SET highest_price=73.52")
                self.pm.memory_conn.commit()
            return pd.DataFrame({"high": [73.52]})
        self.pm.data_manager.get_history_data_from_db.side_effect = history
        with patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 73.52)
        self.pm._increment_data_version.assert_not_called()
        output.assert_not_called()

    def test_removed_position_is_not_reported_as_updated(self):
        def history(**kwargs):
            with self.pm.memory_conn_lock:
                self.pm.memory_conn.execute("DELETE FROM positions")
                self.pm.memory_conn.commit()
            return pd.DataFrame({"high": [73.52]})
        self.pm.data_manager.get_history_data_from_db.side_effect = history
        with patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
        self.assertTrue(self.positions().empty)
        self.pm._increment_data_version.assert_not_called()
        output.assert_not_called()

    def test_nonfinite_or_negative_history_does_not_overwrite_price(self):
        for high in (float("inf"), float("-inf"), float("nan"), -1):
            with self.subTest(high=high):
                self.pm.history_high_cache.clear()
                self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame({"high": [high]})
                self.pm.data_manager.download_history_data.return_value = pd.DataFrame({"high": [high]})
                with patch("position_manager.logger.info") as output:
                    self.pm.update_all_positions_highest_price()
                self.assertEqual(self.price(), 72.07)
                self.pm._increment_data_version.assert_not_called()
                output.assert_not_called()

    def test_lower_history_keeps_existing_high(self):
        self.pm.data_manager.get_history_data_from_db.return_value = pd.DataFrame({"high": [70.5]})
        with patch("position_manager.logger.info") as output:
            self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 72.07)
        self.pm._increment_data_version.assert_not_called()
        output.assert_not_called()

    def test_null_high_is_initialized_and_notifies_version(self):
        self.pm.memory_conn.execute("UPDATE positions SET highest_price=NULL")
        self.pm.memory_conn.commit()
        self.pm.update_all_positions_highest_price()
        self.assertEqual(self.price(), 72.07)
        self.pm._increment_data_version.assert_called_once_with()
