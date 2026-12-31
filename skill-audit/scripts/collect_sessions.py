#!/usr/bin/env python3
"""collect_sessions.py — skill-audit 的机械预筛（会话 transcript → 信号 digest）。

全部 ~/.claude/projects/*/*.jsonl 里 mtime 晚于窗口起点的会话，流式抽取审计信号，
输出紧凑 JSON digest——审计会话只消费 digest，不读 transcript 原文（2.5GB 量级 + 隐私最小面）。
窗口按行时间戳收紧：start 早于窗口的旧会话（文件 mtime 被新活动刷新）只统计窗口内的行，
避免跨窗口信号污染；元数据（title/cwd/start/end/bytes）仍取全文件以保可辨识。

抽取信号（对应 SKILL.md 会话信号维度 S1-S7）：
  - 档位与 token 成本（模型分布、usage 求和；含 subagents/ 子代理的实际执行档位
    与 token，见 subagent_models 字段——D5 档位错配判据的数据源）
  - 用户短消息（纠正/反馈候选）+ 斜杠命令使用
  - Skill / Agent 子代理调用清单
  - 工具报错计数 + 权限拒绝识别（allowlist 缺口）
  - 中断计数、hook 非零退出
  - ai-title（会话主题，供漏触发判定）

用法:
  python3 -I collect_sessions.py --since-epoch <float> --out <digest.json> \
      [--projects-dir DIR] [--skills-dir DIR] [--days N] [--max-total-bytes N]
  python3 -I collect_sessions.py --self-check
退出码 0 成功 / 2 用法或 IO 错误。窗口内无任何新会话也输出空 digest（退出 0），
由调用方决定「空窗口是否值得跑审计会话」。
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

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
    """ISO 时间戳 → epoch 秒；解析失败/类型不符返回 None（fail-open：该行按窗口内处理）。

    无时区 ISO 串按 UTC 解释——transcript 时间戳的事实标准；若按本地时区解释，
    epoch 会偏移时区差（UTC+8 下偏早 8h），窗口边界处 [since, since+8h) 的行被错丢。
    """
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def command_word(text, tag):
    """<tag>/foo args</tag> → 命令词 foo（去斜杠取首 token）；无闭合标签/空内容返回 None。"""
    open_tag = f"<{tag}>"
    end = text.find(f"</{tag}>")
    if end <= 0:
        return None
    inner = text[len(open_tag):end].strip()
    return inner.lstrip("/").split()[0] if inner else None


def is_installed_skill(word, skills_dir=SKILLS_DIR):
    """命令词是否对应已装的 user-scope skill（机械判定：目录存在）。

    挡住 /clear、/help 类内建命令混入 skills_invoked（调用频率是 D6 deprecate 判据，宁缺勿污）；
    插件形态 skill（plugin:name）目录不在 skills_dir 下，不计入——斜杠命令本身仍进 slash_commands。
    """
    return bool(word) and os.path.isdir(os.path.join(skills_dir, word))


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
    """注入类文本不算用户话语。非空包装块（command-message/name）在调用侧先行归类
    （见 parse_session_file），放这里会让命名分支变成死代码；表内仍保留这两个前缀，
    兜住 command_word 返回 None 的空/退化包装——它们不应漏进用户话语。"""
    for prefix in (
        "<system-reminder>",
        "<command-args>",
        "<command-message>",
        "<command-name>",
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


def in_window(old_session, line_epoch, since_epoch):
    """窗口门控真值表（fail-open，见 parse_session_file）：只有「旧会话且行时间戳
    可解析且早于窗口起点」才丢弃；时间戳缺失/解析失败/新会话一律按窗口内保留。"""
    if not old_session:
        return True
    if line_epoch is None:
        return True
    return line_epoch >= since_epoch


def parse_session_file(path, since_epoch=None, skills_dir=SKILLS_DIR):
    """单个 transcript → session digest dict。坏行跳过（transcript 尾部可能有半截行）。

    since_epoch 非空时按行时间戳收紧窗口：会话 start 早于窗口的旧会话只统计窗口内的行
    （in_window() 为 False 的行不计任何信号），元数据仍取全文件；in_window_lines 记录
    通过门控的行数，让旧会话的「信号清零」与「空文件/读失败」可区分。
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
        "in_window_lines": 0,
        "user_texts": [],  # 真实用户话语（短消息在前，见 sort_key）
        "interrupts": 0,
        "slash_commands": [],
        "sidechain_lines": 0,
        "models": {},
        "subagent_models": {},  # agentType → {requested: {model: n}, actual: {model: n}}
        "tokens": {"input": 0, "cache_read": 0, "cache_create": 0, "output": 0},
        "assistant_msgs": 0,
        "tool_uses": {},
        "skills_invoked": [],
        "subagent_types": [],
        "tool_errors": 0,
        "permission_denials": 0,
        "error_samples": [],  # 最多 2 条截断样本（不含权限拒绝——拒绝进 denial_samples 分槽）
        "denial_samples": [],  # 最多 3 条 {tool, input 头部, message 头部}（#49 分槽：被拒命令形态可见，等价写法沉淀的输入）
        "hook_failures": 0,
        "hook_samples": [],
        "unparsed": False,  # 收尾判定：有行过窗口门控但零 user/assistant 信号（未被解析的格式）
    }
    seen_cwd = False
    tool_calls = {}  # tool_use_id → {tool, input 头部}：assistant 行登记，tool_result 拒绝时回查（#49；窗口外行不登记，fail-open 退化为 message-only 样本）
    old_session = False  # 会话 start 早于窗口起点；True 后逐行按时间戳过滤信号
    # 相邻包装块状态（kind ∈ None/'message'/'name'）：成对去重只针对 message→name 相邻
    # 同词——若包装对跨 user 行出现（每行一个标签块），这是同一命令的包装对；当前真实
    # 数据未观测到该布局（包装块多为单块内含双标签），此分支是潜在布局的护栏。
    # 其余同词相邻（name→name / message→message / name→message）一律按独立调用分别
    # 计数：只按词去重会漏计连续同名命令；多计方向安全，宁多勿漏。
    last_slash_kind = None
    last_slash_word = None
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
            keep = in_window(old_session, line_epoch, since_epoch)
            if keep:
                sess["in_window_lines"] += 1
            else:
                continue

            if sess["session_id"] is None and d.get("sessionId"):
                sess["session_id"] = d["sessionId"]
            if not seen_cwd and d.get("cwd"):
                sess["cwd"] = d["cwd"]
                seen_cwd = True
            if d.get("gitBranch") and not sess["git_branch"]:
                sess["git_branch"] = d["gitBranch"]
            if t == "ai-title" and d.get("title"):
                sess["title"] = d["title"]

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
                                    # 分槽（#49）：拒绝样本带 tool/input 头部进独立槽，
                                    # 不再被高频会话的普通报错挤出采样槽——auto-issue
                                    # 「同型拒绝沉淀等价写法」依赖看到被拒命令本身
                                    if len(sess["denial_samples"]) < 3:
                                        call = tool_calls.get(b.get("tool_use_id")) or {}
                                        sess["denial_samples"].append({
                                            "tool": call.get("tool"),
                                            "input": call.get("input"),
                                            "message": txt[:MAX_SAMPLE_CHARS],
                                        })
                                elif len(sess["error_samples"]) < 2 and txt.strip():
                                    sess["error_samples"].append(txt[:MAX_SAMPLE_CHARS])
                for text in extract_text(content):
                    if not text:
                        continue
                    # 斜杠命令包装先于 is_noise 归类（放 is_noise 表内会让这里不可达）：
                    # command-message / command-name → slash_commands；已装 skill 计入
                    # skills_invoked（slash 触发的调用此前被系统性低估）
                    kind = None
                    word = None
                    if text.startswith("<command-message>"):
                        kind = "message"
                        word = command_word(text, "command-message")
                    elif text.startswith("<command-name>"):
                        kind = "name"
                        word = command_word(text, "command-name")
                    if kind is not None and word is not None:
                        # 成对去重仅限 message→name 相邻同词（同一命令的包装对）；
                        # 其余同词相邻（name→name 等）都是两次独立调用，分别计数
                        if not (last_slash_kind == "message" and kind == "name"
                                and word == last_slash_word):
                            sess["slash_commands"].append(word)
                            if is_installed_skill(word, skills_dir):
                                sess["skills_invoked"].append(word)
                        last_slash_kind, last_slash_word = kind, word
                        continue
                    # 非包装文本：成对状态作废
                    last_slash_kind = None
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
                        tid = b.get("id")
                        if tid:
                            tool_calls[tid] = {
                                "tool": name,
                                "input": json.dumps(inp, ensure_ascii=False)[:120],
                            }
                        if name == "Skill" and isinstance(inp.get("skill"), str):
                            sess["skills_invoked"].append(inp["skill"])
                        if name == "Agent" and isinstance(inp.get("subagent_type"), str):
                            sess["subagent_types"].append(inp["subagent_type"])
                continue

    # 用户话语排序：短的在前（纠正/反馈通常是短句），保 12 条
    sess["user_texts"] = sorted(sess["user_texts"], key=len)[:12]
    # 零信号检测（unparsed，#48）：存在未被解析的会话格式，digest 顶层可见、审计据此
    # 决定是否扩展解析器。判据 = 零 assistant/user 信号且确有行被消费（in_window_lines>0
    # 或全文件无时间戳）——排除「旧会话整段在窗口外」（start 非 None 且 in_window_lines==0，
    # 那是窗口门控的正常清零，本函数 docstring 设计的区分对象，不是解析缺口）。
    if (sess["assistant_msgs"] == 0 and sess["user_msgs"] == 0
            and (sess["in_window_lines"] > 0 or sess["start"] is None)):
        sess["unparsed"] = True
    return sess


def parse_subagents_dir(subdir, since_epoch):
    """<session-id>/subagents/ 下的子代理信号聚合（D5 档位错配判据的数据源）。

    返回 (subagent_models, tokens_delta, n_files)：
    - subagent_models: {agentType: {"requested": {model: n}, "actual": {model: n}}}。
      requested 来自同 stem 的 agent-*.meta.json（只取 agentType/model 两键），
      actual 来自 agent-*.jsonl assistant 行的 model（请求档位与实际执行档位可能
      不同——Agent 工具入参只有 subagent_type 名，实际档位只能在这里看到）；
    - tokens_delta: 子代理 usage 四键求和，由调用方并入所属主会话（不单列不丢弃）；
    - n_files: 消费的子代理文件数（meta + jsonl，计入 scanned_files）。

    门控与主会话一致：jsonl mtime 早于窗口起点整文件跳过；行级沿用 in_window
    语义（子代理文件自身首个可解析时间戳早于窗口 → 按旧会话逐行过滤）。
    坏 meta / 坏行 fail-open 跳过；无 meta 的 jsonl 归 "?" 桶。
    """
    sub_models = {}
    tokens = {"input": 0, "cache_read": 0, "cache_create": 0, "output": 0}
    n_files = 0
    try:
        entries = sorted(os.listdir(subdir))
    except OSError:
        return sub_models, tokens, n_files

    metas = {}
    for name in entries:
        if not name.endswith(".meta.json"):
            continue
        n_files += 1
        try:
            with open(os.path.join(subdir, name), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(m, dict):
            metas[name[:-len(".meta.json")]] = m

    for name in entries:
        if not name.endswith(".jsonl"):
            continue
        path = os.path.join(subdir, name)
        if since_epoch is not None:
            try:
                if os.path.getmtime(path) <= since_epoch:
                    continue
            except OSError:
                continue
        # 与 listdir/getmtime/meta 同一 fail-open 面：listdir 与 open 之间的竞态
        # （Claude Code 清理子代理 transcript）、目录伪装 *.jsonl（IsADirectoryError）、
        # 权限拒绝文件都跳过，不把整轮 collect 打崩（docstring「坏 meta / 坏行
        # fail-open」的「不可读」类扩展，与主会话 warn: skip unreadable 语义一致）
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError as e:
            print(f"warn: skip unreadable subagent {path}: {e}", file=sys.stderr)
            continue
        n_files += 1
        meta = metas.get(name[:-len(".jsonl")]) or {}
        agent_type = meta.get("agentType") if isinstance(meta.get("agentType"), str) and meta.get("agentType") else "?"
        slot = sub_models.setdefault(
            agent_type, {"requested": {}, "actual": {}})
        requested = meta.get("model")
        if isinstance(requested, str) and requested:
            slot["requested"][requested] = slot["requested"].get(requested, 0) + 1

        old_session = False
        started = False
        with fh as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                ts = d.get("timestamp")
                line_epoch = iso_to_epoch(ts) if ts else None
                if ts and not started:
                    started = True
                    old_session = (line_epoch is not None
                                   and since_epoch is not None
                                   and line_epoch < since_epoch)
                if not in_window(old_session, line_epoch, since_epoch):
                    continue
                if d.get("type") != "assistant":
                    continue
                msg = d.get("message") or {}
                model = msg.get("model")
                if isinstance(model, str) and model:
                    slot["actual"][model] = slot["actual"].get(model, 0) + 1
                usage = msg.get("usage") or {}
                for key in ("input_tokens", "cache_read_input_tokens",
                            "cache_creation_input_tokens", "output_tokens"):
                    v = usage.get(key)
                    if isinstance(v, (int, float)):
                        k = {"input_tokens": "input",
                             "cache_read_input_tokens": "cache_read",
                             "cache_creation_input_tokens": "cache_create",
                             "output_tokens": "output"}[key]
                        tokens[k] += int(v)
    return sub_models, tokens, n_files


def collect(projects_dir, since_epoch, skills_dir=SKILLS_DIR):
    sessions = []
    scanned_files = 0
    unparsed_sessions = 0
    unparsed_bytes = 0
    unparsed_files = []  # 诊断样本（cap 5）：dir/file/bytes，供审计定位覆盖缺口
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
                sess = parse_session_file(path, since_epoch, skills_dir)
            except OSError as e:
                print(f"warn: skip unreadable {path}: {e}", file=sys.stderr)
                continue
            if sess.get("unparsed"):
                # 零信号文件不进项目聚合（n_sessions/bytes 不被稀释），也不进 trim 候选
                # （预算字节不被其占用）；顶层计数 + 字节合计 + 样本可见，审计据此
                # 发现并诊断覆盖缺口。
                unparsed_sessions += 1
                unparsed_bytes += sess["bytes"]
                if len(unparsed_files) < 5:
                    unparsed_files.append(
                        {"dir": os.path.basename(pdir), "file": name,
                         "bytes": sess["bytes"]})
                continue
            # 子代理信号聚合进所属主会话（目录 <stem>/subagents/，stem 即 session-id；
            # 旧会话无此目录静默跳过）。tokens 并入主会话（budget 丢弃时随之回减）；
            # 项目级 models 保持主会话口径，子代理档位只在 subagent_models 字段。
            sub_dir = os.path.join(pdir, name[:-len(".jsonl")], "subagents")
            if os.path.isdir(sub_dir):
                sub_models, tok_delta, n_sub = parse_subagents_dir(sub_dir, since_epoch)
                scanned_files += n_sub
                sess["subagent_models"] = sub_models
                for k in tok_delta:
                    sess["tokens"][k] += tok_delta[k]
            sessions.append(sess)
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
    return (projects, scanned_files,
            unparsed_sessions, unparsed_bytes, unparsed_files)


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


def _self_check():
    """机械自检：用合成 transcript 钉死窗口门控真值表与包装块归类边界（不依赖真实数据）。

    任一断言失败抛 AssertionError（退出码非 0），验证方按失败处理。
    """
    import tempfile

    # --- iso_to_epoch：Z 串 / 垃圾串 / 非字符串（M2a）/ 无时区按 UTC（M2b）
    assert iso_to_epoch("1970-01-01T00:08:20Z") == 500.0
    assert iso_to_epoch("not-a-date") is None
    assert iso_to_epoch(123) is None
    assert iso_to_epoch(None) is None
    # 硬编码期望值（= 2026-12-29T00:00:00Z 的 epoch）：不依赖主机时区——UTC 主机上
    # 「按本地时区解释」的旧 bug 也能通过等值断言，等值比较在该环境下是同义反复
    assert iso_to_epoch("2026-12-29T00:00:00") == 1798502400.0
    assert iso_to_epoch("2026-12-29T00:00:00+00:00") == 1798502400.0

    # --- command_word：带斜杠取词 / 空内容 / 无闭合标签
    assert command_word("<command-message>/clear args</command-message>",
                        "command-message") == "clear"
    assert command_word("<command-name>task-orchestrator</command-name>",
                        "command-name") == "task-orchestrator"
    assert command_word("<command-name></command-name>", "command-name") is None
    assert command_word("<command-name>abc", "command-name") is None

    def _user_line(text, ts=None):
        d = {"type": "user", "message": {"content": text}}
        if ts is not None:
            d["timestamp"] = ts
        return json.dumps(d, ensure_ascii=False)

    T_START_OLD = "1970-01-01T00:08:20Z"   # epoch 500（早于窗口）
    T_BEFORE = "1970-01-01T00:15:00Z"      # epoch 900（早于窗口）
    T_AFTER = "1970-01-01T00:18:20Z"       # epoch 1100（窗口内）
    SINCE = 1000.0

    with tempfile.TemporaryDirectory() as td:
        # --- is_installed_skill：机械判定走参数化目录（N1）
        skills_dir = os.path.join(td, "skills")
        os.makedirs(os.path.join(skills_dir, "task-orchestrator"))
        assert is_installed_skill("task-orchestrator", skills_dir)
        assert not is_installed_skill("clear", skills_dir)
        assert not is_installed_skill("", skills_dir)

        def _write(name, lines):
            path = os.path.join(td, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            return path

        # --- 窗口门控真值表（旧会话：start 早于窗口）
        old_path = _write("old.jsonl", [
            _user_line("start-line", T_START_OLD),
            _user_line("before-window", T_BEFORE),
            _user_line("kept-after-window", T_AFTER),
            _user_line("failopen-badts", "garbage-ts"),   # 解析失败 → 保留
            _user_line("failopen-nots"),                  # 时间戳缺失 → 保留
        ])
        sess = parse_session_file(old_path, SINCE, skills_dir)
        assert sess["user_msgs"] == 3
        texts = "\n".join(sess["user_texts"])
        assert "before-window" not in texts
        assert "kept-after-window" in texts
        assert sess["in_window_lines"] == 3  # N5：门控行数让「信号清零」可辨识

        # --- 真值表（新会话：start 晚于窗口，旧时间戳行也保留）
        new_path = _write("new.jsonl", [
            _user_line("new-start", T_AFTER),
            _user_line("pre-window-line", T_START_OLD),
        ])
        sess = parse_session_file(new_path, SINCE, skills_dir)
        assert sess["user_msgs"] == 2
        assert sess["in_window_lines"] == 2

        # --- 无窗口参数：全保留
        sess = parse_session_file(old_path)
        assert sess["user_msgs"] == 5
        assert sess["in_window_lines"] == 5

        # --- unparsed 零信号检测（#48）：有行过门控但零 user/assistant 信号
        fmt_path = _write("fmt.jsonl", [
            json.dumps({"type": "summary", "timestamp": T_AFTER, "summary": "s"}),
            json.dumps({"type": "progress", "timestamp": T_AFTER, "data": "x"}),
        ])
        sess = parse_session_file(fmt_path, SINCE, skills_dir)
        assert sess["unparsed"] is True
        # 窗口外旧会话（start 非 None、in_window_lines==0）不是 unparsed——窗口门控
        # 正常清零，非解析缺口
        old_only = _write("old-only.jsonl", [_user_line("old-start", T_START_OLD)])
        sess = parse_session_file(old_only, SINCE, skills_dir)
        assert sess["unparsed"] is False

        # --- denial 分槽（#49）：权限拒绝样本进 denial_samples（带 tool/input 头部，
        # 不占 error_samples 槽）；普通报错仍进 error_samples
        deny_path = _write("deny.jsonl", [
            json.dumps({"type": "assistant", "timestamp": T_AFTER, "message": {
                "model": "glm-5.3-flash", "content": [
                    {"type": "tool_use", "id": "tu_1", "name": "Bash",
                     "input": {"command": "git push --force origin main"}}]}},
                ensure_ascii=False),
            json.dumps({"type": "user", "timestamp": T_AFTER, "message": {
                "content": [{"type": "tool_result", "tool_use_id": "tu_1",
                             "is_error": True,
                             "content": "denied: force-push blocked by hook"}]}},
                ensure_ascii=False),
            json.dumps({"type": "assistant", "timestamp": T_AFTER, "message": {
                "model": "glm-5.3-flash", "content": [
                    {"type": "tool_use", "id": "tu_2", "name": "Bash",
                     "input": {"command": "grep -rn pattern src/"}}]}},
                ensure_ascii=False),
            json.dumps({"type": "user", "timestamp": T_AFTER, "message": {
                "content": [{"type": "tool_result", "tool_use_id": "tu_2",
                             "is_error": True,
                             "content": "grep: warning: unknown flag"}]}},
                ensure_ascii=False),
        ])
        sess = parse_session_file(deny_path, SINCE, skills_dir)
        assert sess["permission_denials"] == 1
        assert len(sess["denial_samples"]) == 1
        ds = sess["denial_samples"][0]
        assert ds["tool"] == "Bash"
        assert "--force" in ds["input"]
        assert "denied" in ds["message"]
        assert sess["error_samples"] == ["grep: warning: unknown flag"]

        # --- M3：name→name 同词相邻 = 两次独立调用，不得去重漏计
        dup_path = _write("dup.jsonl", [
            _user_line("<command-name>clear</command-name>", T_AFTER),
            _user_line("<command-name>clear</command-name>", T_AFTER),
        ])
        sess = parse_session_file(dup_path, SINCE, skills_dir)
        assert sess["slash_commands"] == ["clear", "clear"]
        assert sess["skills_invoked"] == []

        # --- M3：message→name 相邻同词 = 同一命令的包装对，只计一次
        pair_path = _write("pair.jsonl", [
            _user_line("<command-message>/clear</command-message>", T_AFTER),
            _user_line("<command-name>clear</command-name>", T_AFTER),
        ])
        sess = parse_session_file(pair_path, SINCE, skills_dir)
        assert sess["slash_commands"] == ["clear"]

        # --- M3 不对称性钉死：name→message 相邻同词不去重。当前真实布局多为
        # name-first 单块自含双标签（相邻块=两次独立调用），跨行布局若出现大概率
        # 沿用 name-first；此时 name→message 去重会把两个独立调用误并——多计方向
        # 安全，宁多勿漏，故仅 message→name 方向去重
        asym_path = _write("asym.jsonl", [
            _user_line("<command-name>clear</command-name>", T_AFTER),
            _user_line("<command-message>/clear</command-message>", T_AFTER),
        ])
        sess = parse_session_file(asym_path, SINCE, skills_dir)
        assert sess["slash_commands"] == ["clear", "clear"]

        # --- M3：包装对间插入普通文本 → 成对状态作废，后续同词重新计数
        broken_path = _write("broken.jsonl", [
            _user_line("<command-message>/clear</command-message>", T_AFTER),
            _user_line("plain text between", T_AFTER),
            _user_line("<command-name>clear</command-name>", T_AFTER),
        ])
        sess = parse_session_file(broken_path, SINCE, skills_dir)
        assert sess["slash_commands"] == ["clear", "clear"]
        assert sess["user_msgs"] == 1

        # --- N1 通路：已装 skill 目录存在时 skills_invoked 计入
        inv_path = _write("invoked.jsonl", [
            _user_line("<command-name>task-orchestrator</command-name>", T_AFTER),
        ])
        sess = parse_session_file(inv_path, SINCE, skills_dir)
        assert sess["skills_invoked"] == ["task-orchestrator"]
        assert is_installed_skill("task-orchestrator", skills_dir)

        # --- N2：空/退化包装不计入用户话语，也不计 slash
        empty_path = _write("empty.jsonl", [
            _user_line("<command-message></command-message>", T_AFTER),
            _user_line("<command-name></command-name>", T_AFTER),
        ])
        sess = parse_session_file(empty_path, SINCE, skills_dir)
        assert sess["user_msgs"] == 0
        assert sess["slash_commands"] == []

        def _assistant_line(model, out_tokens, ts=None):
            d = {"type": "assistant",
                 "message": {"model": model,
                             "usage": {"output_tokens": out_tokens}}}
            if ts is not None:
                d["timestamp"] = ts
            return json.dumps(d, ensure_ascii=False)

        # --- 子代理信号聚合：meta 请求档位 + jsonl 实际档位 + tokens 并入 +
        # 行级窗口过滤（窗口外 assistant 行不得计入 actual）。
        # 目录形态对齐真实 projects 布局：<proj>/<session>.jsonl 与
        # <proj>/<session>/subagents/ 同层相邻（stem 即 session-id）。
        sub_root = os.path.join(td, "root")
        proj_dir = os.path.join(sub_root, "proj")
        sub_dir = os.path.join(proj_dir, "sess-with-sub", "subagents")
        os.makedirs(sub_dir)
        main_path = os.path.join(proj_dir, "sess-with-sub.jsonl")
        with open(main_path, "w", encoding="utf-8") as f:
            f.write(_user_line("main line", T_AFTER) + "\n")
        with open(os.path.join(sub_dir, "agent-a.meta.json"), "w",
                  encoding="utf-8") as f:
            f.write(json.dumps(
                {"agentType": "design-reviewer", "model": "opus"}))
        with open(os.path.join(sub_dir, "agent-a.jsonl"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join([
                _assistant_line("glm-5.4", 500, T_AFTER),
                _assistant_line("opus-legacy", 9000, T_BEFORE),
            ]) + "\n")
        sub_models, tok_delta, n_files = parse_subagents_dir(sub_dir, SINCE)
        assert sub_models == {"design-reviewer": {
            "requested": {"opus": 1},
            "actual": {"glm-5.4": 1, "opus-legacy": 1}}}
        assert tok_delta == {"input": 0, "cache_read": 0,
                             "cache_create": 0, "output": 9500}
        assert n_files == 2  # meta + jsonl 都计入

        # --- 行级过滤只作用于旧会话子代理（首行时间戳早于窗口 → old_session，
        # 窗口外行不计）；新会话子代理全行保留，与主会话 in_window 真值表一致
        old_sub_dir = os.path.join(proj_dir, "sess-old", "subagents")
        os.makedirs(old_sub_dir)
        with open(os.path.join(old_sub_dir, "agent-c.meta.json"), "w",
                  encoding="utf-8") as f:
            f.write(json.dumps({"agentType": "Explore", "model": "haiku"}))
        with open(os.path.join(old_sub_dir, "agent-c.jsonl"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join([
                _assistant_line("haiku-legacy", 8000, T_BEFORE),  # 窗口外，滤
                _assistant_line("glm-5.3", 300, T_AFTER),         # 窗口内，计
            ]) + "\n")
        sub_models_old, tok_old, _ = parse_subagents_dir(old_sub_dir, SINCE)
        assert sub_models_old == {"Explore": {
            "requested": {"haiku": 1}, "actual": {"glm-5.3": 1}}}
        assert tok_old["output"] == 300

        # --- collect() 集成：scanned_files 含子代理文件、tokens 并入主会话、
        # 项目级 models 不含子代理档位（保持主会话口径）
        projects, scanned, unparsed_n, unparsed_bytes, unparsed_files = collect(
            sub_root, SINCE)
        assert scanned == 3  # 主 jsonl + agent-a.jsonl + agent-a.meta.json
        s = projects["proj"]["sessions"][0]
        assert s["subagent_models"] == sub_models
        assert s["tokens"]["output"] == 9500  # 子代理 tokens 并入主会话
        assert "glm-5.4" not in projects["proj"]["models"]

        # --- unparsed 集成（#48）：零信号文件不进项目聚合，顶层计数/字节/样本可见
        with open(os.path.join(sub_root, "proj", "zero.jsonl"), "w",
                  encoding="utf-8") as f:
            f.write(json.dumps({"type": "summary", "timestamp": T_AFTER,
                                "summary": "unparsed-fmt"}) + "\n")
        projects, scanned, unparsed_n, unparsed_bytes, unparsed_files = collect(
            sub_root, SINCE)
        assert scanned == 4  # 主 jsonl + agent-a.jsonl + agent-a.meta.json + zero.jsonl
        assert projects["proj"]["n_sessions"] == 1  # 零信号文件不计入项目聚合
        assert unparsed_n == 1
        assert unparsed_bytes > 0
        assert unparsed_files == [
            {"dir": "proj", "file": "zero.jsonl", "bytes": unparsed_bytes}]

        # --- mtime 门控：旧子代理 jsonl 整文件跳过
        with open(os.path.join(sub_dir, "agent-old.jsonl"), "w",
                  encoding="utf-8") as f:
            f.write(_assistant_line("opus-ancient", 7, T_AFTER) + "\n")
        os.utime(os.path.join(sub_dir, "agent-old.jsonl"), (900, 900))
        sub_models2, tok_delta2, n_files2 = parse_subagents_dir(sub_dir, SINCE)
        assert "actual" in sub_models2["design-reviewer"]
        assert sub_models2["design-reviewer"]["actual"] == {"glm-5.4": 1, "opus-legacy": 1}
        assert tok_delta2["output"] == 9500  # 旧文件的 7 未并入（mtime 跳过）
        assert n_files2 == 2  # mtime 跳过的不计入（meta + agent-a，agent-old 不算）

        # --- since_epoch=None 防御与主会话一致：无 mtime 门控、行级全保留；
        # agent-old 无 meta → 无 meta 配对归 "?" 桶（fail-open 正确行为）
        sub_models_n, tok_n, n_files_n = parse_subagents_dir(sub_dir, None)
        assert sub_models_n["design-reviewer"]["actual"] == {
            "glm-5.4": 1, "opus-legacy": 1}
        assert sub_models_n["?"]["actual"] == {"opus-ancient": 1}
        assert tok_n["output"] == 9507  # 9500 + 旧文件 7
        assert n_files_n == 3  # meta + agent-a + agent-old

        # --- 不可读 fail-open（M1）：目录伪装 *.jsonl 跳过不崩，不计 n_files
        os.makedirs(os.path.join(sub_dir, "agent-dir.jsonl"))
        sub_models4, tok4, n_files4 = parse_subagents_dir(sub_dir, SINCE)
        assert sub_models4 == sub_models2  # 目录条目不产生任何信号
        assert tok4 == tok_delta2
        assert n_files4 == 2

        # --- 坏 meta fail-open：归 "?" 桶，jsonl 照常解析；坏行/非 dict 行跳过
        bad_dir = os.path.join(sub_root, "sess-bad", "subagents")
        os.makedirs(bad_dir)
        with open(os.path.join(bad_dir, "agent-b.meta.json"), "w",
                  encoding="utf-8") as f:
            f.write("{broken json")
        with open(os.path.join(bad_dir, "agent-b.jsonl"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join([
                "{broken json line",
                "[1, 2]",
                _assistant_line("glm-5.3", 100, T_AFTER),
            ]) + "\n")
        sub_models3, tok3, _ = parse_subagents_dir(bad_dir, SINCE)
        assert sub_models3 == {"?": {"requested": {}, "actual": {"glm-5.3": 1}}}
        assert tok3["output"] == 100  # 坏行不影响计数

        # --- 向后兼容：无 subagents/ 目录的旧会话 subagent_models == {}
        sess = parse_session_file(old_path, SINCE, skills_dir)
        assert sess["subagent_models"] == {}

    return 0


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--projects-dir", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--skills-dir", default=SKILLS_DIR,
                    help="已装 skill 目录（机械判定 skills_invoked 用）")
    ap.add_argument("--since-epoch", type=float, help="窗口起点（epoch 秒）")
    ap.add_argument("--days", type=float, default=7.0,
                    help="无 --since-epoch 时回看天数（默认 7）")
    ap.add_argument("--out", help="digest 输出路径（缺省 stdout）")
    ap.add_argument("--max-total-bytes", type=int, default=262144)
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        _self_check()
        print("ok: imports, argparse, iso_to_epoch, command_word, "
              "in_window truth table, slash dedup, subagent aggregation, "
              "unparsed detection")
        return 0

    if not os.path.isdir(args.projects_dir):
        print(f"projects dir missing: {args.projects_dir}", file=sys.stderr)
        return 2
    since = args.since_epoch if args.since_epoch is not None \
        else time.time() - args.days * 86400

    projects, scanned, unparsed_n, unparsed_bytes, unparsed_files = collect(
        args.projects_dir, since, args.skills_dir)
    dropped = trim_to_budget(projects, args.max_total_bytes)
    digest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "since_epoch": since,
        "since_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(since)),
        "scanned_files": scanned,
        "dropped_oldest_for_budget": dropped,
        "unparsed_sessions": unparsed_n,
        "unparsed_bytes": unparsed_bytes,
        "unparsed_files": unparsed_files,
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
          f"{unparsed_n} unparsed ({unparsed_bytes} bytes) / "
          f"{dropped} dropped for budget / {len(payload)} chars", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
