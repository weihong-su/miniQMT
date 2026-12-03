"""
运行日志增强的轻量回归测试。

覆盖进程生命周期身份串、心跳状态行与资源指标、活跃网格会话统计、
日志文件切换、重复日志节流、以及最高价可见变化判断。
"""
import io
import logging
import os
import threading
import types
import unittest
from logging.handlers import RotatingFileHandler
from unittest.mock import patch

os.environ.setdefault("MINIQMT_LOG_FILE", "test/logs/test_runtime_logging.log")

import config
config.ENABLE_SIMULATION_MODE = True
config.DB_PATH = "data/trading_test.db"
config.LOG_FILE = "test/logs/test_runtime_logging.log"

import logger as logger_module
import main
import utils
from position_manager import _price_changed_at_display_precision


class TestRuntimeLogging(unittest.TestCase):
    def setUp(self):
        self._original_values = {
            "ENABLE_SIMULATION_MODE": config.ENABLE_SIMULATION_MODE,
            "ENABLE_AUTO_OPERATION": config.ENABLE_AUTO_OPERATION,
            "ENABLE_AUTO_TRADING": config.ENABLE_AUTO_TRADING,
            "ENABLE_GRID_TRADING": config.ENABLE_GRID_TRADING,
            "WEB_SERVER_PORT": config.WEB_SERVER_PORT,
        }

    def tearDown(self):
        for name, value in self._original_values.items():
            setattr(config, name, value)

    def test_heartbeat_status_lines_include_global_switch_and_active_grid_count(self):
        config.ENABLE_SIMULATION_MODE = False
        config.ENABLE_AUTO_OPERATION = True
        config.ENABLE_AUTO_TRADING = False
        config.ENABLE_GRID_TRADING = True

        status_line, grid_line = main._format_heartbeat_status_lines(2)

        self.assertIn("模式:实盘", status_line)
        self.assertIn("无人值守总开关:开启", status_line)
        self.assertIn("自动止盈:关闭", status_line)
        self.assertNotIn("自动网格", status_line)
        self.assertEqual("   自动网格:开启 | 活跃网格会话数:2", grid_line)

    def test_resource_line_reports_thread_count_and_memory(self):
        line = main._format_resource_line()

        self.assertIn(f"线程数:{threading.active_count()}", line)
        self.assertRegex(line, r"内存:RSS \d+MB / VMS \d+MB")

    def test_resource_line_reports_os_thread_count_and_handles(self):
        """OS 口径必须与 Python 口径同时出现：xtquant 的原生线程只在前者可见。"""
        line = main._format_resource_line()

        self.assertRegex(line, r"线程数:\d+\(OS \d+\) \| 句柄:\d+")

        stats = utils.process_resource_stats()
        self.assertIsNotNone(stats)
        # OS 线程必然不少于 Python 线程：每个 Thread 对象背后都有一条原生线程
        self.assertGreaterEqual(stats['os_threads'], threading.active_count())
        self.assertGreater(stats['handles'], 0)

    def test_resource_line_degrades_when_os_stats_unavailable(self):
        with patch("utils.process_resource_stats", return_value=None):
            line = main._format_resource_line()

        self.assertRegex(line, r"线程数:\d+ \|")
        self.assertNotIn("OS ", line)
        self.assertNotIn("句柄", line)

    def test_resource_line_degrades_when_memory_unavailable(self):
        with patch("utils.memory_usage", return_value=None):
            line = main._format_resource_line()

        self.assertIn("线程数:", line)
        self.assertIn("内存:获取失败", line)

    def test_active_grid_session_count_only_counts_enabled_active_sessions(self):
        grid_manager = types.SimpleNamespace(
            lock=threading.RLock(),
            sessions={
                "000001.SZ": types.SimpleNamespace(status="active", enabled=True),
                "000002.SZ": types.SimpleNamespace(status="active", enabled=False),
                "000003.SZ": types.SimpleNamespace(status="stopping", enabled=True),
            },
        )
        position_manager = types.SimpleNamespace(grid_manager=grid_manager)

        self.assertEqual(main._get_active_grid_session_count(position_manager), 1)

    def test_lifecycle_log_contains_runtime_identity(self):
        config.WEB_SERVER_PORT = 5007
        position_manager = types.SimpleNamespace(
            qmt_trader=types.SimpleNamespace(session_id=123456)
        )

        with patch.dict(os.environ, {"QMT_ACCOUNT_ID": "ACC_TEST"}), \
             patch.object(main.logger, "info") as mock_info:
            main._log_process_lifecycle("开始清理", position_manager)

        message = mock_info.call_args[0][0]
        self.assertIn("进程生命周期: 开始清理", message)
        self.assertIn("account_id=ACC_TEST", message)
        self.assertIn("port=5007", message)
        self.assertIn("session_id=123456", message)

    def test_set_log_file_replaces_main_file_handler(self):
        target = logger_module.set_log_file("test/logs/test_runtime_logging_route.log")
        file_handlers = [
            handler for handler in logger_module.logger.handlers
            if isinstance(handler, RotatingFileHandler)
        ]

        self.assertEqual(len(file_handlers), 1)
        self.assertEqual(
            os.path.abspath(file_handlers[0].baseFilename),
            os.path.abspath(target),
        )

    def test_price_changed_at_display_precision_suppresses_invisible_change(self):
        self.assertFalse(_price_changed_at_display_precision(8.7891, 8.7901))
        self.assertTrue(_price_changed_at_display_precision(8.79, 8.80))
        self.assertTrue(_price_changed_at_display_precision(None, 8.79))

    def test_heartbeat_logger_prints_stale_quotes_on_separate_line(self):
        from datetime import datetime
        from unittest.mock import Mock
        import pandas as pd

        fake_pm = types.SimpleNamespace(
            get_all_positions=Mock(return_value=pd.DataFrame()),
            get_account_info=Mock(return_value={"total_asset": 500000.0, "available": 280000.0}),
            get_sync_status=Mock(return_value={"age_seconds": 1.5, "duration_seconds": 0.01}),
            last_order_timeout_delay_seconds=0.0,
            grid_manager=None,
        )
        fake_dm = types.SimpleNamespace(
            format_market_health_summary=Mock(return_value="行情健康: QMT_IPC=healthy(100) | Tushare=idle"),
            format_stale_quote_summary=Mock(return_value="单股停顿: 001306.SZ(42次/最大301.2s)"),
        )
        stop_calls = [0]

        def fake_is_set():
            return stop_calls[0] > 0

        def fake_wait(_timeout):
            stop_calls[0] += 1
            return stop_calls[0] > 1

        fake_stop = types.SimpleNamespace(is_set=fake_is_set, wait=fake_wait)
        with patch.object(main, "stop_event", fake_stop), \
             patch.object(main, "system_start_time", datetime.now()), \
             patch.object(main, "get_position_manager", return_value=fake_pm), \
             patch.object(main, "get_data_manager", return_value=fake_dm), \
             patch.object(main, "_format_resource_line", return_value="   线程数:18"), \
             patch.object(main, "logger") as mock_log:
            main.heartbeat_logger()

        info_lines = [str(c.args[0]) for c in mock_log.info.call_args_list if c.args]
        health_idx = next(i for i, line in enumerate(info_lines) if "行情健康:" in line)
        stale_idx = next(i for i, line in enumerate(info_lines) if "单股停顿:" in line)
        self.assertEqual(stale_idx, health_idx + 1)
        self.assertNotIn("单股停顿", info_lines[health_idx])
        self.assertEqual(info_lines[stale_idx], "   单股停顿: 001306.SZ(42次/最大301.2s)")

        # 无单股停顿时不额外打印该行
        stop_calls[0] = 0
        fake_dm.format_stale_quote_summary.return_value = ""
        with patch.object(main, "stop_event", fake_stop), \
             patch.object(main, "system_start_time", datetime.now()), \
             patch.object(main, "get_position_manager", return_value=fake_pm), \
             patch.object(main, "get_data_manager", return_value=fake_dm), \
             patch.object(main, "_format_resource_line", return_value="   线程数:18"), \
             patch.object(main, "logger") as mock_log2:
            main.heartbeat_logger()

        info_lines2 = [str(c.args[0]) for c in mock_log2.info.call_args_list if c.args]
        self.assertTrue(any("行情健康:" in line for line in info_lines2))
        self.assertFalse(any("单股停顿" in line for line in info_lines2))


class TestLogThrottle(unittest.TestCase):
    """重复日志节流：持续性状态刷屏会喂大终端缓冲，2026-09-09 曾引发进程级故障。"""

    def setUp(self):
        logger_module.reset_log_throttle()
        self.log = logger_module.get_logger("throttle_test")
        self.records = []
        self.log.addHandler(_ListHandler(self.records))
        self.log.propagate = False

    def tearDown(self):
        self.log.handlers = []
        self.log.propagate = True
        logger_module.reset_log_throttle()

    def test_repeated_state_logs_only_once_within_window(self):
        for _ in range(1500):
            logger_module.log_throttled(
                self.log, logging.WARNING, "stop_loss_detect:300879",
                "300879 触发固定止损", interval=300
            )

        self.assertEqual(len(self.records), 1)
        self.assertEqual(self.records[0].getMessage(), "300879 触发固定止损")

    def test_suppressed_count_is_reported_when_window_expires(self):
        key = "available_zero_block:300879"
        logger_module.log_throttled(self.log, logging.WARNING, key, "阻断", interval=0)
        for _ in range(9):
            logger_module.log_throttled(self.log, logging.WARNING, key, "阻断", interval=300)
        # interval=0 让窗口立即到期，下一次应输出并带上抑制计数
        logger_module.log_throttled(self.log, logging.WARNING, key, "阻断", interval=0)

        self.assertEqual(len(self.records), 2)
        self.assertIn("期间重复 9 次未打印", self.records[1].getMessage())

    def test_different_keys_are_independent(self):
        logger_module.log_throttled(self.log, logging.WARNING, "k:300879", "A", interval=300)
        logger_module.log_throttled(self.log, logging.WARNING, "k:000001", "B", interval=300)

        self.assertEqual(len(self.records), 2)

    def test_reset_restores_immediate_output(self):
        """状态翻转（价格回到止损位上方、委托成交）后必须能立刻再报，否则节流会掩盖真实变化。"""
        key = "stop_loss_detect:300879"
        logger_module.log_throttled(self.log, logging.WARNING, key, "触发", interval=300)
        logger_module.log_throttled(self.log, logging.WARNING, key, "触发", interval=300)
        self.assertEqual(len(self.records), 1)

        logger_module.reset_log_throttle(key)
        logger_module.log_throttled(self.log, logging.WARNING, key, "触发", interval=300)

        self.assertEqual(len(self.records), 2)
        self.assertNotIn("期间重复", self.records[1].getMessage())

    def test_level_is_honoured(self):
        logger_module.log_throttled(self.log, logging.ERROR, "lvl", "错误", interval=300)

        self.assertEqual(self.records[0].levelno, logging.ERROR)


class _ListHandler(logging.Handler):
    def __init__(self, sink):
        super().__init__()
        self.sink = sink

    def emit(self, record):
        self.sink.append(record)


class TestConsoleRateLimit(unittest.TestCase):
    """控制台限速：无差别兜住未预见的突发刷屏，但绝不能削弱文件日志。"""

    def _make_handler(self, rate, burst, stream):
        handler = logger_module.SafeStreamHandler(stream)
        handler._rate = rate
        handler._burst = burst
        handler._tokens = burst
        handler.setFormatter(logging.Formatter("%(message)s"))
        return handler

    def _make_logger(self, name, handlers):
        log = logging.getLogger(name)
        log.setLevel(logging.INFO)
        log.handlers = list(handlers)
        log.propagate = False
        return log

    def test_file_output_is_never_throttled(self):
        """核心承诺：控制台被限速时，文件日志仍然一条不少。"""
        console = io.StringIO()
        file_records = []
        log = self._make_logger("rate_file", [
            self._make_handler(5.0, 10, console),
            _ListHandler(file_records),
        ])

        for i in range(200):
            log.info(f"line{i}")

        console_lines = [l for l in console.getvalue().split("\n") if l.strip()]
        self.assertEqual(len(file_records), 200)          # 文件侧完整
        self.assertLess(len(console_lines), 200)          # 控制台被截断
        self.assertGreaterEqual(len(console_lines), 10)   # 但突发额度已用满

    def test_burst_capacity_absorbs_startup_peak(self):
        """启动瞬间实测约 140 行/秒，默认 burst 必须容得下，否则会误伤启动日志。"""
        console = io.StringIO()
        log = self._make_logger("rate_burst", [
            self._make_handler(config.CONSOLE_LOG_RATE, config.CONSOLE_LOG_BURST, console)
        ])

        for i in range(140):
            log.info(f"startup{i}")

        console_lines = [l for l in console.getvalue().split("\n") if l.strip()]
        self.assertEqual(len(console_lines), 140)
        self.assertNotIn("控制台限速", console.getvalue())

    def test_suppressed_total_is_reported_after_refill(self):
        console = io.StringIO()
        # 补充速率取极小值并手动回填令牌，避免依赖 sleep——按真实速率补充时，
        # 循环自身的耗时会让抑制条数随机波动，测试会 flaky
        handler = self._make_handler(0.0001, 5, console)
        log = self._make_logger("rate_report", [handler])

        for i in range(25):
            log.info("flood")
        handler._tokens = 5
        log.info("recovered")

        text = console.getvalue()
        self.assertIn("[控制台限速] 已抑制 20 条控制台输出", text)
        self.assertIn("recovered", text)

    def test_rate_zero_disables_throttling(self):
        console = io.StringIO()
        log = self._make_logger("rate_off", [self._make_handler(0, 1, console)])

        for i in range(500):
            log.info("x")

        self.assertEqual(len([l for l in console.getvalue().split("\n") if l.strip()]), 500)


class TestSpinnerInterval(unittest.TestCase):
    def test_spinner_uses_configured_interval(self):
        """spinner 是本进程写 stdout 最频繁的来源，频率直接决定终端泄漏速度。"""
        self.assertEqual(config.SPINNER_INTERVAL, 1.0)

        waits = []
        stop = main._spinner_stop

        class _Recorder:
            def is_set(self_inner):
                return len(waits) >= 3

            def wait(self_inner, timeout):
                waits.append(timeout)
                return False

        with patch.object(main, "_spinner_stop", _Recorder()), \
             patch.object(main.sys, "stdout", io.StringIO()):
            main._spinner_worker()

        self.assertEqual(waits, [1.0, 1.0, 1.0])
        self.assertIs(main._spinner_stop, stop)  # patch 已还原


if __name__ == "__main__":
    unittest.main()
