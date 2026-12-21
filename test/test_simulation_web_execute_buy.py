#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
L2 — Web API 模拟买入端到端测试

打通 POST /api/actions/execute_buy 的完整链路，不 mock 中间层：

    web_server.execute_buy
      → Methods.add_xt_suffix          代码后缀格式化（模拟模式加后缀）
      → trading_strategy.manual_buy    ENABLE_ALLOW_BUY 门控 + M_simu 策略标识
      → trading_executor.buy_stock     模拟旁路（跳过 qmt_trader / 无视交易时间）
      → position_manager.simulate_buy_position

隔离：import web_server 前把 xtquant 系模块塞成 MagicMock；
只写 data/trading_test.db 与 :memory:，不发真实 HTTP 到 5000/5001/8888。
"""

import os
import sys
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

os.environ.setdefault("MINIQMT_DISABLE_DOTENV", "1")

# ---------------------------------------------------------------------------
# import web_server 之前临时把迅投库替换成 MagicMock，避免首次导入时
# 触碰真实行情/交易服务；import 完成后立刻还原。
#
# ⚠️ 必须在模块顶层就还原，不能拖到 tearDownModule：
# run_integration_regression_tests.py 会先 __import__ 全部测试模块、
# 之后才开始跑用例。若在此期间把 sys.modules['easy_qmt_trader'] 留成
# MagicMock，其他模块（如 test_trader_callback 的
# `patch("easy_qmt_trader.XtQuantTrader")`）就会 patch 到 Mock 上，
# 导致跨模块串扰。
# ---------------------------------------------------------------------------
_MOCKED_MODULE_NAMES = [
    'xtquant', 'xtquant.xtdata', 'xtquant.xttrader', 'xtquant.xttype',
    'easy_qmt_trader',
]
_orig_sys_modules = {k: sys.modules[k] for k in _MOCKED_MODULE_NAMES
                     if k in sys.modules}
for _mod in _MOCKED_MODULE_NAMES:
    sys.modules[_mod] = MagicMock()

try:
    import config

    config.ENABLE_SIMULATION_MODE = True
    config.DB_PATH = "data/trading_test.db"

    import web_server
    from position_manager import PositionManager
    from trading_executor import TradingExecutor
    from strategy import TradingStrategy
finally:
    for _name in _MOCKED_MODULE_NAMES:
        if _name in _orig_sys_modules:
            sys.modules[_name] = _orig_sys_modules[_name]
        else:
            sys.modules.pop(_name, None)

BUY_FEE_RATE = 0.0003


class TestWebExecuteBuySimulation(unittest.TestCase):
    """L2-01 ~ L2-10"""

    @classmethod
    def setUpClass(cls):
        cls._orig_db_path = config.DB_PATH
        cls._orig_token = config.WEB_API_TOKEN
        # 关闭 token 校验，本用例聚焦买入链路而非鉴权
        config.WEB_API_TOKEN = ''
        web_server.app.config['TESTING'] = True

    @classmethod
    def tearDownClass(cls):
        config.DB_PATH = cls._orig_db_path
        config.WEB_API_TOKEN = cls._orig_token

    def setUp(self):
        amount_env = patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": ""})
        amount_env.start()
        self.addCleanup(amount_env.stop)
        self._orig = {
            'balance': config.SIMULATION_BALANCE,
            'sim_mode': config.ENABLE_SIMULATION_MODE,
            'allow_buy': config.ENABLE_ALLOW_BUY,
            'position_unit': config.POSITION_UNIT,
        }
        config.SIMULATION_BALANCE = 100000.0
        config.ENABLE_SIMULATION_MODE = True
        config.ENABLE_ALLOW_BUY = True
        config.POSITION_UNIT = 35000

        # 真实三件套串联，只把 data_manager 换成 Mock
        self.pm = PositionManager()
        self.pm.stop_sync_thread()

        mock_dm = MagicMock()
        mock_dm.conn = self.pm.data_manager.conn
        mock_dm.get_stock_name.return_value = '测试股票'
        mock_dm.get_latest_data.return_value = {'lastPrice': 10.0, 'lastClose': 9.8}
        mock_dm.ensure_subscribed = MagicMock()
        self.pm.data_manager = mock_dm
        self.mock_dm = mock_dm

        self.executor = TradingExecutor()
        self.executor.position_manager = self.pm
        self.executor.data_manager = mock_dm

        with patch('strategy.get_data_manager', return_value=mock_dm), \
             patch('strategy.get_indicator_calculator', return_value=MagicMock()), \
             patch('strategy.get_position_manager', return_value=self.pm), \
             patch('strategy.get_trading_executor', return_value=self.executor):
            self.strategy = TradingStrategy()
        self.strategy.position_manager = self.pm
        self.strategy.trading_executor = self.executor
        self.executor.position_manager = self.pm
        self.executor.data_manager = mock_dm

        # 注入到 web_server（trading_strategy 是模块级全局，execute_buy 直接引用）
        self._orig_ws_data_manager = web_server.data_manager
        self._orig_ws_executor = web_server.trading_executor
        self._orig_ws_strategy = web_server.trading_strategy
        web_server.data_manager = mock_dm
        web_server.trading_executor = self.executor
        web_server.trading_strategy = self.strategy
        web_server.set_position_manager(self.pm)

        self._clear_tables()
        self.client = web_server.app.test_client()

    def tearDown(self):
        web_server.data_manager = self._orig_ws_data_manager
        web_server.trading_executor = self._orig_ws_executor
        web_server.trading_strategy = self._orig_ws_strategy
        web_server.set_position_manager(None)
        try:
            self.pm.stop_sync_thread()
        except Exception:
            pass
        config.SIMULATION_BALANCE = self._orig['balance']
        config.ENABLE_SIMULATION_MODE = self._orig['sim_mode']
        config.ENABLE_ALLOW_BUY = self._orig['allow_buy']
        config.POSITION_UNIT = self._orig['position_unit']

    # ---------- 工具 ----------

    def _clear_tables(self):
        with self.pm.memory_conn_lock:
            self.pm.memory_conn.execute("DELETE FROM positions")
            self.pm.memory_conn.commit()
        cur = self.pm.conn.cursor()
        cur.execute("DELETE FROM trade_records")
        self.pm.conn.commit()

    def _buy(self, stocks, quantity=1, strategy='custom_stock'):
        return self.client.post('/api/actions/execute_buy', json={
            'strategy': strategy, 'quantity': quantity, 'stocks': stocks,
        })

    def _memory_codes(self):
        with self.pm.memory_conn_lock:
            cur = self.pm.memory_conn.cursor()
            cur.execute("SELECT stock_code FROM positions")
            return [r[0] for r in cur.fetchall()]

    def _position(self, stock_code):
        with self.pm.memory_conn_lock:
            cur = self.pm.memory_conn.cursor()
            cur.execute("SELECT * FROM positions WHERE stock_code=?", (stock_code,))
            row = cur.fetchone()
            if row is None:
                return None
            cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))


    def test_L2_automatic_request_idempotency_and_readback(self):
        """真实 Flask 链路重复请求只建仓一次，并可查询相同请求回执。"""
        import tempfile
        from pathlib import Path
        from datetime import datetime
        from autobuy.runtime import request_id
        stamp = datetime(2026, 12, 10, 14, 30)
        rid = request_id("test_a", "2026-12-10", "14:30", "candidate_pool", "000001", True)
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"],
                "automatic_source": "candidate_pool", "account_id": "test_a",
                "signal_time": stamp.isoformat(), "request_id": rid, "simulation_mode": True}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(config, "DB_PATH", str(Path(directory) / "requests.db")), \
             patch.object(config, "ENABLE_AUTO_OPERATION", True), \
             patch.object(config, "is_trade_time", return_value=True), \
             patch("autobuy.sector.execution.settlement_db.get_account_id", return_value="test_a"), \
             patch("autobuy.sector.execution.datetime", wraps=datetime) as clock, \
             patch.object(self.executor, "buy_stock", wraps=self.executor.buy_stock) as buy:
            clock.now.return_value = stamp
            first = self.client.post("/api/actions/execute_buy", json=body).get_json()
            balance = config.SIMULATION_BALANCE
            second = self.client.post("/api/actions/execute_buy", json=body).get_json()
            readback = self.client.get("/api/autobuy/requests/" + rid)
        self.assertEqual(first["orders"][0]["request_id"], rid)
        self.assertEqual(first["orders"][0]["state"], "submitted")
        self.assertEqual(second["orders"][0]["order_id"], first["orders"][0]["order_id"])
        self.assertEqual(readback.status_code, 200)
        self.assertEqual(readback.get_json()["data"]["request_id"], rid)
        self.assertEqual(config.SIMULATION_BALANCE, balance)
        buy.assert_called_once()

    def test_L2_request_query_requires_token(self):
        with patch.object(config, "WEB_API_TOKEN", "unit-api-token"):
            response = self.client.get("/api/autobuy/requests/" + "a" * 64)
        self.assertIn(response.status_code, (401, 403))

    def _same_database(self):
        import db_migrate
        import settlement_db
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'trading.db')
        writer = sqlite3.connect(path)
        self.addCleanup(writer.close)
        self.pm.conn.backup(writer)
        self.assertTrue(settlement_db.ensure_schema(path))
        db_migrate.apply_trade_records_extension(path, do_backup=False)
        for setting in (patch.object(config, 'DB_PATH', path),
                        patch.object(config, 'AUTOBUY_REQUEST_DB_TIMEOUT_SECONDS', 0.1),
                        patch.object(self.pm, 'conn', writer)):
            setting.start()
            self.addCleanup(setting.stop)
        return writer

    def test_same_database_sector_submission_commits_before_ledger_and_replay(self):
        from datetime import datetime
        from autobuy.runtime import request_id
        writer = self._same_database()
        stamp = datetime(2026, 12, 10, 14, 30)
        rid = request_id('test_a', '2026-12-10', '14:30', 'sector_pullback', '002567', True)
        body = dict(strategy='custom_stock', stocks=['002567.SZ'], quantity=1,
                    automatic_source='sector_pullback', account_id='test_a',
                    signal_time=stamp.isoformat(), request_id=rid, simulation_mode=True)
        with patch.object(config, 'ENABLE_AUTO_OPERATION', True), \
             patch.object(config, 'is_trade_time', return_value=True), \
             patch('settlement_db.get_account_id', return_value='test_a'), \
             patch('autobuy.sector.execution.datetime', wraps=datetime) as clock:
            clock.now.return_value = stamp
            first = self.client.post('/api/actions/execute_buy', json=body)
            self.assertEqual(first.status_code, 200, first.get_json())
            self.assertFalse(writer.in_transaction)
            balance = config.SIMULATION_BALANCE
            second = self.client.post('/api/actions/execute_buy', json=body)
            receipt = self.client.get('/api/autobuy/requests/' + rid).get_json()['data']
        self.assertEqual(first.get_json()['success_count'], 1)
        self.assertEqual(receipt['state'], 'submitted')
        self.assertTrue(receipt['order_id'])
        self.assertEqual(first.get_json()['orders'][0]['order_id'], receipt['order_id'])
        self.assertEqual(second.get_json()['orders'][0]['order_id'], receipt['order_id'])
        self.assertEqual(config.SIMULATION_BALANCE, balance)
        with closing(sqlite3.connect(config.DB_PATH, timeout=0)) as reader:
            rows = reader.execute("SELECT volume FROM trade_records_sim WHERE stock_code='002567.SZ'").fetchall()
            self.assertEqual(rows, [(self._position('002567.SZ')['volume'],)])
            reader.execute('BEGIN IMMEDIATE')

    def test_failed_simulated_trade_rolls_back_and_releases_writer(self):
        writer = self._same_database()
        writer.execute("CREATE TRIGGER fail_sim BEFORE INSERT ON trade_records_sim "
                       "BEGIN SELECT RAISE(ABORT, 'sim failure'); END")
        balance = config.SIMULATION_BALANCE
        with patch('settlement_db.log_event'):
            self.assertFalse(self.pm.simulate_buy_position('002567.SZ', 100, 10.0))
        self.assertFalse(writer.in_transaction)
        self.assertEqual(config.SIMULATION_BALANCE, balance)
        self.assertIsNone(self._position('002567.SZ'))
        with closing(sqlite3.connect(config.DB_PATH, timeout=0)) as reader:
            reader.execute('BEGIN IMMEDIATE')
            self.assertEqual(reader.execute('SELECT count(*) FROM trade_records_sim').fetchone()[0], 0)

    def test_L2_sector_automatic_chain(self):
        """尾盘来源经过信号验证后，以自动策略标识完成模拟建仓。"""
        from datetime import datetime
        stamp = datetime(2026, 12, 10, 14, 30)
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"],
                "automatic_source": "sector_pullback", "account_id": "test_a",
                "signal_time": stamp.isoformat()}
        with patch.object(config, "ENABLE_AUTO_OPERATION", True), \
             patch.object(config, "is_trade_time", return_value=True), \
             patch("autobuy.sector.execution.settlement_db.get_account_id", return_value="test_a"), \
             patch("autobuy.sector.execution.datetime", wraps=datetime) as clock, \
             patch.object(self.executor, "buy_stock", wraps=self.executor.buy_stock) as buy, \
             patch.object(self.strategy, "manual_buy", side_effect=AssertionError("尾盘不得走手动买入")):
            clock.now.return_value = stamp
            response = self.client.post("/api/actions/execute_buy", json=body)
        self.assertEqual(response.get_json()["success_count"], 1)
        self.assertIsNotNone(self._position("000001.SZ"))
        self.assertEqual(buy.call_args.kwargs["strategy"], "sector_pullback")

    def test_L2_sector_global_switch_blocks(self):
        """自动总开关关闭时尾盘来源不建仓。"""
        with patch.object(config, "ENABLE_AUTO_OPERATION", False):
            response = self.client.post("/api/actions/execute_buy", json={
                "strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"],
                "automatic_source": "sector_pullback"})
        self.assertEqual(response.get_json()["success_count"], 0)
        self.assertIsNone(self._position("000001.SZ"))

    def test_L2_sector_validation_blocks(self):
        """活跃委托等信号验证未通过时，尾盘来源不得提交。"""
        from datetime import datetime
        stamp = datetime(2026, 12, 10, 14, 30)
        with patch.object(config, "ENABLE_AUTO_OPERATION", True), \
             patch.object(config, "is_trade_time", return_value=True), \
             patch("autobuy.sector.execution.settlement_db.get_account_id", return_value="test_a"), \
             patch("autobuy.sector.execution.datetime", wraps=datetime) as clock, \
             patch.object(self.pm, "validate_trading_signal", return_value=False) as validate:
            clock.now.return_value = stamp
            response = self.client.post("/api/actions/execute_buy", json={
                "strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"],
                "automatic_source": "sector_pullback", "account_id": "test_a",
                "signal_time": stamp.isoformat()})
        validate.assert_called_once()
        self.assertEqual(response.get_json()["success_count"], 0)
        self.assertIsNone(self._position("000001.SZ"))

    def test_L2_autobuy_amount_is_independent_of_manual_amount(self):
        """独立额度贯通自动建仓，手动买入仍读取当前主程序配额。"""
        from datetime import datetime
        stamp = datetime(2026, 12, 10, 14, 30)
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"],
                "automatic_source": "candidate_pool", "account_id": "test_a",
                "signal_time": stamp.isoformat(), "amount": 99999}
        with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "7500"}), \
             patch.object(config, "ENABLE_AUTO_OPERATION", True), \
             patch.object(config, "is_trade_time", return_value=True), \
             patch("autobuy.sector.execution.settlement_db.get_account_id", return_value="test_a"), \
             patch("autobuy.sector.execution.datetime", wraps=datetime) as clock, \
             patch.object(self.executor, "buy_stock", wraps=self.executor.buy_stock) as buy, \
             patch.object(self.strategy, "manual_buy", wraps=self.strategy.manual_buy) as manual_buy:
            clock.now.return_value = stamp
            automatic = self.client.post("/api/actions/execute_buy", json=body)
            with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "wrong"}):
                manual = self._buy(["600000.SH"])
        self.assertEqual(automatic.get_json()["success_count"], 1)
        self.assertEqual(manual.get_json()["success_count"], 1)
        self.assertEqual(buy.call_args_list[0].kwargs["amount"], 7500)
        manual_buy.assert_called_once_with(stock_code="600000.SH", amount=35000)
        self.assertGreater(float(self._position("600000.SH")["volume"]),
                           float(self._position("000001.SZ")["volume"]))
        self.assertEqual(config.POSITION_UNIT, 35000)

    def test_L2_legacy_automatic_header_uses_independent_amount(self):
        """兼容自动买入请求使用同一额度，非法额度不能产生模拟持仓。"""
        body = {"strategy": "custom_stock", "quantity": 1, "stocks": ["000001.SZ"]}
        headers = {"X-Automatic-Trade": "1"}
        with patch.object(self.executor, "buy_stock", wraps=self.executor.buy_stock) as buy, \
             patch.object(self.strategy, "manual_buy", wraps=self.strategy.manual_buy) as manual_buy:
            with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "7500"}):
                response = self.client.post("/api/actions/execute_buy", json=body, headers=headers)
            self.assertEqual(response.get_json()["success_count"], 1)
            manual_buy.assert_called_once_with(stock_code="000001.SZ", amount=7500)
            with patch.dict(os.environ, {"AUTOBUY_POSITION_UNIT": "wrong"}):
                body["stocks"] = ["600000.SH"]
                rejected = self.client.post("/api/actions/execute_buy", json=body, headers=headers)
        self.assertEqual(rejected.status_code, 500)
        self.assertIn("AUTOBUY_POSITION_UNIT", rejected.get_json()["message"])
        self.assertIsNone(self._position("600000.SH"))
        buy.assert_called_once()

    # ---------- 用例 ----------

    def test_L2_01_full_chain_creates_position(self):
        """L2-01 全链路走通：HTTP 请求 → 内存持仓落地"""
        resp = self._buy(['000001.SZ'])
        self.assertEqual(resp.status_code, 200)

        data = resp.get_json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['success_count'], 1)

        pos = self._position('000001.SZ')
        self.assertIsNotNone(pos, "持仓应落地到内存库")
        volume = int(float(pos['volume']))
        self.assertGreater(volume, 0)
        self.assertEqual(volume % 100, 0, "买入数量应为 100 的整数倍")

    def test_L2_02_code_suffix_added_in_simulation(self):
        """L2-02 模拟模式下无后缀代码经 add_xt_suffix 补全"""
        resp = self._buy(['000001'])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 1)

        codes = self._memory_codes()
        self.assertIn('000001.SZ', codes,
                      f"模拟模式应补全市场后缀，实际落地: {codes}")

    def test_L2_02b_bj_code_suffix_added_in_simulation(self):
        """裸 920 段北交所代码在 Web 模拟买入链路中应落为 .BJ 持仓。"""
        resp = self._buy(['920118'])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 1)

        codes = self._memory_codes()
        self.assertIn('920118.BJ', codes)
        self.assertNotIn('920118.SZ', codes)
    def test_L2_03_random_pool_samples_quantity(self):
        """L2-03 random_pool 策略按 quantity 抽样"""
        pool = ['000001.SZ', '000002.SZ', '600036.SH', '600000.SH', '000333.SZ']
        with patch('random.sample', return_value=['000001.SZ', '600036.SH']) as m:
            resp = self._buy(pool, quantity=2, strategy='random_pool')

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data['total_count'], 2)
        self.assertEqual(data['success_count'], 2)
        m.assert_called_once()
        self.assertEqual(m.call_args[0][1], 2, "抽样数量应等于 quantity")

        codes = set(self._memory_codes())
        self.assertEqual(codes, {'000001.SZ', '600036.SH'})

    def test_L2_04_custom_stock_takes_prefix_slice(self):
        """L2-04 custom_stock 策略按顺序取前 quantity 只"""
        pool = ['000001.SZ', '000002.SZ', '600036.SH', '600000.SH']
        resp = self._buy(pool, quantity=2, strategy='custom_stock')

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 2)
        self.assertEqual(set(self._memory_codes()), {'000001.SZ', '000002.SZ'})

    def test_L2_05_strategy_tag_is_m_simu(self):
        """L2-05 模拟模式下交易记录 strategy 标识为 M_simu"""
        self._buy(['000001.SZ'])

        cur = self.pm.conn.cursor()
        cur.execute("SELECT strategy FROM trade_records WHERE stock_code='000001.SZ'")
        row = cur.fetchone()
        self.assertIsNotNone(row, "应写入交易记录")
        self.assertEqual(row[0], 'M_simu',
                         "manual_buy 在模拟模式应打 M_simu 标识")

    def test_L2_06_allow_buy_disabled_blocks(self):
        """L2-06 ENABLE_ALLOW_BUY=False 时 manual_buy 层拦截"""
        config.ENABLE_ALLOW_BUY = False
        balance_before = config.SIMULATION_BALANCE

        resp = self._buy(['000001.SZ'])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 0, "应全部失败")
        self.assertEqual(self._memory_codes(), [], "不应建仓")
        self.assertAlmostEqual(config.SIMULATION_BALANCE, balance_before, places=6,
                               msg="被拦截时资金不应变动")

    def test_L2_07_ignores_trade_time_in_simulation(self):
        """L2-07 模拟模式强制允许交易，无视 is_trade_time"""
        with patch.object(config, 'is_trade_time', return_value=False):
            resp = self._buy(['000001.SZ'])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 1,
                         "模拟模式应绕过交易时间检查")
        self.assertIsNotNone(self._position('000001.SZ'))

    def test_L2_07b_zero_ask_price_falls_back_to_latest_quote(self):
        """L2-07b xtdata 卖盘价为 0 时应降级使用最新行情"""
        with patch('xtquant.xtdata.get_full_tick', return_value={
            '000001.SZ': {'askPrice': [0, 0, 0]}
        }):
            resp = self._buy(['000001.SZ'])

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()['success_count'], 1)
        pos = self._position('000001.SZ')
        self.assertIsNotNone(pos, "卖盘价无效时仍应使用最新行情完成模拟建仓")
        self.assertAlmostEqual(float(pos['cost_price']), 10.0, places=2)

    def test_L2_08_zero_quantity_rejected(self):
        """L2-08 quantity<=0 返回 400（回归）"""
        resp = self._buy(['000001.SZ'], quantity=0)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()['status'], 'error')

    def test_L2_09_empty_stocks_rejected(self):
        """L2-09 空股票列表返回 400（回归）"""
        resp = self._buy([], quantity=1)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()['status'], 'error')

    def test_L2_10_repeat_buy_weights_cost_price(self):
        """L2-10 跨请求重复买入同股票走加权平均成本

        不假设成交价来源：buy_stock 内部是 `from xtquant import xtdata`
        （函数内 import，运行时从 sys.modules 解析），批量运行时可能被
        其他测试模块的 tearDownModule 还原成真实 xtquant。
        因此这里从实际写入的 trade_records 反推期望值，
        只校验"加权平均"这一逻辑本身。
        """
        self._buy(['000001.SZ'])
        v1 = int(float(self._position('000001.SZ')['volume']))

        self._buy(['000001.SZ'])
        second = self._position('000001.SZ')
        v2 = int(float(second['volume']))

        self.assertGreater(v2, v1, "二次买入应加仓")

        cur = self.pm.conn.cursor()
        cur.execute("SELECT price, volume FROM trade_records "
                    "WHERE stock_code='000001.SZ' AND trade_type='BUY' "
                    "ORDER BY id")
        trades = cur.fetchall()
        self.assertEqual(len(trades), 2, "应有两笔买入流水")

        total_amount = sum(float(p) * int(v) for p, v in trades)
        total_volume = sum(int(v) for _, v in trades)
        self.assertEqual(total_volume, v2, "持仓量应等于两笔买入之和")

        expected = round(total_amount / total_volume, 2)
        self.assertAlmostEqual(float(second['cost_price']), expected, places=2,
                               msg="Web 层重复买入应落到加权平均成本")


if __name__ == '__main__':
    unittest.main(verbosity=2)
