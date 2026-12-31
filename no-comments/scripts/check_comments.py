#!/usr/bin/env python3
"""check_comments.py — no-comments skill 的机械扫描器：检查 diff 新增行里的低质注释。

判定哲学（完整版见同目录上级 SKILL.md）：默认处理 + 白名单 + 约束升级。
  默认处理（阻断）：约束说教（"do not remove"/IMPORTANT/别删/workaround…）、
                   注释掉的死代码（≥2 连续行且每行 ≥2 个代码特征）、裸 lint 抑制
                   （@ts-ignore / 无规则名理由的 eslint-disable / bare noqa…）。
  警告（不阻断）：@ts-expect-error、带规则名+理由的 eslint-disable-next-line、
                  # noqa: CODE、分隔线横幅。
  白名单（放行）：文件头 5 行内的版权/许可证、工具指令（prettier-ignore 等）、
                  带外链/issue 引用的外部约束（workaround 带 #123 就是最想保留的那类）、
                  仓库 .no-comments.json 的 allow_patterns。

用法:
  python3 -I check_comments.py [--repo PATH] [--base REF] [--report-only] [--json]
            [--resolved-by FILE:LINE]... [--resolved-by deleted --reason "..."]
            [--max-show N] [--verbose]
  退出码 0 干净（或 report-only / 约束类已凭证据关闭）/ 1 有阻断级 findings /
  2 用法·IO·git·配置错误（守卫层按 fail-open 处理 2）。

diff 来源：first-parent 非 merge 提交的 patch（git log --first-parent --no-merges -p
<base>..HEAD）。基线漂移安全：upstream 合进来的行会用「base 文件里已存在同文本」过滤掉；
开发期 add 后又删的行用「HEAD 文件里已不存在同文本」过滤掉——只报真正会进 PR 的行。
已知机械层盲区（由 MODEL_REVIEW 注释卫生维度兜底，见 SKILL.md）：块注释跨未变更行
打开时新增行不可见、语义级叙述注释无关键词特征、纯删除 vs 升级的选择不可机械验证
（--resolved-by 只是声明，不是绑定）。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 注释语法表：扩展名 -> (行注释标记, 块注释对)；无样式的扩展名直接跳过（.md 等散文天然不在表内）
# ---------------------------------------------------------------------------

LINE_C = ["//"]
BLOCK_C = [("/*", "*/")]
HASH = (["#"], [])
DASH = (["--"], [])
XML = ([], [("<!--", "-->")])

STYLES = {}
for _ext in ("js", "jsx", "ts", "tsx", "mjs", "cjs", "c", "h", "cc", "cpp", "hpp", "hh",
             "java", "kt", "kts", "swift", "m", "mm", "cs", "go", "rs", "php", "scala",
             "sc", "dart", "groovy", "sol", "vue", "svelte"):
    STYLES[_ext] = (LINE_C, BLOCK_C)
for _ext in ("py", "pyi", "pyw", "sh", "bash", "zsh", "fish", "rb", "rake", "gemspec",
             "podspec", "yml", "yaml", "toml", "ini", "cfg", "conf", "properties",
             "r", "pl", "pm", "tf", "hcl", "prisma", "graphql", "nix", "jl", "cr",
             "mk", "make", "dockerfile"):
    STYLES[_ext] = HASH
for _ext in ("sql", "lua"):
    STYLES[_ext] = DASH
for _ext in ("html", "htm", "xml", "svg", "xhtml", "xaml"):
    STYLES[_ext] = XML
SPECIAL_FILENAMES = {"dockerfile", "makefile", "jenkinsfile", "gnumakefile"}

SKIP_SUFFIXES = (".min.js", ".min.css", ".min.ts")
SKIP_PATH_PARTS = ("/node_modules/", "/vendor/", "/dist/", "/build/")

# ---------------------------------------------------------------------------
# 分类规则
# ---------------------------------------------------------------------------

LEGAL_RE = re.compile(r"copyright|license|spdx|licensed", re.I)
TOOL_DIRECTIVE_RE = re.compile(
    r"prettier-ignore|rustfmt::skip|@formatter:(?:off|on)|\bfmt:\s*(?:off|on)"
    r"|clang-format:\s*(?:off|on)|swiftlint:disable|biome-ignore|deno-lint-ignore"
    r"|ktlint-disable|scalafmt:\s*\{",
    re.I,
)
URL_RE = re.compile(r"https?://\S", re.I)
ISSUE_REF_RE = re.compile(r"(?:^|\s)#\d+\b")
PURE_LINK_RE = re.compile(r"^(?:https?://\S+|see\s+(?:#\d+|https?://\S+))\.?$", re.I)
# 横幅只指包文字的形式（==== Section ====）；纯分隔线是正常排版，不算
BANNER_RE = re.compile(r"^[=\-*#~]{2,}\s+\S.*?\s*[=\-*#~]{2,}$")

# (regex, severity, rule)；带注解的 eslint 放在裸 disable 之前优先命中
SUPPRESSIONS = [
    (re.compile(r"eslint-disable-next-line\s+[\w@/.-]+\s+--\s+\S"), "warn", "eslint-annotated"),
    (re.compile(r"@ts-ignore\b"), "block", "ts-ignore"),
    (re.compile(r"@ts-nocheck\b"), "block", "ts-nocheck"),
    (re.compile(r"@ts-expect-error\b"), "warn", "ts-expect-error"),
    (re.compile(r"eslint-disable\b"), "block", "eslint-disable"),
    (re.compile(r"#\s*noqa:\s*[A-Z]\w*"), "warn", "noqa-coded"),
    (re.compile(r"#\s*noqa\b(?!:)"), "block", "noqa-bare"),
    (re.compile(r"#\s*type:\s*ignore\["), "warn", "type-ignore-coded"),
    (re.compile(r"#\s*type:\s*ignore\b(?!\[)"), "block", "type-ignore-bare"),
    (re.compile(r"#\s*pylint:\s*disable=[\w,.-]+"), "warn", "pylint-coded"),
    (re.compile(r"#\s*pylint:\s*disable\b(?!=)"), "block", "pylint-bare"),
    (re.compile(r"//\s*nolint\b"), "warn", "nolint"),
]

# 约束说教关键词（大小写不敏感子串）；变通说明类单独处理（要求无外链/issue 引用才命中，
# 见 classify_comment 内独立分支——本文件的注释刻意不写那个英文关键词，防自门禁）
CONSTRAINT_EN = [
    "do not remove", "do not delete", "do not change", "do not modify",
    "do not touch", "do not reorder", "don't remove", "don't delete",
    "don't change", "don't touch", "must not be removed",
    "too risky", "fine for now", "important:",
]
CONSTRAINT_ZH = [
    "别删", "不要删", "勿删", "不能删", "别动", "不要动", "勿动", "不能动",
    "不要改", "勿改", "不要修改", "勿修改", "千万不要",
]
CONSTRAINT_RE = re.compile(
    "|".join(re.escape(k) for k in CONSTRAINT_EN) + "|"
    + "|".join(re.escape(k) for k in CONSTRAINT_ZH),
    re.I,
)

# 死代码特征（对剥离注释标记后的文本计分；每行 ≥2 分、连续 ≥2 行才报，压误报）
CODE_END_RE = re.compile(r"[;{}:]\s*$")
CODE_KW_RE = re.compile(
    r"^(?:if|for|while|switch|return|else|elif|try|catch|finally|function|def|class"
    r"|const|let|var|public|private|protected|static|void|import|export|package"
    r"|await|async|print|echo|System\.\w+|console\.\w+)\b"
)
CODE_ASSIGN_RE = re.compile(r"\w+\s*=\s*\S")
CODE_CALL_RE = re.compile(r"\w+\([^()]*\)\s*[;:]?\s*$")

# hunk 头只在 hunk 外识别（与 auto-issue scan-gate-diff 同一解析约定）
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def style_for(path: str):
    name = path.rsplit("/", 1)[-1].lower()
    if name in SPECIAL_FILENAMES:
        return HASH
    if any(path.endswith(s) for s in SKIP_SUFFIXES):
        return None
    if any(part in "/" + path for part in SKIP_PATH_PARTS):
        return None
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    return STYLES.get(ext)


# ---------------------------------------------------------------------------
# patch 解析：提取新增行 (path, new_lineno, text)，按文件保序
# ---------------------------------------------------------------------------

def parse_patch(patch_text: str):
    """Return {path: [(new_lineno, raw_text), ...]} for added lines, in order.
    hunk 按 old/new 计数耗尽退出，计数之外不再回头识别头（防 commit 正文伪头）。"""
    files: dict[str, list[tuple[int, str]]] = {}
    cur_path = None
    cur = None
    in_hunk = False
    old_left = new_left = new_lineno = 0
    for line in patch_text.splitlines():
        if in_hunk:
            tag = line[:1]
            if tag in ("+", "-", " ", "\\"):
                if tag == "+":
                    if cur is not None:
                        cur.append((new_lineno, line[1:]))
                    new_left -= 1
                    new_lineno += 1
                elif tag == "-":
                    old_left -= 1
                elif tag == " ":
                    old_left -= 1
                    new_left -= 1
                    new_lineno += 1
                # "\ No newline at end of file" 不计数
                if old_left <= 0 and new_left <= 0:
                    in_hunk = False
                continue
            # 计数耗尽或意外行：不消费该行，落回下方头识别
            in_hunk = False
        if line.startswith("diff --git "):
            cur_path, cur = None, None
        elif line.startswith("+++ "):
            target = line[4:].split("\t", 1)[0]
            if target != "/dev/null":
                cur_path = target[2:] if target.startswith("b/") else target
                cur = files.setdefault(cur_path, [])
        elif line.startswith("@@ "):
            m = HUNK_RE.match(line)
            if m and cur_path is not None:
                old_left = int(m.group(2)) if m.group(2) is not None else 1
                new_lineno = int(m.group(3))
                new_left = int(m.group(4)) if m.group(4) is not None else 1
                in_hunk = True
    return files


def extract_line_comment(markers, raw: str):
    """-> (is_pure_comment, comment_text) 对行注释标记；找不到返回 (False, '')。
    协议头（http://）不算注释；行内注释要求标记前是空白，避开字符串内的伪标记。"""
    stripped = raw.lstrip()
    for marker in markers:
        idx = stripped.find(marker)
        while idx > 0 and stripped[idx - 1] == ":":
            idx = stripped.find(marker, idx + len(marker))
        if idx == 0:
            return True, stripped[len(marker):]
        if idx > 0 and stripped[:idx].endswith((" ", "\t")):
            return False, stripped[idx + len(marker):]
    return (False, "")


def walk_file_lines(style, lines):
    """按顺序走一遍新增行，返回 [(lineno, is_pure_comment, comment_text)]。
    块注释：行首打开且未同行闭合 -> 进入块状态，后续新增行都算注释内容；
    行中打开 -> 行内文本（闭合）或空文本（块延续）。"""
    out = []
    line_markers, block_pairs = style
    in_block = False
    open_close = None
    for lineno, raw in lines:
        if in_block:
            _, cl = open_close
            if cl in raw:
                in_block = False
            out.append((lineno, True, raw.strip()))
            continue
        handled = False
        for op, cl in block_pairs:
            idx = raw.find(op)
            if idx < 0:
                continue
            if raw.strip().startswith(op):
                out.append((lineno, True, raw.strip()))
                if cl not in raw:
                    in_block, open_close = True, (op, cl)
            else:
                end = raw.find(cl, idx)
                if end >= 0:
                    out.append((lineno, False, raw[idx + len(op):end]))
                else:
                    out.append((lineno, False, ""))
                    in_block, open_close = True, (op, cl)
            handled = True
            break
        if handled:
            continue
        is_comment, text = extract_line_comment(line_markers, raw)
        out.append((lineno, is_comment, text))
    return out


def code_signal_count(text: str) -> int:
    s = text.strip()
    if not s:
        return 0
    n = 0
    if CODE_END_RE.search(s):
        n += 1
    if CODE_KW_RE.match(s):
        n += 1
    if CODE_ASSIGN_RE.search(s):
        n += 1
    if CODE_CALL_RE.search(s):
        n += 1
    return n


def classify_comment(lineno, text, allow_patterns):
    """-> None（放行）或 (rule, severity)。白名单优先于分类。"""
    if lineno <= 5 and LEGAL_RE.search(text):
        return None
    if TOOL_DIRECTIVE_RE.search(text):
        return None
    if PURE_LINK_RE.match(text.strip()):
        return None
    for pat in allow_patterns:
        if pat.search(text):
            return None
    for regex, severity, rule in SUPPRESSIONS:
        if regex.search(text):
            return (rule, severity)
    # 变通说明类外部约束：带 URL / issue 引用的放行（M2：这正是最想保留的注释）；
    # 该英文关键词不在 CONSTRAINT_RE 里，需独立判断
    low = text.lower()
    if "workaround" in low:
        if URL_RE.search(text) or ISSUE_REF_RE.search(text):
            return None
        return ("constraint-workaround", "block")
    if CONSTRAINT_RE.search(text):
        return ("constraint", "block")
    if BANNER_RE.match(text.strip()):
        return ("banner", "warn")
    return None


def find_deadcode_runs(line_infos, allow_patterns):
    """连续 ≥2 行纯注释、每行 ≥2 个代码特征 -> 报一次 dead-code。"""
    runs, start, buf = [], None, []
    for lineno, is_comment, text in line_infos:
        if is_comment and code_signal_count(text) >= 2 and not any(
            p.search(text) for p in allow_patterns
        ):
            if start is None:
                start = lineno
            buf.append((lineno, text))
        else:
            if len(buf) >= 2:
                runs.append((start, buf))
            start, buf = None, []
    if len(buf) >= 2:
        runs.append((start, buf))
    return runs


# ---------------------------------------------------------------------------
# git 交互
# ---------------------------------------------------------------------------

def git(repo: Path, args, timeout=15):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout
    )


def detect_base_ref(repo: Path, base_arg: str | None, config_base: str | None) -> str | None:
    """基线优先级：--base（守卫按 push 目标算出的远端跟踪 ref）> 配置 base >
    origin/HEAD -> develop/main 探测（#43：多开发线仓库 origin/HEAD 陈旧时探测会选错）。"""
    if base_arg:
        return base_arg
    if config_base:
        return config_base
    proc = git(repo, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
    candidates = []
    if proc.returncode == 0 and proc.stdout.strip().startswith("origin/"):
        candidates.append(proc.stdout.strip()[len("origin/"):])
    candidates += ["develop", "main"]
    for name in candidates:
        for ref in (f"origin/{name}", name):
            if git(repo, ["rev-parse", "--verify", "--quiet", ref]).returncode == 0:
                return ref
    return None


def file_line_set(repo: Path, ref: str, path: str) -> set[str] | None:
    proc = git(repo, ["show", f"{ref}:{path}"])
    if proc.returncode != 0:
        return None
    return {ln.strip() for ln in proc.stdout.splitlines()}


def load_config(root: Path):
    cfg_path = root / ".no-comments.json"
    if not cfg_path.exists():
        return {"disabled": False, "report_only": False, "allow_patterns": [], "base": None}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f".no-comments.json 解析失败: {exc}") from exc
    pats = []
    for p in raw.get("allow_patterns", []):
        try:
            pats.append(re.compile(p))
        except re.error as exc:
            raise RuntimeError(f".no-comments.json allow_patterns 正则无效 {p!r}: {exc}") from exc
    base = raw.get("base")
    if base is not None and not isinstance(base, str):
        raise RuntimeError(f".no-comments.json base 须为字符串 ref: {base!r}")
    if isinstance(base, str):
        # 豁免面校验（审查 M2）：HEAD/@/当前分支名的 diff 恒为空，等于未声明的
        # 整仓豁免（与 disabled 等效且不进 PR diff 可见面），配置即报错而非静默生效
        probe = base.strip()
        if probe in ("HEAD", "@"):
            raise RuntimeError(
                f".no-comments.json base 不得为 {probe!r}：diff 恒空，等于未声明的整仓豁免面")
        proc = git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
        cur = proc.stdout.strip() if proc.returncode == 0 else ""
        if cur and cur != "HEAD" and probe == cur:
            raise RuntimeError(
                f".no-comments.json base 指向当前分支 {cur!r}：diff 恒空，等于未声明的整仓豁免面")
    return {
        "disabled": bool(raw.get("disabled", False)),
        "report_only": bool(raw.get("report_only", False)),
        "allow_patterns": pats,
        "base": base,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def scan(repo: Path, base_ref: str, allow_patterns, evidence, deleted_reason):
    """-> (findings, added_map, notes)。findings: dict(rule, severity, file, line, text)。"""
    proc = git(repo, ["log", "--first-parent", "--no-merges", "--format=", "-p",
                      f"{base_ref}..HEAD"], timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"git log 失败: {proc.stderr.strip()[:200]}")
    files = parse_patch(proc.stdout)

    notes = []
    added_map = {}  # (path, line) -> is_pure_comment，供 --resolved-by 证据校验
    findings = []
    for path, lines in files.items():
        style = style_for(path)
        if style is None:
            continue
        rawmap = dict(lines)  # 行号 -> 原始行（含注释标记），过滤比对用
        infos = walk_file_lines(style, lines)
        for lineno, is_comment, _ in infos:
            added_map[(path, lineno)] = is_comment
        for lineno, is_comment, text in infos:
            hit = classify_comment(lineno, text, allow_patterns) if (is_comment or text) else None
            if hit:
                rule, severity = hit
                findings.append({"rule": rule, "severity": severity,
                                 "file": path, "line": lineno,
                                 "text": text.strip()[:160],
                                 "_ftext": rawmap.get(lineno, text)})
        for start, buf in find_deadcode_runs(infos, allow_patterns):
            findings.append({"rule": "dead-code", "severity": "block",
                             "file": path, "line": start,
                             "text": f"{len(buf)} 行注释掉的代码，起于: {buf[0][1].strip()[:120]}",
                             # 过滤用真实行文本（合成串/剥离标记后的文本都比对不上文件行）
                             "_ftext": rawmap.get(start, buf[0][1])})

    # 基线漂移与开发期抖动过滤：只报真正会进 PR 的行
    base_cache, head_cache = {}, {}
    filtered = []
    for f in findings:
        path = f["file"]
        text = f.get("_ftext", f["text"]).strip()
        if path not in base_cache:
            base_cache[path] = file_line_set(repo, base_ref, path)
            head_cache[path] = file_line_set(repo, "HEAD", path)
        base_lines, head_lines = base_cache[path], head_cache[path]
        if base_lines is not None and text in base_lines:
            notes.append(f"skip(基线已有): {path}:{f['line']}")
            continue
        if head_lines is not None and text not in head_lines:
            notes.append(f"skip(开发期已删/已改): {path}:{f['line']}")
            continue
        filtered.append(f)

    # 约束类证据关闭：--resolved-by 指向 diff 内新增的非注释行
    constraint = [f for f in filtered if f["rule"] in ("constraint", "constraint-workaround")]
    valid_evidence = False
    for ev in evidence:
        if ev == "deleted":
            continue
        path, _, line = ev.rpartition(":")
        key = (path, int(line)) if path and line.isdigit() else None
        if key is not None and key in added_map and not added_map[key]:
            valid_evidence = True
        else:
            notes.append(f"--resolved-by {ev} 不是本 diff 新增的非注释行，不作为证据")
    if constraint:
        if deleted_reason is not None:
            notes.append("--resolved-by deleted 与仍存在的约束类 findings 矛盾，维持阻断；"
                         "删除后重跑应无 findings")
        elif valid_evidence:
            notes.append(f"约束类 {len(constraint)} 条已凭新增证据行关闭（--resolved-by）；"
                         "注释本体仍需在 push 前删除，守卫会复查")
            filtered = [f for f in filtered if f not in constraint]
        elif "deleted" in evidence:
            notes.append("--resolved-by deleted 需要 --reason；缺省视为未声明")
    elif deleted_reason is not None:
        notes.append(f"纯删除声明已记录（reason: {deleted_reason}）；"
                     "请把该理由写进交付说明——机械层无法验证删除是否恰当")
    return filtered, added_map, notes


SEV_ORDER = {"block": 0, "warn": 1}


def format_report(repo, base_ref, report_only, findings, notes, max_show, verbose):
    head = f"no-comments: {repo} (base: {base_ref})"
    if report_only:
        head += " [report-only]"
    lines = [head]
    for n in notes:
        lines.append(f"  note: {n}")
    ordered = sorted(findings, key=lambda f: (SEV_ORDER[f["severity"]], f["file"], f["line"]))
    shown = ordered if verbose else ordered[:max_show]
    for f in shown:
        lines.append(f"  [{f['severity']}] {f['rule']:<20} {f['file']}:{f['line']}  {f['text']}")
    if len(ordered) > len(shown):
        lines.append(f"  ... 另有 {len(ordered) - len(shown)} 条，--verbose 查看")
    blocking = sum(1 for f in findings if f["severity"] == "block")
    warn = len(findings) - blocking
    lines.append(f"  summary: {blocking} blocking / {warn} warn")
    return "\n".join(lines), blocking, warn


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="no-comments diff 注释扫描器")
    ap.add_argument("--repo", default=".", help="仓库根（默认 cwd）")
    ap.add_argument("--base", default=None,
                    help="基线引用（默认：配置 base > 探测 origin/HEAD -> develop/main；"
                         "守卫按 push 目标传入远端跟踪 ref）")
    ap.add_argument("--report-only", action="store_true", help="只报告不阻断（迁移期/误报基线用）")
    ap.add_argument("--json", action="store_true", help="机器可读输出（守卫消费）")
    ap.add_argument("--resolved-by", action="append", default=[], metavar="FILE:LINE|deleted",
                    help="约束类 finding 的关闭证据：diff 内新增的非注释行位置，或 deleted")
    ap.add_argument("--reason", default=None, help="--resolved-by deleted 时的理由（进交付说明）")
    ap.add_argument("--max-show", type=int, default=30)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    try:
        root = Path(args.repo).expanduser().resolve()
        toplevel = git(root, ["rev-parse", "--show-toplevel"])
        if toplevel.returncode != 0:
            print(f"no-comments: {root} 不是 git 仓库: {toplevel.stderr.strip()[:120]}", file=sys.stderr)
            return 2
        root = Path(toplevel.stdout.strip())
        cfg = load_config(root)
        if cfg["disabled"]:
            if args.json:
                print(json.dumps({"disabled": True, "findings": [], "blocking": 0, "warn": 0}))
            return 0
        base_ref = detect_base_ref(root, args.base, cfg["base"])
        if base_ref is None:
            print("no-comments: 无法探测基线分支（origin/HEAD、develop、main 均不可用），用 --base 指定",
                  file=sys.stderr)
            return 2
        report_only = args.report_only or cfg["report_only"]
        findings, _added, notes = scan(root, base_ref, cfg["allow_patterns"],
                                       args.resolved_by, args.reason)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"no-comments: {exc}", file=sys.stderr)
        return 2

    blocking = sum(1 for f in findings if f["severity"] == "block")
    warn = len(findings) - blocking
    for f in findings:
        f.pop("_ftext", None)
    if args.json:
        print(json.dumps({"repo": str(root), "base": base_ref, "report_only": report_only,
                          "findings": findings, "blocking": blocking, "warn": warn,
                          "notes": notes}, ensure_ascii=False))
    else:
        text, _, _ = format_report(root, base_ref, report_only, findings, notes,
                                   args.max_show, args.verbose)
        print(text)
    if report_only:
        return 0
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
