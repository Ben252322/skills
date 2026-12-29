#!/usr/bin/env python3
"""collect_sessions.py — skill-audit 的机械预筛（会话 transcript → 信号 digest）。

全部 ~/.claude/projects/*/*.jsonl 里 mtime 晚于窗口起点的会话，流式抽取审计信号，
输出紧凑 JSON digest——审计会话只消费 digest，不读 transcript 原文（2.5GB 量级 + 隐私最小面）。
窗口按行时间戳收紧：start 早于窗口的旧会话（文件 mtime 被新活动刷新）只统计窗口内的行，
避免跨窗口信号污染；元数据（title/cwd/start/end/bytes）仍取全文件以保可辨识。

抽取信号（对应 SKILL.md 会话信号维度 S1-S7）：
  - 档位与 token 成本（模型分布、usage 求和）
  - 用户短消息（纠正/反馈候选）+ 斜杠命令使用
  - Skill / Agent 子代理调用清单
  - 工具报错计数 + 权限拒绝识别（allowlist 缺口）
  - 中断计数、hook 非零退出
  - ai-title（会话主题，供漏触发判定）

用法:
  python3 -I collect_sessions.py --since-epoch <float> --out <digest.json> \
      [--projects-dir DIR] [--days N] [--max-total-bytes N]
  python3 -I collect_sessions.py --self-check
退出码 0 成功 / 2 用法或 IO 错误。窗口内无任何新会话也输出空 digest（退出 0），
由调用方决定「空窗口是否值得跑审计会话」。
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime

# 权限拒绝的识别关键词（fail-open：识别不出就归普通工具错误，只影响分类不影响计数）
PERMISSION_KEYWORDS = (
    "requires approval",
    "permission",
    "denied",
    "doesn't want to proceed",
    "rejected",
)
MAX_SAMPLE_CHARS = 240
SKILLS_DIR = os.path.expanduser("~/.claude/skills")


def iso_to_epoch(ts):
    """ISO 时间戳 → epoch 秒；解析失败返回 None（fail-open：该行按窗口内处理）。"""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def command_word(text, tag):
    """<tag>/foo args</tag> → 命令词 foo（去斜杠取首 token）；无闭合标签/空内容返回 None。"""
    open_tag = f"<{tag}>"
    end = text.find(f"</{tag}>")
    if end <= 0:
        return None
    inner = text[len(open_tag):end].strip()
    return inner.lstrip("/").split()[0] if inner else None


def is_installed_skill(word):
    """命令词是否对应已装的 user-scope skill（机械判定：目录存在）。

    挡住 /clear、/help 类内建命令混入 skills_invoked（调用频率是 D6 deprecate 判据，宁缺勿污）；
    插件形态 skill（plugin:name）目录不在 SKILLS_DIR 下，不计入——斜杠命令本身仍进 slash_commands。
    """
    return bool(word) and os.path.isdir(os.path.join(SKILLS_DIR, word))


def extract_text(content):
    """user/assistant message.content → 纯文本块列表（跳过 tool_result 等非文本块）。"""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        b.get("text", "")
        for b in content
        if isinstance(b, dict) and b.get("type") == "text"
    ]


def is_noise(text):
    """注入类文本不算用户话语。斜杠命令包装（command-message/name）不在表内：
    在调用侧先行归类（见 parse_session_file），放这里会让命名分支变成死代码。"""
    for prefix in (
        "<system-reminder>",
        "<command-args>",
        "<local-command",
        "Caveat:",
        "<task-notification>",
        "Base directory for this skill:",
    ):
        if text.startswith(prefix):
            return True
    # SKILL.md 正文标题注入（「# <skill 名>… Skill」）窄匹配：只认首行形态，避免误伤手写 markdown 标题
    first_line = text.split("\n", 1)[0]
    if first_line.startswith("# ") and first_line.endswith(" Skill"):
        return True
    return False


def parse_session_file(path, since_epoch=None):
    """单个 transcript → session digest dict。坏行跳过（transcript 尾部可能有半截行）。

    since_epoch 非空时按行时间戳收紧窗口：会话 start 早于窗口的旧会话只统计窗口内的行
    （in_window=False 的行不计任何信号），元数据仍取全文件。
    """
    sess = {
        "file": path,
        "mtime": os.path.getmtime(path),
        "bytes": os.path.getsize(path),
        "session_id": None,
        "cwd": None,
        "git_branch": None,
        "title": None,
        "start": None,
        "end": None,
        "user_msgs": 0,
        "user_texts": [],  # 真实用户话语（短消息在前，见 sort_key）
        "interrupts": 0,
        "slash_commands": [],
        "sidechain_lines": 0,
        "models": {},
        "tokens": {"input": 0, "cache_read": 0, "cache_create": 0, "output": 0},
        "assistant_msgs": 0,
        "tool_uses": {},
        "skills_invoked": [],
        "subagent_types": [],
        "tool_errors": 0,
        "permission_denials": 0,
        "error_samples": [],  # 最多 2 条截断样本（含权限拒绝）
        "hook_failures": 0,
        "hook_samples": [],
    }
    seen_cwd = False
    old_session = False  # 会话 start 早于窗口起点；True 后逐行按时间戳过滤信号
    last_slash_word = None  # 相邻包装块（message+name 成对出现）按同词去重，只记一次
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("type")
            ts = d.get("timestamp")
            line_epoch = iso_to_epoch(ts) if ts else None
            if ts:
                if sess["start"] is None:
                    sess["start"] = ts
                    old_session = (line_epoch is not None
                                   and since_epoch is not None
                                   and line_epoch < since_epoch)
                sess["end"] = ts
            in_window = not (old_session
                             and line_epoch is not None
                             and line_epoch < since_epoch)
            if sess["session_id"] is None and d.get("sessionId"):
                sess["session_id"] = d["sessionId"]
            if not seen_cwd and d.get("cwd"):
                sess["cwd"] = d["cwd"]
                seen_cwd = True
            if d.get("gitBranch") and not sess["git_branch"]:
                sess["git_branch"] = d["gitBranch"]
            if t == "ai-title" and d.get("title"):
                sess["title"] = d["title"]

            if not in_window:
                continue

            if d.get("isSidechain"):
                sess["sidechain_lines"] += 1

            # hook 结果（attachment）：非零退出 = hook 故障信号
            att = d.get("attachment")
            if isinstance(att, dict) and att.get("exitCode") not in (0, None):
                sess["hook_failures"] += 1
                if len(sess["hook_samples"]) < 2:
                    sess["hook_samples"].append(
                        {
                            "hook": att.get("hookName"),
                            "exit": att.get("exitCode"),
                            "stderr": (att.get("stderr") or "")[:MAX_SAMPLE_CHARS],
                        }
                    )

            msg = d.get("message")
            if not isinstance(msg, dict):
                continue

            if t == "user":
                # tool_result 归入错误统计；文本块归入用户话语
                content = msg.get("content")
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            if b.get("is_error"):
                                sess["tool_errors"] += 1
                                txt = b.get("content")
                                if isinstance(txt, list):
                                    txt = " ".join(
                                        x.get("text", "")
                                        for x in txt
                                        if isinstance(x, dict)
                                    )
                                if not isinstance(txt, str):
                                    txt = ""
                                low = txt.lower()
                                if any(k in low for k in PERMISSION_KEYWORDS):
                                    sess["permission_denials"] += 1
                                if len(sess["error_samples"]) < 2 and txt.strip():
                                    sess["error_samples"].append(txt[:MAX_SAMPLE_CHARS])
                for text in extract_text(content):
                    if not text:
                        continue
                    # 斜杠命令包装先于 is_noise 归类（放 is_noise 表内会让这里不可达）：
                    # command-message / command-name → slash_commands；已装 skill 计入
                    # skills_invoked（slash 触发的调用此前被系统性低估）
                    word = None
                    if text.startswith("<command-message>"):
                        word = command_word(text, "command-message")
                    elif text.startswith("<command-name>"):
                        word = command_word(text, "command-name")
                    if word is not None:
                        if word != last_slash_word:
                            sess["slash_commands"].append(word)
                            if is_installed_skill(word):
                                sess["skills_invoked"].append(word)
                        last_slash_word = word
                        continue
                    last_slash_word = None
                    if is_noise(text):
                        continue
                    if text.startswith("[Request interrupted"):
                        sess["interrupts"] += 1
                        continue
                    sess["user_msgs"] += 1
                    sess["user_texts"].append(text.strip()[:MAX_SAMPLE_CHARS])
                continue

            if t == "assistant":
                sess["assistant_msgs"] += 1
                model = msg.get("model")
                if model:
                    sess["models"][model] = sess["models"].get(model, 0) + 1
                usage = msg.get("usage") or {}
                for key in ("input_tokens", "cache_read_input_tokens",
                            "cache_creation_input_tokens", "output_tokens"):
                    v = usage.get(key)
                    if isinstance(v, (int, float)):
                        k = {"input_tokens": "input",
                             "cache_read_input_tokens": "cache_read",
                             "cache_creation_input_tokens": "cache_create",
                             "output_tokens": "output"}[key]
                        sess["tokens"][k] += int(v)
                for b in msg.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        name = b.get("name") or "?"
                        sess["tool_uses"][name] = sess["tool_uses"].get(name, 0) + 1
                        inp = b.get("input") or {}
                        if name == "Skill" and isinstance(inp.get("skill"), str):
                            sess["skills_invoked"].append(inp["skill"])
                        if name == "Agent" and isinstance(inp.get("subagent_type"), str):
                            sess["subagent_types"].append(inp["subagent_type"])
                continue

    # 用户话语排序：短的在前（纠正/反馈通常是短句），保 12 条
    sess["user_texts"] = sorted(sess["user_texts"], key=len)[:12]
    return sess


def collect(projects_dir, since_epoch):
    sessions = []
    scanned_files = 0
    for proj in sorted(os.listdir(projects_dir)):
        pdir = os.path.join(projects_dir, proj)
        if not os.path.isdir(pdir):
            continue
        for name in os.listdir(pdir):
            if not name.endswith(".jsonl"):
                continue
            path = os.path.join(pdir, name)
            try:
                if os.path.getmtime(path) <= since_epoch:
                    continue
            except OSError:
                continue
            scanned_files += 1
            try:
                sessions.append(parse_session_file(path, since_epoch))
            except OSError as e:
                print(f"warn: skip unreadable {path}: {e}", file=sys.stderr)
    sessions.sort(key=lambda s: s["mtime"], reverse=True)

    # 项目级聚合
    projects = {}
    for s in sessions:
        p = projects.setdefault(
            s["file"].split(os.sep)[-2],
            {"dir": s["file"].split(os.sep)[-2], "sessions": [], "n_sessions": 0,
             "output_tokens": 0, "models": {}, "bytes": 0},
        )
        p["sessions"].append(s)
        p["n_sessions"] += 1
        p["output_tokens"] += s["tokens"]["output"]
        p["bytes"] += s["bytes"]
        for m, c in s["models"].items():
            p["models"][m] = p["models"].get(m, 0) + c
    # digest 尺寸预算：超限从最旧会话开始丢（保最近，丢的计数上报）
    return projects, scanned_files


def trim_to_budget(projects, budget):
    dropped = 0
    def total_bytes(projects):
        return sum(len(json.dumps(p, ensure_ascii=False)) for p in projects.values())
    all_sessions = sorted(
        ((p["dir"], s) for p in projects.values() for s in p["sessions"]),
        key=lambda ds: ds[1]["mtime"],
    )
    while total_bytes(projects) > budget and all_sessions:
        pdir, s = all_sessions.pop(0)  # 最旧
        p = projects[pdir]
        p["sessions"].remove(s)
        p["n_sessions"] -= 1
        p["output_tokens"] -= s["tokens"]["output"]
        p["bytes"] -= s["bytes"]
        dropped += 1
    return dropped


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--projects-dir", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--since-epoch", type=float, help="窗口起点（epoch 秒）")
    ap.add_argument("--days", type=float, default=7.0,
                    help="无 --since-epoch 时回看天数（默认 7）")
    ap.add_argument("--out", help="digest 输出路径（缺省 stdout）")
    ap.add_argument("--max-total-bytes", type=int, default=262144)
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        print("ok: imports and argparse fine")
        return 0

    if not os.path.isdir(args.projects_dir):
        print(f"projects dir missing: {args.projects_dir}", file=sys.stderr)
        return 2
    since = args.since_epoch if args.since_epoch is not None \
        else time.time() - args.days * 86400

    projects, scanned = collect(args.projects_dir, since)
    dropped = trim_to_budget(projects, args.max_total_bytes)
    digest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "since_epoch": since,
        "since_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(since)),
        "scanned_files": scanned,
        "dropped_oldest_for_budget": dropped,
        "projects": list(projects.values()),
    }
    payload = json.dumps(digest, ensure_ascii=False)
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(parent, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(payload)
    else:
        print(payload)
    n_sess = sum(p["n_sessions"] for p in projects.values())
    print(f"digest: {n_sess} sessions / {scanned} files scanned / "
          f"{dropped} dropped for budget / {len(payload)} chars", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
