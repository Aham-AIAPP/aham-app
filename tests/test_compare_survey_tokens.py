"""scripts/compare_survey_tokens.py 的自测：取值一变就要改分类，新增取值不能漏。"""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import compare_survey_tokens as cst  # noqa: E402

SOURCE = (cst.SURVEY / cst.SWIFT).read_text(encoding="utf-8")


def tokens_from_swift() -> dict:
    """按登记的路径造一份与 Swift 完全一致的 tokens，让测试不依赖 aham-design 的检出。"""
    tokens: dict = {"$meta": {"version": "0.0.0"}}
    for name, values in cst.parse_swift(SOURCE).items():
        for path, value in zip(cst.PAIRS[name] or (), values):
            node = tokens
            for key in path.split("."):
                node = node.setdefault(key, {})
            node.setdefault("$value", value)
    return tokens


def result(report: dict, name: str) -> dict:
    return next(row for row in report["rows"] if row["name"] == name)


class CompareSurveyTokensTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tokens = tokens_from_swift()

    def test_every_swift_value_is_registered(self) -> None:
        report = cst.compare(SOURCE, self.tokens)
        self.assertEqual(report["problems"], [])
        self.assertEqual(len(report["rows"]), len(cst.PAIRS))

    def test_changed_value_is_unexplained(self) -> None:
        self.assertEqual(result(cst.compare(SOURCE, self.tokens), "ahSuccess")["result"], cst.SAME)
        self.tokens["color"]["semantic"]["success_dark"]["$value"] = "#000000"
        row = result(cst.compare(SOURCE, self.tokens), "ahSuccess")
        self.assertEqual(row["result"], cst.UNEXPLAINED)
        self.assertEqual(row["design"][1], "#000000")

    def test_case_and_number_format_do_not_matter(self) -> None:
        self.tokens["color"]["semantic"]["success"]["$value"] = "#1f7a4d"
        self.tokens["layout"]["ui"]["motion"]["base"]["$value"] = ".20s"
        report = cst.compare(SOURCE, self.tokens)
        self.assertEqual(result(report, "ahSuccess")["result"], cst.SAME)
        self.assertEqual(result(report, "AHAnimation.expand")["result"], cst.SAME)

    def test_reference_is_resolved(self) -> None:
        self.tokens["color"]["semantic"]["success"]["$value"] = "{color.copy}"
        self.tokens["color"]["copy"] = {"$value": "#1F7A4D"}
        self.assertEqual(result(cst.compare(SOURCE, self.tokens), "ahSuccess")["result"], cst.SAME)

    def test_intended_needs_the_written_reason(self) -> None:
        self.tokens["font"]["family"]["ui"]["$value"] = "sans-serif"
        row = result(cst.compare(SOURCE, self.tokens), "font.ui")
        self.assertEqual(row["result"], cst.INTENDED)
        self.assertIn("Inter 未内嵌", row["reason"])
        with tempfile.TemporaryDirectory() as folder:
            survey = Path(folder)
            (survey / cst.SWIFT).parent.mkdir(parents=True)
            (survey / cst.SWIFT).write_text(SOURCE.replace("Inter 未内嵌", "字体"), encoding="utf-8")
            self.assertEqual(result(cst.compare(SOURCE, self.tokens, survey), "font.ui")["result"], cst.UNEXPLAINED)

    def test_new_and_removed_swift_values_are_reported(self) -> None:
        extra = SOURCE.replace("    static let ahInk60", '    static let ahNew = ahDynamic("#010203", dark: "#040506")\n'
                               "    static let ahInk60", 1)
        self.assertIn("没有登记到 PAIRS：ahNew", cst.compare(extra, self.tokens)["problems"])
        gone = SOURCE.replace("    static let huge: CGFloat = 48\n", "")
        self.assertIn("DesignTokens.swift 里已没有：AHSpacing.huge", cst.compare(gone, self.tokens)["problems"])

    def test_unknown_swift_form_is_not_skipped(self) -> None:
        odd = SOURCE.replace('static let ahInfo = ahDynamic("#336EE8", dark: "#7EA4F2")', "static let ahInfo = Color.blue")
        with self.assertRaisesRegex(ValueError, "ahInfo"):
            cst.parse_swift(odd)

    def test_missing_design_path_is_reported(self) -> None:
        tokens = copy.deepcopy(self.tokens)
        del tokens["radius"]["control"]
        self.assertIn("tokens.json 里没有 radius.control（AHRadius.sm）", cst.compare(SOURCE, tokens)["problems"])

    def test_exit_codes(self) -> None:
        def run(*args: str) -> int:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return cst.main(list(args))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tokens.json"
            self.assertEqual(run("--tokens", str(path)), 2)
            self.tokens["radius"]["panel"]["$value"] = 3
            path.write_text(json.dumps(self.tokens), encoding="utf-8")
            self.assertEqual(run("--tokens", str(path)), 0)
            self.assertEqual(run("--tokens", str(path), "--strict"), 1)

    def test_real_tokens(self) -> None:
        path = Path(os.environ.get("AHAM_DESIGN_TOKENS") or ROOT / "plugins/aham-design/tokens.json")
        if not path.is_file():
            self.skipTest("没有检出 aham-design")
        report = cst.compare(SOURCE, json.loads(path.read_text(encoding="utf-8")))
        self.assertEqual(report["problems"], [])


if __name__ == "__main__":
    unittest.main()
