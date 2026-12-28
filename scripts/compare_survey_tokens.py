#!/usr/bin/env python3
"""取值对照：Aham Survey 的 DesignTokens.swift 与 aham-design 的 tokens.json。

用法：
  python compare_survey_tokens.py [--tokens tokens.json] [--json] [--strict]

结果分四类：
- 相同
- 有意不同：DesignTokens.swift 或 docs/ 里写明了理由，附原文；原文被删掉就归入下一类
- 未解释：取值不同，文件里没写理由
- 无对应：aham-design 没有这一项

Swift 里新增的取值没有登记到 PAIRS，或 tokens.json 里找不到登记的路径，返回 1。
--strict 时有未解释的差异也返回 1。

tokens.json 依次取 --tokens、环境变量 AHAM_DESIGN_TOKENS、plugins/aham-design/tokens.json。
只读文本，不编译 Swift。只用标准库。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SURVEY = ROOT / "apps/survey"
SWIFT = "Aham/Views/Design/DesignTokens.swift"

SAME, INTENDED, UNEXPLAINED, NONE = "相同", "有意不同", "未解释", "无对应"

# Swift 取值 → tokens.json 路径。颜色是（浅色，深色）；None 表示 aham-design 没有对应项。
_LINE = ("color.gray.5", "color.gray_dark.line")
_ACCENT = ("color.blue.base", "color.blue.dark")
PAIRS: dict[str, tuple[str, ...] | None] = {
    "ahInk": ("color.gray.18", "color.gray_dark.ink"),
    "ahInk60": ("color.gray.14", "color.gray_dark.muted"),
    "ahInk40": ("color.gray.12", "color.gray_dark.faint"),
    "ahInk20": _LINE,
    "ahOnAccent": None,
    "ahPaper": ("color.gray.0", "color.gray_dark.bg"),
    "ahPaperAlt": ("color.gray.2", "color.gray_dark.fill"),
    "ahPaperBar": ("color.gray.4", "color.gray_dark.canvas"),
    "ahCanvas": ("color.gray.4", "color.gray_dark.canvas"),
    "ahBorder": _LINE,
    "ahInputBorder": ("color.gray.11", "color.gray_dark.line_strong"),
    "ahDivider": _LINE,
    "ahSelected": ("color.gray.4", "color.gray_dark.selected"),
    "ahFillHover": ("color.gray.2", "color.gray_dark.fill"),
    "ahFillActive": ("color.gray.6", "color.gray_dark.button_press"),
    "ahAccent": _ACCENT,
    "ahAccentHover": _ACCENT,
    "ahAccentPress": _ACCENT,
    "ahAccentBG": ("color.blue.bg", "color.ui.blue_bg_dark"),
    "ahAccentBorder": _LINE,
    "ahAction": ("color.blue.base", "color.blue.base"),
    "ahActionHover": ("color.blue.hover", "color.blue.hover"),
    "ahActionPress": ("color.blue.text", "color.blue.text"),
    "ahOnAction": ("color.gray.0", "color.gray.0"),
    "ahButton": ("color.gray.2", "color.gray_dark.button"),
    "ahButtonHover": ("color.gray.4", "color.gray_dark.button_hover"),
    "ahButtonPress": ("color.gray.6", "color.gray_dark.button_press"),
    "ahSuccess": ("color.semantic.success", "color.semantic.success_dark"),
    "ahSuccessBG": ("color.semantic.success_bg", "color.ui.success_bg_dark"),
    "ahWarning": ("color.semantic.warning", "color.semantic.warning_dark"),
    "ahWarningBG": ("color.semantic.warning_bg", "color.ui.warning_bg_dark"),
    "ahDanger": ("color.semantic.danger", "color.semantic.danger_dark"),
    "ahDangerBG": ("color.semantic.danger_bg", "color.ui.danger_bg_dark"),
    "ahInfo": ("color.blue.base", "color.ui.info_dark"),
    "AHSpacing.xxs": ("layout.ui.space.s1",),
    "AHSpacing.xs": ("layout.ui.space.icon_gap",),
    "AHSpacing.s": ("layout.ui.space.s2",),
    "AHSpacing.m": ("layout.ui.space.s3",),
    "AHSpacing.l": ("layout.ui.space.s4",),
    "AHSpacing.xl": None,
    "AHSpacing.xxl": ("layout.ui.space.s5",),
    "AHSpacing.xxxl": ("layout.ui.space.s6",),
    "AHSpacing.huge": ("layout.ui.space.s7",),
    # 圆角按实际用途配对：按钮和输入框用 sm，AHCard 用 lg。
    "AHRadius.xs": None,
    "AHRadius.sm": ("radius.control",),
    "AHRadius.md": None,
    "AHRadius.lg": ("radius.panel",),
    "AHRadius.xl": ("radius.panel",),
    "AHRadius.xxl": None,
    "AHRadius.pill": ("radius.pill",),
    "AHIconBox.xs": None,
    "AHIconBox.sm": None,
    "AHIconBox.md": None,
    "AHIconBox.lg": None,
    "AHIconBox.xl": None,
    "AHIconBox.hero": None,
    "AHLayout.control": ("layout.ui.size.control",),
    "AHLayout.largeControl": None,
    "AHLayout.editorHeight": None,
    "ahTitle.size": ("size.ui.title",),
    "ahTitle.leading": None,
    "ahTitle2.size": ("size.ui.title",),
    "ahTitle2.leading": None,
    "ahTitle3.size": None,
    "ahTitle3.leading": None,
    "ahSectionLabel.size": ("size.ui.text_xs",),
    "ahBody.size": ("size.ui.body",),
    "ahBody.leading": ("size.ui.leading",),
    "ahCallout.size": None,
    "ahCallout.leading": None,
    "ahMeta.size": ("size.ui.text_xs",),
    "ahCaption.size": ("size.ui.text_xs",),
    "font.ui": ("font.family.ui",),
    "font.code": ("font.family.code",),
    "AHShadow.small": None,
    "AHShadow.medium": ("shadow.pop",),
    "AHShadow.large": ("shadow.float",),
    "AHAnimation.quick": ("layout.ui.motion.fast",),
    "AHAnimation.standard": ("layout.ui.motion.pop",),
    "AHAnimation.expand": ("layout.ui.motion.base",),
    "AHAnimation.curve": ("layout.ui.motion.ease",),
}

# 写明的理由：（文件，原文）。运行时核对原文仍在文件里。
_FONT = (SWIFT, "Inter 未内嵌，正文用 system sans；数字/代码用 system monospaced")
REASONS = {
    "font.ui": _FONT,
    "font.code": _FONT,
    "ahBody.leading": (SWIFT, "用 lineSpacing 近似行高"),
}


def _number(text: str | float) -> str:
    return f"{float(text):g}"


def parse_swift(source: str) -> dict[str, tuple[str, ...]]:
    """读出全部取值。遇到认不出的写法直接报错，不漏项。"""
    found: dict[str, tuple[str, ...]] = {}
    for name, light, dark in re.findall(
            r'static let (ah\w+) = ahDynamic\("(#[0-9A-Fa-f]{6})", dark: "(#[0-9A-Fa-f]{6})"\)', source):
        found[name] = (light.upper(), dark.upper())
    for enum, body in re.findall(r"^enum (AH\w+) \{\n(.*?)^\}", source, re.S | re.M):
        for name, value in re.findall(r"static let (\w+): CGFloat = ([\d.]+)", body):
            found[f"{enum}.{name}"] = (_number(value),)
        for name, value in re.findall(r"static var (\w+): Animation\? \{ motion\(([\d.]+)\) \}", body):
            found[f"{enum}.{name}"] = (_number(value) + "s",)
        for points in re.findall(r"\.timingCurve\(([\d., ]+?), duration", body):
            found[f"{enum}.curve"] = ("cubic-bezier(" + ",".join(_number(p) for p in points.split(",")) + ")",)
        for name, rest in re.findall(r"static func (\w+)<(.*?)(?=static func|\Z)", body, re.S):
            shadow = re.search(r"\.black\.opacity\(([\d.]+)\), radius: ([\d.]+), x: ([\d.]+), y: ([\d.]+)\)", rest)
            found[f"{enum}.{name}"] = (
                f"黑 {_number(shadow[1])}，radius {shadow[2]}，偏移 {shadow[3]},{shadow[4]}" if shadow else "无",)
    for name, body in re.findall(r"^    func (ah\w+)\(\) -> some View \{\n(.*?)^    \}", source, re.S | re.M):
        size = re.search(r"\.font\(\.system\(size: ([\d.]+)", body)
        if not size:
            continue
        found[f"{name}.size"] = (_number(size[1]),)
        line = re.search(r"\.ahLine\(([\d.]+), ([\d.]+)\)", body)
        if line:
            found[f"{name}.leading"] = (_number(round(float(line[1]) * float(line[2]), 2)),)
    if ".font(.system(size:" in source:
        found["font.ui"] = ("系统无衬线",)
    if "design: .monospaced" in source:
        found["font.code"] = ("系统等宽",)

    declared = set(re.findall(r"static (?:let|var) (\w+)", source))
    parsed = {name.split(".")[-1] for name in found}
    if declared - parsed:
        raise ValueError("认不出的取值写法：" + "、".join(sorted(declared - parsed)))
    return found


def lookup(tokens: dict, path: str) -> str:
    node = tokens
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            raise KeyError(path)
        node = node[key]
    value = node["$value"] if isinstance(node, dict) and "$value" in node else None
    if value is None:
        raise KeyError(path)
    whole = re.fullmatch(r"\{([^}]+)\}", str(value))
    return lookup(tokens, whole[1]) if whole else str(value)


def normal(value: str) -> str:
    text = value.strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", text):
        return text.upper()
    if re.fullmatch(r"[\d.]+(s|px)?", text):
        unit = "s" if text.endswith("s") else ""
        return _number(text.rstrip("spx")) + unit
    if text.startswith("cubic-bezier("):
        return "cubic-bezier(" + ",".join(_number(p) for p in text[13:-1].split(",")) + ")"
    return text


def reason_for(name: str, survey: Path) -> str | None:
    if name not in REASONS:
        return None
    file, text = REASONS[name]
    path = survey / file
    return f"{file}：{text}" if path.is_file() and text in path.read_text(encoding="utf-8") else None


def compare(source: str, tokens: dict, survey: Path = SURVEY) -> dict:
    found = parse_swift(source)
    problems = [f"没有登记到 PAIRS：{name}" for name in found if name not in PAIRS]
    problems += [f"DesignTokens.swift 里已没有：{name}" for name in PAIRS if name not in found]
    rows = []
    for name, values in found.items():
        if name not in PAIRS:
            continue
        paths = PAIRS[name]
        row = {"name": name, "survey": list(values), "path": list(paths or ()), "design": [], "reason": None}
        rows.append(row)
        if paths is None:
            row["result"] = NONE
            continue
        try:
            row["design"] = [normal(lookup(tokens, path)) for path in paths]
        except KeyError as error:
            problems.append(f"tokens.json 里没有 {error.args[0]}（{name}）")
            row["result"] = UNEXPLAINED
            continue
        if [normal(v) for v in values] == row["design"]:
            row["result"] = SAME
        else:
            row["reason"] = reason_for(name, survey)
            row["result"] = INTENDED if row["reason"] else UNEXPLAINED
    source_note = re.search(r"^// Source: (.+)$", source, re.M)
    return {
        "source": source_note[1] if source_note else None,
        "design_version": tokens.get("$meta", {}).get("version"),
        "counts": {kind: sum(r["result"] == kind for r in rows) for kind in (SAME, INTENDED, UNEXPLAINED, NONE)},
        "rows": rows,
        "problems": problems,
    }


def show(report: dict) -> str:
    lines = [f"DesignTokens.swift 来源：{report['source']}",
             f"aham-design tokens.json 版本：{report['design_version']}",
             "，".join(f"{kind} {count}" for kind, count in report["counts"].items())]
    for kind in (UNEXPLAINED, INTENDED, SAME, NONE):
        rows = [r for r in report["rows"] if r["result"] == kind]
        if not rows:
            continue
        lines.append(f"\n{kind}（{len(rows)}）")
        for row in rows:
            text = f"  {row['name']}  {' / '.join(row['survey'])}"
            if row["design"] and kind != SAME:
                text += f"  ↔  {' / '.join(row['design'])}"
            if row["path"]:
                text += f"  [{'，'.join(dict.fromkeys(row['path']))}]"
            if row["reason"]:
                text += f"\n      理由：{row['reason']}"
            lines.append(text)
    if report["problems"]:
        lines += ["\n要处理"] + [f"  {p}" for p in report["problems"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="对照 Aham Survey 与 aham-design 的取值")
    parser.add_argument("--tokens", type=Path, help="aham-design 的 tokens.json")
    parser.add_argument("--survey", type=Path, default=SURVEY, help="apps/survey 目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--strict", action="store_true", help="有未解释的差异也返回 1")
    args = parser.parse_args(argv)
    tokens = args.tokens or Path(os.environ.get("AHAM_DESIGN_TOKENS") or ROOT / "plugins/aham-design/tokens.json")
    if not tokens.is_file():
        print("找不到 aham-design 的 tokens.json，用 --tokens 指定", file=sys.stderr)
        return 2
    report = compare((args.survey / SWIFT).read_text(encoding="utf-8"),
                     json.loads(tokens.read_text(encoding="utf-8")), args.survey)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else show(report))
    return 1 if report["problems"] or (args.strict and report["counts"][UNEXPLAINED]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
