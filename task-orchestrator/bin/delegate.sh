#!/usr/bin/env bash
# delegate.sh — 把一个任务委托给 CodeBuddy(DeepSeek) 并给出可信的成功/失败判定。
#
# 用法：
#   delegate.sh --cwd <dir> --prompt-file <file> [--label <name>] [--max-turns N]
#               [--allow-edit] [--unsafe-bash] [--tools "<list>"] [--timeout SEC]
#               [--classification <C>] [--trigger <T>]
#               [--preflight]
#
# --preflight：健康检查。用最小只读 prompt（Reply with OK）调一次 codebuddy，只判断「能不能
#   正常返回 result 事件」。退出码 0 = 可用；非 0 = 不可用（原因见 stderr）。同样追加日志
#   （label 默认 preflight），用于回顾 CodeBuddy 在哪些时段不可用。预检不做工作树快照。
#   背景：2026-11-27/28 两次委托分别 exit 3 no_result_event（49s，无改动）与 exit 5，
#   日志里 stderr/token 均为空，事后无法诊断；余额不足（402）本应在委托前就被发现。
#
# 退出码（不信任 codebuddy 自身退出码：它在模型名错误/轮数耗尽时也返回 0 且 stdout 为空）：
#   0 成功（有 result 事件、is_error=false、无 permission_denials）
#   2 CodeBuddy 报告 is_error
#   3 stdout 为空或无法解析（含 codebuddy 启动失败；原因在 stderr）
#   4 参数/环境错误
#   5 超时
#   6 permission_denials 非空（仅兜底：实测 -p 模式下不加 -y 也不会拒绝工具调用，
#     不是权限保证；真正的边界只有 --tools 白名单）
#
# 安全边界（硬限制，不靠提示词）：
#   - --tools 按白名单校验：只读 {Read,Grep,Glob}；加 --allow-edit 才允许 {Edit,Write}；
#     加 --unsafe-bash 才允许 Bash。其他一律 exit 4，包括 default、空值、带括号的规则、大小写变体。
#     （实测 --tools default 与 "Read, Bash" 都曾绕过过黑名单式检查。）
#   - Bash 没有沙箱：--disallowedTools "Bash(rm -rf:*)" 实测拦不住 rm -rf。所以 Bash 只能显式放开。
#   - 超时/收到 TERM/INT/HUP 时，终止 codebuddy 整个进程组（TERM，2 秒后 KILL）。
#     已知限制：模型经 Bash 工具用 `cmd &` 甩到后台的进程可能已脱离进程树，杀不到
#     （实测一次泄漏、一次未泄漏）；该风险只存在于 --unsafe-bash。
#   - 调用方的 Bash 工具超时必须大于 --timeout + 10 秒（默认 --timeout 300），或用后台方式运行；
#     否则宿主先杀掉本脚本，会留下没有日志的失败。
#
# 改动检测：委托前后各用临时 index 对整棵工作树（含未跟踪文件、含委托前就已脏的文件）
#   做一次 tree 快照，对比得到精确的改动清单。不要求工作区干净，也不污染真实 index。
#   盲区：被 .gitignore 忽略的文件看不到。
#
# 成功时 stdout 只输出 CodeBuddy 的 result 文本；诊断信息一律走 stderr。
# 调用方在退出码 0 之后仍必须自己核对：本脚本打印的改动文件清单，并亲自跑对应测试。
# 兼容 macOS bash 3.2：不使用 mapfile / 关联数组 / timeout / flock。

set -u

MODEL="deepseek-v4.1-flash"
LOG="${ORCHESTRATOR_LOG:-$HOME/.claude/orchestrator-log.jsonl}"

cwd=""; prompt_file=""; label="unlabeled"; max_turns=8; allow_edit=0; unsafe_bash=0
tools=""; timeout_s=300; classification=""; trigger=""; preflight=0

die() { echo "delegate.sh: $1" >&2; exit 4; }

while [ $# -gt 0 ]; do
  case "$1" in
    --cwd) [ $# -ge 2 ] || die "--cwd 缺少值"; cwd="$2"; shift 2 ;;
    --prompt-file) [ $# -ge 2 ] || die "--prompt-file 缺少值"; prompt_file="$2"; shift 2 ;;
    --label) [ $# -ge 2 ] || die "--label 缺少值"; label="$2"; shift 2 ;;
    --max-turns) [ $# -ge 2 ] || die "--max-turns 缺少值"; max_turns="$2"; shift 2 ;;
    --tools) [ $# -ge 2 ] || die "--tools 缺少值"; tools="$2"; shift 2 ;;
    --timeout) [ $# -ge 2 ] || die "--timeout 缺少值"; timeout_s="$2"; shift 2 ;;
    --classification) [ $# -ge 2 ] || die "--classification 缺少值"; classification="$2"; shift 2 ;;
    --trigger) [ $# -ge 2 ] || die "--trigger 缺少值"; trigger="$2"; shift 2 ;;
    --allow-edit) allow_edit=1; shift ;;
    --preflight) preflight=1; shift ;;
    --unsafe-bash) unsafe_bash=1; shift ;;
    --model) [ $# -ge 2 ] || die "--model 缺少值"; MODEL="$2"; shift 2 ;;  # 仅用于冒烟测试故障注入
    *) die "未知参数: $1" ;;
  esac
done

[ -n "$cwd" ] && [ -d "$cwd" ] || die "--cwd 必须是存在的目录"
if [ "$preflight" -eq 0 ]; then
  [ -n "$prompt_file" ] && [ -s "$prompt_file" ] || die "--prompt-file 必须是非空文件"
fi
case "$max_turns" in ''|0|*[!0-9]*) die "--max-turns 必须是正整数" ;; esac
case "$timeout_s" in ''|0|*[!0-9]*) die "--timeout 必须是正整数（0 会变成不设超时）" ;; esac
command -v codebuddy >/dev/null 2>&1 || die "找不到 codebuddy 命令"
command -v node >/dev/null 2>&1 || die "找不到 node 命令"
command -v perl >/dev/null 2>&1 || die "找不到 perl 命令（用于超时控制）"
if [ "$preflight" -eq 0 ]; then
  git -C "$cwd" rev-parse --show-toplevel >/dev/null 2>&1 || die "--cwd 不在 git 仓库内"
fi

if [ -z "$tools" ]; then
  if [ "$allow_edit" -eq 1 ]; then tools="Read,Edit,Write,Grep,Glob"; else tools="Read,Grep,Glob"; fi
fi

# 白名单校验：按逗号/空白拆分，每一项必须精确命中允许集合，再用逗号重新拼接传给 codebuddy
clean_tools=""
for t in $(printf '%s' "$tools" | tr ',' ' '); do
  case "$t" in
    Read|Grep|Glob) ;;
    Edit|Write) [ "$allow_edit" -eq 1 ] || die "工具 $t 需要 --allow-edit" ;;
    Bash) [ "$unsafe_bash" -eq 1 ] || die "工具 Bash 需要显式 --unsafe-bash：Bash 没有沙箱（disallowedTools 实测拦不住 rm -rf）" ;;
    *) die "不允许的工具项: '$t'（白名单：Read,Grep,Glob；--allow-edit 加 Edit,Write；--unsafe-bash 加 Bash。default、带括号的规则、大小写变体均不接受）" ;;
  esac
  clean_tools="${clean_tools:+$clean_tools,}$t"
done
[ -n "$clean_tools" ] || die "--tools 不能为空"
tools="$clean_tools"

# codebuddy 版本：写进日志，便于把失败与 CLI 版本关联（实测曾出现 no_result_event 且无任何诊断信息）
cb_version="$(codebuddy --version 2>/dev/null | head -n 1 | tr -d '\r')"

# ─── --preflight：只判断可用性，不做工作树快照、不改任何文件 ───
if [ "$preflight" -eq 1 ]; then
  [ "$label" = "unlabeled" ] && label="preflight"
  pf_cwd="$(git -C "$cwd" rev-parse --show-toplevel 2>/dev/null || printf '%s' "$cwd")"
  pf_tmp="$(mktemp -d "${TMPDIR:-/tmp}/delegate-preflight.XXXXXX")" || die "无法创建临时目录"
  pf_start="$(date +%s)"
  printf '%s\n' "Reply with OK. Do not use any tools." > "$pf_tmp/prompt.txt"
  perl -e '
    my $t = shift;
    my $pid = fork();
    exit 127 unless defined $pid;
    if ($pid == 0) { setpgrp(0, 0); exec @ARGV; exit 127; }
    setpgrp($pid, $pid);
    my $killgrp = sub { kill "TERM", -$pid; select(undef, undef, undef, 2); kill "KILL", -$pid; waitpid($pid, 0); };
    $SIG{ALRM} = sub { $killgrp->(); exit 124; };
    $SIG{TERM} = $SIG{INT} = $SIG{HUP} = sub { $killgrp->(); exit 143; };
    alarm $t;
    waitpid($pid, 0);
    my $st = $?;
    alarm 0;
    kill "KILL", -$pid;
    exit(($st & 127) ? 128 + ($st & 127) : ($st >> 8));
  ' 90 codebuddy -p --model "$MODEL" --no-session-persistence --output-format json --max-turns 1 --tools Read \
      < "$pf_tmp/prompt.txt" > "$pf_tmp/out.json" 2> "$pf_tmp/err.txt"
  pf_raw=$?
  pf_duration=$(( $(date +%s) - pf_start ))
  pf_out="$(cat "$pf_tmp/out.json" 2>/dev/null)"
  pf_err="$(cat "$pf_tmp/err.txt" 2>/dev/null)"
  if [ "$pf_raw" -eq 0 ] && printf '%s' "$pf_out" | grep -q '"type"[[:space:]]*:[[:space:]]*"result"'; then
    pf_code=0; pf_reason='ok'
  elif [ "$pf_raw" -eq 124 ] || [ "$pf_raw" -eq 143 ]; then
    pf_code=5; pf_reason='timeout'
  else
    pf_code=3; pf_reason='no_result_event'
  fi
  # 日志记录一律经 node 生成：bash 拼字符串会被 shell 吃掉引号，写出非法 JSON（实测）。
  PF_OUT="$pf_tmp/out.json" PF_ERR="$pf_tmp/err.txt" PF_RAW="$pf_raw" PF_CODE="$pf_code" PF_REASON="$pf_reason" \
  PF_DURATION="$pf_duration" PF_LOG="$LOG" PF_LABEL="$label" PF_MODEL="$MODEL" PF_CWD="$pf_cwd" PF_CB_VERSION="$cb_version" \
  node - <<'NODE'
const fs = require('fs');
const e = process.env;
const read = (p) => { try { return fs.readFileSync(p, 'utf8'); } catch { return ''; } };
const err = read(e.PF_ERR);
const record = {
  ts: new Date().toISOString(),
  label: e.PF_LABEL, model: e.PF_MODEL, cwd: e.PF_CWD,
  classification: 'PREFLIGHT', trigger: null, allow_edit: false,
  duration_s: Number(e.PF_DURATION), input_tokens: null, output_tokens: null,
  exit: Number(e.PF_CODE), exit_reason: e.PF_REASON, raw_exit: Number(e.PF_RAW),
  head_moved: false, tree_changed: false,
  codebuddy_version: e.PF_CB_VERSION || null,
  stderr_head: err.trim().slice(0, 500) || null,
  stderr_tail: err.trim().slice(-2000) || null,
  git_diff_stat: null, changed_files: [], num_turns_reported: null,
  result: '', out_file: null,
};
try {
  fs.mkdirSync(require('path').dirname(e.PF_LOG), { recursive: true });
  fs.appendFileSync(e.PF_LOG, JSON.stringify(record) + '\n');
} catch (logErr) {
  process.stderr.write(`delegate.sh: 写日志失败: ${logErr.message}\n`);
}
NODE
  rm -rf "$pf_tmp"
  if [ "$pf_code" -eq 0 ]; then
    printf 'delegate.sh: preflight 通过（%ss）—— CodeBuddy 可用，可以委托。\n' "$pf_duration" >&2
  else
    printf 'delegate.sh: preflight 失败 exit=%s reason=%s（%ss）—— 本会话不要委托，改由 Claude 直接执行。\n' "$pf_code" "$pf_reason" "$pf_duration" >&2
    [ -n "$pf_err" ] && printf 'codebuddy stderr: %s\n' "$(printf '%s' "$pf_err" | tail -c 600)" >&2
    [ -n "$pf_out" ] && printf 'codebuddy stdout(尾部): %s\n' "$(printf '%s' "$pf_out" | tail -c 600)" >&2
  fi
  exit "$pf_code"
fi

tmp="$(mktemp -d "${TMPDIR:-/tmp}/delegate.XXXXXX")" || die "无法创建临时目录"
# 失败时保留原始输出以便排查（成功时随临时目录一起删除）。留不留由下面 node 的判定决定：判定失败时它写
# $tmp/keep 标记，EXIT trap 只看这个标记，不看 raw_exit——codebuddy 退出 0 也可能是 exit 2/3（见文件头）；
# 反过来退出非 0 但给出 result 的按成功处理、不留档，与日志 out_file 口径一致。node 改不了 bash 的变量，所以用标记文件。
trap 'if [ -f "$tmp/keep" ]; then ts="$(date +%Y%m%dT%H%M%S)"; mkdir -p "$HOME/.claude/orchestrator-failures" && cp "$tmp/out.json" "$HOME/.claude/orchestrator-failures/$ts-$label.out.json" 2>/dev/null && cp "$tmp/err.txt" "$HOME/.claude/orchestrator-failures/$ts-$label.err.txt" 2>/dev/null; fi; rm -rf "$tmp"' EXIT

toplevel="$(git -C "$cwd" rev-parse --show-toplevel)"

# 用临时 index 给整棵工作树打 tree 快照（不碰真实 index；.gitignore 之外的文件都会覆盖到）
tree_of() {
  local idx="$tmp/idx.$1"
  rm -f "$idx"
  GIT_INDEX_FILE="$idx" git -C "$toplevel" read-tree --empty >/dev/null 2>&1 || return 1
  GIT_INDEX_FILE="$idx" git -C "$toplevel" add -A >/dev/null 2>&1 || return 1
  GIT_INDEX_FILE="$idx" git -C "$toplevel" write-tree 2>/dev/null
}

# 固定的边界声明：CodeBuddy 会自动加载项目 AGENTS.md，里面的"提交前必须 code-review"等流程不该由它执行。
{
  printf '%s\n' "【委托边界】只完成下面这一个任务。不要 git commit/push，不要运行项目级发布或 code-review 流程，不要修改任务范围之外的文件。完成后用一两句话汇报做了什么、改了哪些文件。"
  printf '\n'
  cat "$prompt_file"
} > "$tmp/prompt.txt"

before_head="$(git -C "$cwd" rev-parse --short HEAD 2>/dev/null || echo none)"
before_tree="$(tree_of before)" || die "无法对工作树做快照（git add -A 失败）"
[ -n "$before_tree" ] || die "无法对工作树做快照"

args=(-p --model "$MODEL" --no-session-persistence --output-format json --max-turns "$max_turns" --tools "$tools")
[ "$allow_edit" -eq 1 ] && args+=(-y)

start_s="$(date +%s)"

# perl 在后台运行，bash trap 转发信号给它，perl 退出后 bash 仍然写日志。
# 这样无论是 Bash 工具超时（只杀 bash 自己的 PID）还是外部信号，都能终止整个委托。
# stderr 必须单独落 err.txt，不要加 2>&1：加了会把 stderr 并进 out.json（JSON 解析随之失败，成功也会被
# 误判成 no_result_event），而 err.txt 恒为空、日志里 stderr_tail 永远是 null（2026-11-29 修，与 preflight 块一致）。
perl -e '
  my $t = shift;
  my $pid = fork();
  exit 127 unless defined $pid;
  if ($pid == 0) { setpgrp(0, 0); exec @ARGV; exit 127; }
  setpgrp($pid, $pid);
  my $killgrp = sub {
    kill "TERM", -$pid; select(undef, undef, undef, 2);
    kill "KILL", -$pid; waitpid($pid, 0);
  };
  $SIG{ALRM} = sub { $killgrp->(); exit 124; };
  $SIG{TERM} = $SIG{INT} = $SIG{HUP} = sub { $killgrp->(); exit 143; };
  alarm $t;
  waitpid($pid, 0);
  my $st = $?;
  alarm 0;
  kill "KILL", -$pid;   # 正常结束后也清掉遗留的后台子进程
  exit(($st & 127) ? 128 + ($st & 127) : ($st >> 8));
' "$timeout_s" codebuddy "${args[@]}" < "$tmp/prompt.txt" > "$tmp/out.json" 2> "$tmp/err.txt" &
perl_pid=$!

# 转发信号给 perl，perl 会终止 codebuddy 的进程组
trap 'kill -TERM $perl_pid 2>/dev/null' TERM INT HUP

# 等 perl 退出
wait $perl_pid
raw_exit=$?
trap - TERM INT HUP

cd -- "$cwd" || die "工作目录不存在：$cwd"
duration_s=$(( $(date +%s) - start_s ))

sleep 1   # 进程组已被清理；稍等再采样，避免与刚退出的子进程竞争
after_head="$(git -C "$cwd" rev-parse --short HEAD 2>/dev/null || echo none)"
after_tree="$(tree_of after)" || after_tree=""
if [ -z "$after_tree" ]; then
  changed_files="（无法对委托后的工作树做快照，改动清单不可用，请手工核对）"
  diff_stat=""
  tree_changed=1
elif [ "$before_tree" = "$after_tree" ]; then
  changed_files=""; diff_stat=""; tree_changed=0
else
  tree_changed=1
  all_changed="$(git -C "$toplevel" diff-tree -r --name-status "$before_tree" "$after_tree" 2>/dev/null)"
  total_changed="$(printf '%s\n' "$all_changed" | wc -l | tr -d ' ')"
  changed_files="$(printf '%s\n' "$all_changed" | head -n 40)"
  [ "$total_changed" -gt 40 ] && changed_files="$changed_files
…（共 $total_changed 个，仅显示前 40 个，请用 git status 完整核对）"
  diff_stat="$(git -C "$toplevel" diff --stat "$before_tree" "$after_tree" 2>/dev/null | tail -n 20)"
fi

export D_OUT="$tmp/out.json" D_ERR="$tmp/err.txt" D_RAW_EXIT="$raw_exit" D_LOG="$LOG" D_CB_VERSION="$cb_version" \
       D_LABEL="$label" D_MODEL="$MODEL" D_CWD="$toplevel" D_DURATION="$duration_s" \
       D_CLASS="$classification" D_TRIGGER="$trigger" D_DIFF="$diff_stat" D_EDIT="$allow_edit" D_FILES="$changed_files" \
       D_HEAD_MOVED="$([ "$before_head" != "$after_head" ] && echo 1 || echo 0)" \
       D_TREE_CHANGED="$tree_changed"

node - <<'NODE'
const fs = require('fs');
const e = process.env;
const read = (p) => { try { return fs.readFileSync(p, 'utf8'); } catch { return ''; } };
const out = read(e.D_OUT);
const err = read(e.D_ERR);
const rawExit = Number(e.D_RAW_EXIT);
let code = 0;
let reason = 'ok';
let result = '';
let turns = null, inTok = null, outTok = null, denials = 0;

if (rawExit === 124) {
  code = 5; reason = 'timeout';
} else if (rawExit === 143) {
  code = 5; reason = 'terminated_by_signal';
} else if (rawExit === 127) {
  code = 3; reason = 'exec_failed';
} else if (!out.trim()) {
  code = 3; reason = 'empty_stdout';
} else {
  let events = null;
  try { events = JSON.parse(out); } catch { /* fallthrough */ }
  if (events && !Array.isArray(events)) events = [events];
  const final = events && [...events].reverse().find((x) => x && x.type === 'result');
  if (!final) {
    code = 3; reason = 'no_result_event';
  } else {
    result = typeof final.result === 'string' ? final.result : '';
    turns = final.num_turns ?? null;
    inTok = final.usage ? final.usage.input_tokens : null;
    outTok = final.usage ? final.usage.output_tokens : null;
    denials = Array.isArray(final.permission_denials) ? final.permission_denials.length : 0;
    if (final.is_error) { code = 2; reason = 'is_error'; }
    else if (denials > 0) { code = 6; reason = 'permission_denied'; }
  }
}

const stderrHead = err.trim().slice(0, 500);
// 判定失败就留档：写标记文件，bash 的 EXIT trap 看到后把 out.json / err.txt 复制到 ~/.claude/orchestrator-failures/
if (code !== 0) {
  try { fs.writeFileSync(require('path').dirname(e.D_OUT) + '/keep', String(code)); }
  catch (keepErr) { process.stderr.write(`delegate.sh: 写留档标记失败: ${keepErr.message}\n`); }
}
const record = {
  ts: new Date().toISOString(),
  label: e.D_LABEL, model: e.D_MODEL, cwd: e.D_CWD,
  codebuddy_version: e.D_CB_VERSION || null,
  stderr_tail: err.trim().slice(-2000) || null,
  out_file: code === 0 ? null : (e.D_OUT || null),
  classification: e.D_CLASS || null, trigger: e.D_TRIGGER || null,
  allow_edit: e.D_EDIT === '1', duration_s: Number(e.D_DURATION),
  input_tokens: inTok, output_tokens: outTok,
  exit: code, exit_reason: reason, raw_exit: rawExit,
  head_moved: e.D_HEAD_MOVED === '1', tree_changed: e.D_TREE_CHANGED === '1',
  stderr_head: stderrHead || null,
  git_diff_stat: e.D_DIFF || null,
  changed_files: e.D_FILES ? e.D_FILES.split('\n') : [],
  num_turns_reported: turns,  // 口径与 --max-turns 不一致，仅供参考
  result: result.slice(0, 200),
};
try {
  fs.mkdirSync(require('path').dirname(e.D_LOG), { recursive: true });
  fs.appendFileSync(e.D_LOG, JSON.stringify(record) + '\n');
} catch (logErr) {
  process.stderr.write(`delegate.sh: 写日志失败: ${logErr.message}\n`);
}

if (code === 0) {
  process.stdout.write(result + '\n');
  process.stderr.write(`delegate.sh: exit=0 tree_changed=${record.tree_changed}。exit 0 只表示 CodeBuddy 正常结束，不表示任务完成：必须核对改动并亲自跑测试。\n本次改动的文件（委托前后工作树快照差异，A=新增 M=修改 D=删除；不含 .gitignore 忽略的文件）：\n${e.D_FILES || '（无）'}\n`);
  if (rawExit !== 0) process.stderr.write(`delegate.sh: 警告 —— codebuddy 原始退出码为 ${rawExit} 但给出了 result，按成功处理，请留意\n`);
  if (e.D_EDIT === '1' && !record.tree_changed) process.stderr.write('delegate.sh: 警告 —— 允许编辑但工作区无任何变化，任务很可能没做成\n');
  if (record.head_moved) process.stderr.write('delegate.sh: 警告 —— 委托期间 HEAD 发生了移动（疑似被提交），请核对\n');
} else {
  process.stderr.write(`delegate.sh: 失败 exit=${code} reason=${reason}\n`);
  if (stderrHead) process.stderr.write(`codebuddy stderr: ${stderrHead}\n`);
  if (denials > 0) process.stderr.write(`permission_denials: ${denials} 项被拒\n`);
}
process.exit(code);
NODE
