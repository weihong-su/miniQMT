"""开盘测试夹具的跨线程隔离回归，不连接生产数据库或交易通道。"""
import os
import sqlite3
import threading
import time
import unittest

import config
from test import test_open_snapshot_quality as open_cases


class TestOpenSnapshotIsolation(unittest.TestCase):
    def setUp(self):
        self.harness = open_cases.TestOpenSnapshotFlow()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    def test_foreign_thread_cannot_capture_the_private_database(self):
        harness = self.harness
        entered, release = threading.Event(), threading.Event()
        observed = {}
        def foreign_sync():
            connection = None
            try:
                observed["db_path"] = config.DB_PATH
                # 只在错误地暴露了本测试临时路径时打开它，不访问原配置指向的库。
                if config.DB_PATH == harness.db:
                    connection = sqlite3.connect(harness.db)
                entered.set()
                release.wait(5)
            finally:
                if connection is not None:
                    connection.close()
        worker = threading.Thread(target=foreign_sync, name="ForeignSnapshotSync")
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            try:
                harness.temporary.cleanup()
            except OSError as exc:
                self.fail(f"外部线程通过共享配置占用了私有临时库: {exc}")
            self.assertNotEqual(observed["db_path"], harness.db)
            self.assertFalse(os.path.exists(harness.temporary.name))
        finally:
            release.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_foreign_sleep_does_not_advance_the_virtual_clock(self):
        harness = self.harness
        harness.stable_frames()
        owner = threading.get_ident()
        original_sleep = harness.sleep
        virtual_threads, workers, failures = [], [], []
        def record_sleep(seconds):
            virtual_threads.append(threading.get_ident())
            original_sleep(seconds)
        def foreign_poll():
            try:
                time.sleep(0.01)
            except BaseException as exc:
                failures.append(exc)
        def start_foreign_poll():
            if workers:
                return
            worker = threading.Thread(target=foreign_poll, name="ForeignSnapshotPoll")
            workers.append(worker)
            worker.start()
            worker.join(2)
        harness.sleep = record_sleep
        harness.before_sleep = start_foreign_poll
        try:
            self.assertTrue(harness.run_flow()[2])
            self.assertEqual(failures, [])
            self.assertEqual(set(virtual_threads), {owner})
        finally:
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
