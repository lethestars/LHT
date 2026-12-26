#!/usr/bin/env python3
"""《阳明宇宙·第三部》正文自动审核脚本（第一阶段：规则与启发式硬检）。

用法：
  python3 scripts/prose_audit.py <章节文件路径>
  python3 scripts/prose_audit.py --latest
  python3 scripts/prose_audit.py --all
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAPTER_RE = re.compile(r"^第(\d+)章·(.+)\.md$")

# 中文引号提取（兼容 “…” 与 「…」）
DIALOGUE_RE = re.compile(r"(?:“([^”\n]+)”|「([^」\n]+)」)")

# 精确尺寸（将「长X厘米、粗Y厘米」成对算作 1 次数值提及）
CN_NUM = r"[一二三四五六七八九十两半百零]+"
STAT_RE = re.compile(
    rf"(?:长?达?{CN_NUM}(?:厘米|公分)[、，,与和之]{0,4}粗?达?{CN_NUM}(?:厘米|公分)|{CN_NUM}(?:吋|厘米|公分))"
)
DIALOGUE_SIZE_RE = re.compile(rf"(?:{CN_NUM}|\d+)(?:吋|厘米|公分)")

# 年龄标签
AGE_RE = re.compile(r"(?:十[八九]|二十[一二三四五六七八九]?|三十[一二三四五六七八九]?|四十[一二三四五六七八九]?)岁")

# 绝对红线词（严重）
BANNED_SEVERE: list[tuple[str, re.Pattern[str], str]] = [
    ("禁吻红线", re.compile(r"(?<!口)(?<!吻)吻(?!合)"), "全书禁吻戏，请改用啃咬/贴颈/蹭脸等猛男动作"),
    ("违禁套话/怪词", re.compile(r"排山倒海|暴力美学|老奶妈|泄完|快拍|前液"), "踩雷套话或生造怪词，请替换为自然中文表达"),
    ("指令式高潮", re.compile(r"一起.{0,8}(?:收尾|灌透|射完|结束)|灌透收尾"), "高潮须生理自然触发，禁喊口号式指令高潮"),
]

# 语境敏感词（中等）
WARN_MEDIUM: list[tuple[str, re.Pattern[str], str]] = [
    ("夸张心理套话", re.compile(r"日思夜想|梦寐以求"), "心理描写偏浮夸，建议改为更真实克制的情绪"),
    ("时间/校园穿帮词", re.compile(r"放?暑假|刚开学|开学第一|驱寒"), "当前时间线为学期中且非驱寒设定，请核对语境"),
    ("夏季金属冰凉核对", re.compile(r"(?:冰凉|好冰).{0,10}(?:铁|钢|栏杆|扶手|单杠|器械|金属|门把)|(?:铁|钢|栏杆|扶手|单杠|器械|金属|门把).{0,10}(?:冰凉|好冰)"), "夏季金属通常温热而非冰凉，请核对体感"),
    ("师生称呼核对", re.compile(r"学弟"), "若为老师/教练对学生场景，应称「学生」而非「学弟」"),
]

# 口交含物说话启发式（排除「吞吞吐吐」）
ORAL_IN_RE = re.compile(r"含着|含住|(?<!吞)吞吐(?!吐)|深喉|塞满.{0,6}嘴|顶到喉咙|含进嘴|嘴里.{0,6}(?:肉棒|大屌|鸡巴|龟头|硬物)")
ORAL_OUT_RE = re.compile(r"吐出|松开嘴|松了口|抽出来|滑出来|拔出|离开.{0,4}嘴|喘着气|抹了抹嘴")

# 勃起耗时异常（仅匹配真正的勃起动词，排除「硬生生」等副词）
ERECTION_VERBS = r"(?:完全硬|彻底硬|硬起来|硬透|硬挺|勃起|充血挺立|胀硬|含硬|撸硬|撑硬|涨硬)"
ERECTION_MIN_RE = re.compile(rf"(?:{ERECTION_VERBS}.{{0,20}}分钟|分钟.{{0,20}}{ERECTION_VERBS})")

# 同段半硬与硬如铁杆矛盾
HALF_HARD_RE = re.compile(r"半软|半硬|还没完全硬")
ROCK_HARD_RE = re.compile(r"硬如铁|硬得发烫|彻底硬透|坚硬如铁|硬邦邦")

# 常见易刷屏头衔/爱称
LABEL_PATTERNS: list[tuple[str, re.Pattern[str], int]] = [
    ("总监标签", re.compile(r"(?:设计|帅气|年轻)?总监"), 4),
    ("小骚鬼爱称", re.compile(r"小骚鬼"), 3),
    ("宝贝/乖乖类", re.compile(r"小宝贝|小乖乖"), 3),
]

# 时间锚点词
TIME_ANCHOR_RE = re.compile(r"(?:十几|二十|三十|几)分钟|半小时|一刻钟|十几秒|几十秒|半分钟|十来分钟")


@dataclass
class Finding:
    severity: str  # 严重 | 中等 | 轻微
    category: str
    line: int
    evidence: str
    suggestion: str


def snippet(text: str, start: int, end: int, radius: int = 16) -> str:
    s = max(0, start - radius)
    e = min(len(text), end + radius)
    raw = text[s:e].replace("\n", " ")
    prefix = "…" if s > 0 else ""
    suffix = "…" if e < len(text) else ""
    return f"{prefix}{raw}{suffix}"


def audit_file(path: str) -> tuple[list[Finding], dict[str, object]]:
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()

    findings: list[Finding] = []
    full_text = "\n".join(lines)

    # 判断主要出场角色，用于特定人设红线
    has_ajie = bool(re.search(r"邵晓杰|阿杰", full_text))
    has_jiekai = bool(re.search(r"陈杰楷|杰楷", full_text))

    stat_hits: list[tuple[int, str]] = []
    age_hits: list[tuple[int, str]] = []
    label_hits: dict[str, list[int]] = {name: [] for name, _, _ in LABEL_PATTERNS}
    long_dialogues: list[tuple[int, int, str]] = []
    dialogue_chars = 0
    body_chars = 0
    consecutive_no_dialogue = 0
    max_no_dialogue_run = 0
    max_no_dialogue_end_line = 0

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue

        # 第1行若是章标题（# 第N章…），允许数字和单个 #
        is_title = idx == 1 and stripped.startswith("# ")
        if is_title:
            if "**" in stripped or "×" in stripped:
                findings.append(Finding("严重", "格式红线", idx, stripped, "标题禁止出现 ** 或 ×"))
            continue

        body_chars += len(stripped)

        # 1. 格式红线
        if re.match(r"^#{2,6}\s", stripped):
            findings.append(Finding("严重", "格式红线", idx, stripped[:30], "正文禁止出现小标题"))

        if "**" in stripped:
            m = re.search(r"\*\*", stripped)
            findings.append(Finding("严重", "格式红线", idx, snippet(stripped, m.start(), m.end()), "正文禁止使用 ** 粗体标记"))

        if "×" in stripped:
            m = re.search(r"×", stripped)
            findings.append(Finding("严重", "格式红线", idx, snippet(stripped, m.start(), m.end()), "正文禁止使用 × 乘号"))

        for m in re.finditer(r"[A-Za-z]+", stripped):
            findings.append(Finding("严重", "英文残留", idx, snippet(stripped, m.start(), m.end()), "正文须纯简体中文，剔除英文字符"))

        for m in re.finditer(r"\d+", stripped):
            findings.append(Finding("严重", "阿拉伯数字残留", idx, snippet(stripped, m.start(), m.end()), "正文数字请改为中文数字"))

        # 2. 绝对红线词
        for cat, pat, tip in BANNED_SEVERE:
            for m in pat.finditer(stripped):
                findings.append(Finding("严重", cat, idx, snippet(stripped, m.start(), m.end()), tip))

        # 3. 语境敏感词
        for cat, pat, tip in WARN_MEDIUM:
            for m in pat.finditer(stripped):
                findings.append(Finding("中等", cat, idx, snippet(stripped, m.start(), m.end()), tip))

        # 4. 特定角色称呼/口癖红线
        if has_ajie and re.search(r"邵晓杰|阿杰", stripped):
            for m in re.finditer(r"老子|老赵", stripped):
                findings.append(
                    Finding("严重", "人设口癖/称呼", idx, snippet(stripped, m.start(), m.end()), "阿杰不说「老子」，称赵霆宇为「赵队」而非「老赵」")
                )
            for m in re.finditer(r"刺头", stripped):
                findings.append(Finding("中等", "人设用词", idx, snippet(stripped, m.start(), m.end()), "阿杰/杰楷已成长，慎用「刺头」标签"))
        elif has_jiekai and re.search(r"陈杰楷|杰楷", stripped):
            for m in re.finditer(r"刺头", stripped):
                findings.append(Finding("中等", "人设用词", idx, snippet(stripped, m.start(), m.end()), "杰楷慎用「刺头」标签"))

        if has_jiekai:
            for m in re.finditer(r"严队", stripped):
                findings.append(
                    Finding("中等", "人设称呼", idx, snippet(stripped, m.start(), m.end()), "陈杰楷通常直呼「严立锋」全名，核对此处是否为他人所喊")
                )

        # 5. 对话检查
        dialogues = list(DIALOGUE_RE.finditer(stripped))
        if dialogues:
            consecutive_no_dialogue = 0
            for dm in dialogues:
                dtext = dm.group(1) or dm.group(2) or ""
                dialogue_chars += len(dtext)
                if "龟头" in dtext:
                    findings.append(Finding("严重", "口语医学词", idx, f"“{dtext[:36]}”", "对话中禁用书面医学词「龟头」，改用自然口语"))
                sm = DIALOGUE_SIZE_RE.search(dtext)
                if sm:
                    findings.append(Finding("严重", "对话目测报数", idx, f"“{dtext[:40]}”", "对话中忌凭肉眼报精确厘米/吋数，改为感官夸赞"))
                if len(dtext) > 48:
                    long_dialogues.append((idx, len(dtext), dtext))
        else:
            consecutive_no_dialogue += 1
            if consecutive_no_dialogue > max_no_dialogue_run:
                max_no_dialogue_run = consecutive_no_dialogue
                max_no_dialogue_end_line = idx

        # 6. 嘴里含物说话启发式
        if dialogues and ORAL_IN_RE.search(stripped) and not ORAL_OUT_RE.search(stripped):
            findings.append(
                Finding("中等", "口交说话核对", idx, stripped[:45] + "…", "同段出现含吞动作与对话，请核对说话人是否正含着性器")
            )

        # 7. 生理逻辑：勃起耗时与同段软硬矛盾
        m_erect = ERECTION_MIN_RE.search(stripped)
        if m_erect:
            findings.append(
                Finding("严重", "勃起耗时异常", idx, snippet(stripped, m_erect.start(), m_erect.end()), "勃起过程应为十几秒到几十秒，不宜用分钟计")
            )
        if HALF_HARD_RE.search(stripped) and ROCK_HARD_RE.search(stripped):
            findings.append(
                Finding("中等", "软硬状态核对", idx, stripped[:45] + "…", "同段同时出现半软/半硬与硬如铁杆，请核对是否有明确充血过渡")
            )

        # 8. 统计精确数值 / 年龄 / 刷屏标签
        for m in STAT_RE.finditer(stripped):
            stat_hits.append((idx, m.group(0)))
        for m in AGE_RE.finditer(stripped):
            age_hits.append((idx, m.group(0)))
        for name, pat, _ in LABEL_PATTERNS:
            for _ in pat.finditer(stripped):
                label_hits[name].append(idx)

    # 汇总类检查
    if len(stat_hits) > 6:
        sample = "、".join(f"L{ln}:{val}" for ln, val in stat_hits[:8])
        findings.append(
            Finding("中等", "数值偏密", stat_hits[0][0], f"共 {len(stat_hits)} 次（{sample}…）", "精确尺寸建议控制在 4–6 次内，仅留首次露出与高潮节点")
        )

    if len(age_hits) > 3:
        sample = "、".join(f"L{ln}:{val}" for ln, val in age_hits[:6])
        findings.append(
            Finding("中等", "年龄标签刷屏", age_hits[0][0], f"共 {len(age_hits)} 次（{sample}）", "年龄介绍点到为止（建议 ≤3 次），避免反复提醒")
        )

    for name, _, limit in LABEL_PATTERNS:
        hits = label_hits[name]
        if len(hits) > limit:
            line_str = ",".join(f"L{ln}" for ln in hits[:8])
            findings.append(
                Finding("中等", f"标签刷屏({name})", hits[0], f"共 {len(hits)} 次（{line_str}）", f"同类头衔/爱称建议控制在 {limit} 次以内，避免出戏")
            )

    for ln, length, dtext in long_dialogues:
        findings.append(
            Finding("轻微", "长对话提醒", ln, f"({length}字) “{dtext[:38]}…”", "检查是否偏说明书/自述腔，可拆短句或切入动作打断")
        )

    if max_no_dialogue_run >= 7:
        findings.append(
            Finding("轻微", "连续无对话段", max_no_dialogue_end_line, f"连续 {max_no_dialogue_run} 段无对话（至 L{max_no_dialogue_end_line}）", "核对节奏是否偏闷，必要时穿插短句互动")
        )

    time_anchors = len(TIME_ANCHOR_RE.findall(full_text))
    if time_anchors == 0:
        findings.append(Finding("轻微", "缺少时间锚点", 1, "全文未检出明显时长锚点词", "建议在回合/射精处自然带出十几秒、十几分钟等时间感"))

    stats = {
        "file": os.path.basename(path),
        "chars": body_chars,
        "lines": len(lines),
        "dialogue_ratio": round(dialogue_chars / body_chars * 100, 1) if body_chars else 0.0,
        "stat_count": len(stat_hits),
        "age_count": len(age_hits),
        "time_anchors": time_anchors,
        "counts": Counter(f.severity for f in findings),
    }
    return findings, stats


def print_report(findings: list[Finding], stats: dict[str, object]) -> None:
    counts: Counter[str] = stats["counts"]  # type: ignore[assignment]
    s_cnt, m_cnt, l_cnt = counts["严重"], counts["中等"], counts["轻微"]
    verdict = "需返工" if (s_cnt > 0 or m_cnt >= 3) else ("局部微调" if (m_cnt > 0 or l_cnt > 0) else "通过")

    print(f"=== 自动审核报告：{stats['file']} ===")
    print(
        f"字数: {stats['chars']}｜对话占比: {stats['dialogue_ratio']}%｜"
        f"数值出现: {stats['stat_count']}次｜年龄标签: {stats['age_count']}次｜时间锚点: {stats['time_anchors']}处"
    )
    print(f"初审结论: 【{verdict}】（严重 {s_cnt} / 中等 {m_cnt} / 轻微 {l_cnt}）")
    if not findings:
        print("未检出规则异常。请继续执行第二阶段 AI 中文小说精审清单。")
        return

    order = {"严重": 0, "中等": 1, "轻微": 2}
    for f in sorted(findings, key=lambda x: (order[x.severity], x.line)):
        print(f"- [{f.severity}] L{f.line} {f.category}｜{f.evidence} → {f.suggestion}")


def discover_chapters() -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for fn in os.listdir(BASE):
        m = CHAPTER_RE.match(fn)
        if m:
            found.append((int(m.group(1)), os.path.join(BASE, fn)))
    return sorted(found)


def main() -> int:
    parser = argparse.ArgumentParser(description="阳明宇宙·第三部 正文自动审核脚本")
    parser.add_argument("files", nargs="*", help="要审核的章节文件路径")
    parser.add_argument("--latest", action="store_true", help="审核编号最新的章节")
    parser.add_argument("--all", action="store_true", help="审核全部章节（仅输出汇总）")
    args = parser.parse_args()

    targets: list[str] = []
    if args.all:
        targets = [p for _, p in discover_chapters()]
    elif args.latest:
        chs = discover_chapters()
        if not chs:
            print("未找到任何 第N章·….md 文件")
            return 1
        targets = [chs[-1][1]]
    elif args.files:
        targets = args.files
    else:
        parser.print_help()
        return 1

    has_severe = False
    if args.all:
        for p in targets:
            findings, stats = audit_file(p)
            c: Counter[str] = stats["counts"]  # type: ignore[assignment]
            if c["严重"] > 0:
                has_severe = True
            print(f"{stats['file']}: 严重={c['严重']} 中等={c['中等']} 轻微={c['轻微']} (字数={stats['chars']})")
    else:
        for p in targets:
            findings, stats = audit_file(p)
            print_report(findings, stats)
            if stats["counts"]["严重"] > 0:  # type: ignore[index]
                has_severe = True

    return 1 if has_severe else 0


if __name__ == "__main__":
    sys.exit(main())
