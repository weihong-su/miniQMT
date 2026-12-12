"""完整回归的统计口径及发布失败判定。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from test import run_integration_regression_tests as regression


class TestRegressionReporting(unittest.TestCase):
    def invoke(self, module):
        config={"test_groups":{"full":{"name":"测试分组","modules":[module]}}}
        with patch.object(regression,"load_config",return_value=config), \
             patch.object(sys,"argv",["regression","--all-with-fast","--skip-env-prep","--no-report"]), \
             patch("sys.stdout",new_callable=io.StringIO),patch("sys.stderr",new_callable=io.StringIO):
            return regression.main()

    def test_module_load_failure_cannot_report_success(self):
        self.assertEqual(self.invoke("missing_regression_fixture_module"),1)

    def test_skipped_case_cannot_report_100_percent_success(self):
        module=types.ModuleType("regression_skip_fixture")
        class Skipped(unittest.TestCase):
            @unittest.skip("测试发布门禁，必须判为未完成")
            def test_case(self):
                pass
        module.Skipped=Skipped
        with patch.dict(sys.modules,{"regression_skip_fixture":module}):
            self.assertEqual(self.invoke("regression_skip_fixture"),1)

    def test_complete_group_reports_execution_and_unique_counts(self):
        module=types.ModuleType("regression_counts_fixture")
        class Passed(unittest.TestCase):
            def test_case(self):
                self.assertEqual(1+1,2)
        module.Passed=Passed
        group={"name":"完整分组","modules":["regression_counts_fixture"]}
        with patch.dict(sys.modules,{"regression_counts_fixture":module}), \
             patch("sys.stdout",new_callable=io.StringIO),patch("sys.stderr",new_callable=io.StringIO), \
             tempfile.TemporaryDirectory() as temporary:
            results=[regression.run_test_group(name,group,{}) for name in ("normal","fast")]
            target=Path(temporary)/"report.json"
            regression.generate_json_report(results,{},str(target))
            summary=json.loads(target.read_text(encoding="utf-8"))["summary"]
        self.assertEqual(summary["total_modules"],2)
        self.assertEqual(summary["total_tests"],2)
        self.assertEqual(summary["unique_modules"],1)
        self.assertEqual(summary["unique_tests"],1)
        self.assertTrue(summary["all_passed"])
