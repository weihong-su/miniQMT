"""联合尾盘任务：并行调度、完整结果门控及诊断统计回归。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

from autobuy.sector.chan import CombinedScanner
from autobuy.sector.config import AppConfig
from test.test_chan_autobuy import report, settings


class TestCombinedScheduling(unittest.TestCase):
    def test_both_scanners_start_before_either_is_allowed_to_finish(self):
        entered = [threading.Event(), threading.Event()]
        release = threading.Event()
        results = [report([]), report([])]
        scanners = []
        for index in range(2):
            scanner = Mock()
            def scan(*args, index=index, **kwargs):
                entered[index].set()
                if not release.wait(3):
                    raise RuntimeError("另一策略未并行启动")
                return results[index]
            scanner.run_scan.side_effect = scan
            scanners.append(scanner)
        combined = CombinedScanner(AppConfig(settings("both")), scanners=scanners)
        with ThreadPoolExecutor(max_workers=1) as owner:
            future = owner.submit(combined.run_scan, datetime(2026,12,11,14,30))
            try:
                self.assertTrue(entered[0].wait(1))
                self.assertTrue(entered[1].wait(1), "两套扫描不能串行消耗共同的信号预算")
            finally:
                release.set()
            self.assertEqual(future.result(3).trade_date, "2026-12-11")

    def test_joint_elapsed_reports_wall_time_instead_of_sum(self):
        scanners = [Mock(), Mock()]
        scanners[0].run_scan.return_value = report([])
        scanners[1].run_scan.return_value = report([])
        with patch("autobuy.sector.chan.time.monotonic", side_effect=[100.0,100.25]):
            value = CombinedScanner(AppConfig(settings("both")), scanners=scanners).run_scan()
        self.assertEqual(value.elapsed_seconds, 0.25)

    def test_second_market_gate_cannot_be_ignored(self):
        from test.test_chan_autobuy import candidate
        first_c = candidate("002371", score=80)
        second_c = candidate("000001", score=85)
        first, second = report([first_c]), report([second_c])
        second.market_gate.passed = False
        scanners = [Mock(), Mock()]
        scanners[0].run_scan.return_value = first
        scanners[1].run_scan.return_value = second
        # independent 默认策略：未通过门禁的子策略候选集必须被剔除，但放行的子策略仍可执行
        value = CombinedScanner(AppConfig(settings("both")), scanners=scanners).run_scan()
        self.assertTrue(value.market_gate.passed)
        self.assertEqual([c.xt_code for c in value.stock_candidates], ["002371"])
        self.assertEqual(value.market_gate.details["blocked_strategies"], ["chan_f6b"])
        # all 策略：任一子门禁失败则整体阻断
        all_cfg = settings("both")
        all_cfg["selection"]["joint_gate_policy"] = "all"
        blocked = CombinedScanner(AppConfig(all_cfg), scanners=scanners).run_scan()
        self.assertFalse(blocked.market_gate.passed)

    def test_one_part_failure_does_not_return_other_part_as_joint_result(self):
        scanners = [Mock(), Mock()]
        scanners[0].run_scan.return_value = report([])
        scanners[1].run_scan.side_effect = TimeoutError("缠论未完成")
        with self.assertRaises(TimeoutError):
            CombinedScanner(AppConfig(settings("both")), scanners=scanners).run_scan()


class TestJointRuntimeDiagnostics(unittest.TestCase):
    def setUp(self):
        from test.test_chan_autobuy import TestChanRuntime
        self.harness = TestChanRuntime()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.runtime = self.harness.runtime
        self.first, self.second = __import__("autobuy.sector.chan",fromlist=["scanner_configs"]).scanner_configs(
            self.harness.harness.sector)

    def part_cache(self, cfg, eligible, ready, insufficient, missing):
        import json
        self.harness.ready(cfg)
        path = Path(cfg.scan.history_cache_path + ".meta.json")
        meta = json.loads(path.read_text(encoding="utf-8"))
        meta.update(eligible=eligible,ready_stocks=ready,insufficient_history=insufficient,
                    missing_stocks=missing,coverage=ready/max(1,eligible-insufficient))
        path.write_text(json.dumps(meta),encoding="utf-8")

    def test_joint_cache_sums_missing_and_insufficient_counts(self):
        self.part_cache(self.first,5033,5013,16,4)
        self.part_cache(self.second,269,269,0,0)
        self.assertTrue(self.runtime.cache_ready())
        cache=self.runtime.state["cache"]
        self.assertEqual((cache["eligible"],cache["ready_stocks"],
                          cache["insufficient_history"],cache["missing_stocks"]),
                         (5302,5282,16,4))
        self.assertAlmostEqual(cache["coverage"],5282/5286)

    def test_joint_prewarm_logs_real_part_counters(self):
        self.part_cache(self.first,5033,5013,16,4)
        self.part_cache(self.second,269,269,0,0)
        self.runtime.cache_ready()
        value={"status":"completed","prewarm":{"parts":{
            "尾盘板块共振":{"cache_hits":3390,"network_fetches":1643},
            "缠论":{"cache_hits":0,"network_fetches":269}}}}
        with self.assertLogs("autobuy.runtime",level="INFO") as output:
            self.runtime.log_task_result("prewarm",value,None)
        text="\n".join(output.output)
        self.assertIn("缓存复用=3390",text)
        self.assertIn("补采=1912",text)

    def test_cache_check_does_not_claim_to_have_performed_prewarm(self):
        self.part_cache(self.first,5033,5013,16,4)
        self.part_cache(self.second,269,269,0,0)
        self.runtime.cache_ready()
        with self.assertLogs("autobuy.runtime",level="INFO") as output:
            self.runtime.log_task_result("prewarm",{"status":"completed","already_ready":True},None)
        text="\n".join(output.output)
        self.assertIn("缓存检查通过",text)
        self.assertNotIn("预热完成",text)
        self.assertNotIn("补采=0",text)

    def test_later_prewarm_keeps_last_failed_buy_visible(self):
        runtime=self.runtime
        day=self.harness.harness.now.strftime("%Y-%m-%d")
        buy=runtime.key("buy","14:30",self.harness.harness.now)
        runtime.store.claim_job(buy,day,"buy",self.harness.harness.now.isoformat(),4)
        runtime._finish(buy,{"status":"failed","error":"扫描超时"})
        prewarm=runtime.key("prewarm","15:40",self.harness.harness.now)
        runtime.store.claim_job(prewarm,day,"prewarm",self.harness.harness.now.isoformat(),3)
        runtime._finish(prewarm,{"status":"completed","already_ready":True})
        self.assertEqual(runtime.state["last_buy_result"]["status"],"failed")
        self.assertEqual(runtime.state["last_buy_result"]["error"],"扫描超时")
        self.assertEqual(runtime.state["last_task_kind"],"prewarm")

    def test_progress_identifies_each_parallel_strategy(self):
        with self.assertLogs("autobuy.runtime",level="INFO") as output:
            self.runtime.log_progress(dict(phase="stocks",completed=1,total=10,strategy="尾盘板块共振"))
            self.runtime.log_progress(dict(phase="stocks",completed=1,total=10,strategy="缠论"))
        self.assertIn("尾盘板块共振","\n".join(output.output))
        self.assertIn("缠论","\n".join(output.output))
        self.assertEqual(len(output.output),2)

    def test_scan_budget_and_submission_reserve_remain_unchanged(self):
        runtime=self.runtime
        runtime._context={"signal_time":self.harness.harness.now.isoformat()}
        self.assertEqual(runtime.scan_budget(),100)
        self.assertEqual(runtime.scan_budget(False),120)
        runtime._context=None


class TestJointPrewarm(unittest.TestCase):
    def test_worker_prewarms_both_parts_concurrently(self):
        # 两路行情互相等待，用事件验证并行，不依赖机器执行速度。
        import json
        import pickle
        import tempfile
        from autobuy.worker import main
        entered=[threading.Event(),threading.Event()]
        release=threading.Event()
        providers=[]
        for index in range(2):
            provider=Mock()
            def warm(*args,index=index,**kwargs):
                entered[index].set()
                if not release.wait(3):
                    raise RuntimeError("另一预热未并行启动")
                return {"cache_hits":index,"network_fetches":1}
            provider.prewarm_history_cache.side_effect=warm
            providers.append(provider)
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/"request.json"
            request.write_text(json.dumps(dict(kind="prewarm",now="2026-12-14T15:40:00",
                settings=settings("both"),result=str(Path(directory)/"result.pkl"),
                progress=str(Path(directory)/"progress.json"),timeout_seconds=7)),encoding="utf-8")
            def run():
                with patch("sys.argv",["worker",str(request)]), \
                     patch("autobuy.sector.provider.MootdxProvider",return_value=providers[0]) as first, \
                     patch("autobuy.sector.chan.ChanProvider",return_value=providers[1]) as second:
                    result=main()
                    self.assertEqual(first.call_args.args[0].scan.timeout_seconds,7)
                    self.assertEqual(second.call_args.args[0].scan.timeout_seconds,7)
                    return result
            with ThreadPoolExecutor(max_workers=1) as owner:
                future=owner.submit(run)
                try:
                    self.assertTrue(entered[0].wait(1))
                    self.assertTrue(entered[1].wait(1))
                finally:
                    release.set()
                self.assertEqual(future.result(3),0)
            with (Path(directory)/"result.pkl").open("rb") as stream:
                value=pickle.load(stream)
            self.assertEqual(len(value["parts"]),2)
            for provider in providers:
                provider.close.assert_called_once()



    def test_parallel_progress_writes_are_serialized_and_labeled(self):
        import json
        import tempfile
        from autobuy.worker import main, atomic_json
        providers=[Mock(),Mock()]
        active=[0,0]
        state_lock=threading.Lock()
        def save(path,value):
            with state_lock:
                active[0]+=1
                active[1]=max(active[1],active[0])
            try:
                time.sleep(0.005)
                atomic_json(path,value)
            finally:
                with state_lock:
                    active[0]-=1
        for provider in providers:
            def warm(*args,provider=provider,**kwargs):
                for index in range(8):
                    provider.progress("stocks",index,8)
                return {}
            provider.prewarm_history_cache.side_effect=warm
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/"request.json"
            request.write_text(json.dumps(dict(kind="prewarm",now="2026-12-14T15:40:00",
                settings=settings("both"),result=str(Path(directory)/"result.pkl"),
                progress=str(Path(directory)/"progress.json"))),encoding="utf-8")
            with patch("sys.argv",["worker",str(request)]), \
                 patch("autobuy.sector.provider.MootdxProvider",return_value=providers[0]), \
                 patch("autobuy.sector.chan.ChanProvider",return_value=providers[1]), \
                 patch("autobuy.worker.atomic_json",side_effect=save):
                self.assertEqual(main(),0)
            self.assertEqual(active[1],1)
            progress=json.loads((Path(directory)/"progress.json").read_text(encoding="utf-8"))
            self.assertIn(progress["strategy"],("尾盘板块共振","缠论"))
            self.assertEqual(progress["phase"],"stocks")
            self.assertEqual(list(Path(directory).glob("*.tmp")),[])

    def test_prewarm_failure_closes_both_and_never_publishes_partial_result(self):
        import json
        import tempfile
        from autobuy.worker import main
        providers=[Mock(),Mock()]
        providers[0].prewarm_history_cache.return_value={"cache_hits":3}
        providers[1].prewarm_history_cache.side_effect=RuntimeError("缠论预热失败")
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/"request.json"
            request.write_text(json.dumps(dict(kind="prewarm",now="2026-12-14T15:40:00",
                settings=settings("both"),result=str(Path(directory)/"result.pkl"),
                progress=str(Path(directory)/"progress.json"))),encoding="utf-8")
            with patch("sys.argv",["worker",str(request)]), \
                 patch("autobuy.sector.provider.MootdxProvider",return_value=providers[0]), \
                 patch("autobuy.sector.chan.ChanProvider",return_value=providers[1]):
                self.assertEqual(main(),1)
            self.assertFalse((Path(directory)/"result.pkl").exists())
            for provider in providers:
                provider.close.assert_called_once()


class TestParallelIndustryMapping(unittest.TestCase):
    def test_two_downloads_do_not_share_a_temporary_mapping_file(self):
        import tempfile
        from autobuy.sector.provider import MootdxProvider, load_tdxhy_industry_map
        gate=threading.Barrier(2)
        paths=[]
        payload=b"0|000001|T1203|||\r\n"
        with tempfile.TemporaryDirectory() as directory:
            providers=[]
            for _ in range(2):
                cfg=AppConfig(settings("ma20_pullback"))
                cfg.scan.history_cache_path=str(Path(directory)/"history.pkl")
                cfg.scan.tdxhy_cfg_path=""
                provider=MootdxProvider(cfg)
                adapter=Mock()
                adapter.client.get_report_file.side_effect=[
                    dict(chunkdata=payload,chunksize=len(payload)),
                    dict(chunkdata=b"",chunksize=0)]
                provider._get_adapter=Mock(return_value=adapter)
                providers.append(provider)
            def parse(path):
                paths.append(path)
                gate.wait(2)
                return load_tdxhy_industry_map(path)
            with patch("autobuy.sector.provider.load_tdxhy_industry_map",side_effect=parse):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures=[pool.submit(provider._load_industry_map) for provider in providers]
                    results=[future.result(3) for future in futures]
            self.assertEqual(results,[{"000001":"880491"}]*2)
            self.assertEqual(len(set(paths)),2)
            self.assertEqual(list(Path(directory).glob("*.tmp")),[])
            self.assertEqual(load_tdxhy_industry_map(str(Path(directory)/"tdxhy.cfg")),
                             {"000001":"880491"})


if __name__ == "__main__":
    unittest.main()
