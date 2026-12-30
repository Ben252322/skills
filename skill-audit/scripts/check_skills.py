#!/usr/bin/env python3
"""check_skills.py — skill-audit 的机械仓库检查（不靠模型眼力的部分直出）。

检查项（对应 SKILL.md 机械维度 M1-M4）：
  M1 引用完整性：各 SKILL.md frontmatter 合法性、正文反引号引用的本地路径存在性
     （~/ 开头的安装位引用属机器态，--skip-install 时跳过其存在性检查）；
  M2 安装漂移：仓库 copy vs ~/.claude/skills/<name> 安装 copy 逐文件 diff（repo-first
     约定的执行检查），并报告「装了但仓库没有」的 skills（仅列出，不评判；
     --skip-install 整项跳过，CI 等无安装目录的环境用）；
  M3 脚本可运行：scripts/*.py 跑 --help（rc 0/2 均算通过，argparse 缺参数即 2）、
     scripts/*.zsh 与 skill 根目录一层 *.zsh 跑 zsh -n 语法检查；
  M4 description 重叠：两两 description 的字符 bigram Jaccard 超阈值 → 列出候选对，
     交给审计会话裁定是否真有触发边界冲突（纯机械，粗筛）。

用法:
  python3 -I check_skills.py --repo <skills 仓库根> [--install-dir ~/.claude/skills]
      [--skip-install] [--strict] [--out JSON]
  python3 -I check_skills.py --self-check
退出码 0（发现项在 JSON 里，非错误）/ 1 --strict 且发现项非空 / 2 用法或仓库不存在。
"""

import argparse
import json
import os
import re
import subprocess
import sys

BACKTICK = re.compile(r"`([^`\n]+)`")
JACCARD_THRESHOLD = 0.30
# 引用存在性检查只认「像路径」的 token：含 / 且非 URL、非通配符模板、非 <占位符>
PATHISH = re.compile(r"[<>*$\{\}\]\(]|\bhttps?:")


def bigrams(s):
    s = re.sub(r"\s+", "", s.lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def frontmatter(path):
    """返回 (dict, error)。无 frontmatter 视为错误。"""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read(65536)
    except OSError as e:
        return {}, str(e)
    if not text.startswith("---"):
        return {}, "no frontmatter"
    end = text.find("\n---", 3)
    if end < 0:
        return {}, "unterminated frontmatter"
    meta = {}
    for line in text[3:end].strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, None


def referenced_paths_missing(skill_dir, repo_root, body, skip_home_refs=False):
    """SKILL.md 正文里反引号包着、像本地路径的 token，逐一存在性检查。"""
    missing = []
    seen = set()
    for tok in BACKTICK.findall(body):
        if tok in seen or PATHISH.search(tok) or not ("/" in tok or "." in os.path.basename(tok)):
            continue
        seen.add(tok)
        if tok.startswith("~"):
            # ~ 引用指向安装位/实例目录（机器态路径）：CI 等无安装目录环境下
            # 存在性检查必然误报，--skip-install 时跳过
            if skip_home_refs:
                continue
            cand = os.path.expanduser(tok)
        else:
            cands = [os.path.join(skill_dir, tok), os.path.join(repo_root, tok)]
            cand = next((c for c in cands if os.path.exists(c)), None)
            if cand is None:
                # 允许是「目录名提及」（如 `auto-issue/scripts` 真实存在时不算缺失）
                continue
        if not os.path.exists(cand):
            missing.append(tok)
    return missing


def walk_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
        for name in filenames:
            out.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted(out)


def diff_trees(repo_skill, install_skill):
    """返回 (only_repo, only_install, changed)。内容级比较（shallow=False）。"""
    import filecmp
    repo_files = set(walk_files(repo_skill)) if os.path.isdir(repo_skill) else set()
    inst_files = set(walk_files(install_skill)) if os.path.isdir(install_skill) else set()
    changed = []
    for rel in sorted(repo_files & inst_files):
        a = os.path.join(repo_skill, rel)
        b = os.path.join(install_skill, rel)
        try:
            if not filecmp.cmp(a, b, shallow=False):
                changed.append(rel)
        except OSError:
            changed.append(rel)
    return sorted(repo_files - inst_files), sorted(inst_files - repo_files), changed


def check_scripts(skill_dir):
    problems = []
    # skill 根目录一层的 *.zsh 入口（run-audit.zsh / run-batch.zsh 等 launchd 入口
    # 不在 scripts/ 下），M3 同样做语法检查
    for name in sorted(os.listdir(skill_dir)):
        path = os.path.join(skill_dir, name)
        if os.path.isfile(path) and name.endswith(".zsh"):
            rc = subprocess.run(["zsh", "-n", path], capture_output=True).returncode
            if rc != 0:
                problems.append(f"{name}: zsh -n rc={rc}")
    scripts_dir = os.path.join(skill_dir, "scripts")
    if not os.path.isdir(scripts_dir):
        return problems
    for name in sorted(os.listdir(scripts_dir)):
        path = os.path.join(scripts_dir, name)
        if not os.path.isfile(path):
            continue
        if name.endswith(".py"):
            rc = subprocess.run(
                [sys.executable, "-I", path, "--help"],
                capture_output=True).returncode
            if rc not in (0, 2):
                problems.append(f"scripts/{name}: --help rc={rc}")
        elif name.endswith(".zsh"):
            rc = subprocess.run(["zsh", "-n", path], capture_output=True).returncode
            if rc != 0:
                problems.append(f"scripts/{name}: zsh -n rc={rc}")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", help="skills 源码仓库根（仅 --self-check 时可缺省）")
    ap.add_argument("--install-dir", default=os.path.expanduser("~/.claude/skills"))
    ap.add_argument("--out", help="JSON 输出路径（缺省 stdout）")
    ap.add_argument("--skip-install", action="store_true",
                    help="跳过安装位机器态检查：M2 漂移 + M1 的 ~ 引用存在性"
                         "（CI 等无安装目录的环境；hooks 检查不受此 flag 控制）")
    ap.add_argument("--strict", action="store_true",
                    help="发现项非空时退出码 1（M4 overlap 只告警不参与；CI 配 "
                         "--skip-install 即 M1/M3 门禁）")
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        print("ok: imports and argparse fine")
        return 0
    if not args.repo:
        ap.error("--repo is required (omittable only with --self-check)")

    if not os.path.isdir(args.repo):
        print(f"repo missing: {args.repo}", file=sys.stderr)
        return 2

    skills = sorted(
        d for d in os.listdir(args.repo)
        if os.path.isdir(os.path.join(args.repo, d))
        and not d.startswith((".", "_"))
        and os.path.isfile(os.path.join(args.repo, d, "SKILL.md"))
    )

    findings = {"repo": args.repo, "skills": {}, "install_only_skills": [],
                "overlap_pairs": [], "hook_refs_missing": []}
    descs = {}

    for name in skills:
        skill_dir = os.path.join(args.repo, name)
        md_path = os.path.join(skill_dir, "SKILL.md")
        meta, fm_err = frontmatter(md_path)
        with open(md_path, encoding="utf-8") as f:
            body = f.read()
        entry = {
            "frontmatter_error": fm_err,
            "name_mismatch": bool(meta.get("name") and meta["name"] != name),
            "description_len": len(meta.get("description", "")),
            "body_lines": body.count("\n") + 1,
            "missing_refs": referenced_paths_missing(skill_dir, args.repo, body,
                                                     skip_home_refs=args.skip_install),
            "script_problems": check_scripts(skill_dir),
            "drift": None,
        }
        install_skill = os.path.join(args.install_dir, name)
        if args.skip_install:
            pass
        elif os.path.isdir(install_skill):
            only_repo, only_inst, changed = diff_trees(skill_dir, install_skill)
            if only_repo or only_inst or changed:
                entry["drift"] = {"only_in_repo": only_repo,
                                  "only_in_install": only_inst, "changed": changed}
        else:
            entry["drift"] = {"note": "not installed (no dir in install-dir)"}
        findings["skills"][name] = entry
        if meta.get("description"):
            descs[name] = meta["description"]

    # M4: description 两两重叠粗筛
    names = sorted(descs)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ga, gb = bigrams(descs[a]), bigrams(descs[b])
            if ga and gb:
                j = len(ga & gb) / len(ga | gb)
                if j >= JACCARD_THRESHOLD:
                    findings["overlap_pairs"].append(
                        {"a": a, "b": b, "jaccard": round(j, 3)})

    # 安装目录里存在但仓库没有的 skills（仅列出；--skip-install 时整个 M2 跳过）
    if not args.skip_install and os.path.isdir(args.install_dir):
        findings["install_only_skills"] = sorted(
            d for d in os.listdir(args.install_dir)
            if os.path.isdir(os.path.join(args.install_dir, d))
            and not d.startswith((".", "_")) and d not in skills
        )

    # hooks（用户 settings.json）里引用的 skill 脚本路径存在性。
    # 只认 ~/ 前缀或 /Users/<name>/ 开头的完整路径：settings 里的 shell 片段常含
    # $HOME 变量，正则会截出半截路径（如 /.orca/...），按不存在报就是误报。
    settings = os.path.expanduser("~/.claude/settings.json")
    if os.path.isfile(settings):
        try:
            with open(settings, encoding="utf-8") as f:
                raw = f.read()
            for tok in set(re.findall(r"~/[\w./-]+\.(?:py|zsh|sh)|/Users/[\w./-]+\.(?:py|zsh|sh)", raw)):
                cand = os.path.expanduser(tok)
                if not os.path.exists(cand):
                    findings["hook_refs_missing"].append(tok)
        except (OSError, ValueError) as e:
            findings["hook_refs_missing"].append(f"<settings unreadable: {e}>")

    payload = json.dumps(findings, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(payload)
    else:
        print(payload)
    n_issues = sum(
        bool(e["frontmatter_error"] or e["name_mismatch"] or e["missing_refs"]
             or e["script_problems"] or e["drift"])
        for e in findings["skills"].values()
    )
    skip_mark = " [skip-install]" if args.skip_install else ""
    print(f"skills-check{skip_mark}: {len(skills)} repo skills / {n_issues} with findings / "
          f"{len(findings['overlap_pairs'])} overlap pairs / "
          f"{len(findings['install_only_skills'])} install-only", file=sys.stderr)
    if args.strict and n_issues:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
