#!/bin/zsh
# auto-issue 通用批处理入口（user scope，跨仓库）。
# 用法：zsh ~/.claude/skills/auto-issue/run-batch.zsh <slug> [--dry-run]
# launchd 定时调用（每仓库一个 plist），也可手动执行。
# 仓库差异全部收在 ~/.claude/auto-issue/repos/<slug>.zsh（sourced），
# 可选同名 <slug>.md 是仓库流水线附录（headless 会话按 SKILL.md 指引读取）。
#
# 配置必须定义：REPO_PATH。
# 配置可选：DEFAULT_BRANCH（默认 main）、RUN_DIR（默认 ~/.claude/auto-issue/run/<slug>）、
#   WORKSPACES（默认 <repo> 同级 <名>-workspaces）、REPORT_DIR（默认 ~/.claude/orchestrator-reviews/<repo 目录名>，
#     批报告收尾挪回目标）、REQUIRED_BINS（默认 "claude gh git"）、
#   EXTRA_DIRS（默认空，追加 --add-dir）、MODEL（默认 sonnet=轻量档）、MERGE_POLICY（默认 pr-only）、
#   CLAUDE_LAUNCHER（默认空=直接 claude；设为可执行脚本则经它启动 claude，如 GLM 认证路径）、
#   BATCH_SIZE / PARALLEL（可被 ISSUE_BATCH_SIZE / ISSUE_PARALLEL 覆盖，默认 3 / 1；并行已废弃，串行逐单元）、
#   agent 侧变量 DOM_LABELS / RISKY_PATHS / GATE_INFRA_PATHS / PATH_CLASSIFIER（语义见 SKILL.md 与
#   同目录 ONBOARDING.md，wrapper 不消费，由 headless 会话按 SKILL.md 读取配置文件获得）。
# headless 凭据：存在 ~/.claude/auto-issue/env（0600）时先 source（launchd 下无钥匙串访问，
# 文件内写 export CLAUDE_CODE_OAUTH_TOKEN=...，wrapper 兜底 export；token 由 `claude setup-token` 生成）。
#
# 权限模式：headless 会话用 --permission-mode acceptEdits + 目标仓库 .claude/settings.local.json
# 的 allow/deny 规则（fail-closed：未 allow 的工具调用直接失败，红线命令在 deny 里机械拦截）。
set -u

SLUG="${1:-}"
DRY_RUN=0
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=1
[[ -n "$SLUG" && "$SLUG" != --* ]] || { echo "usage: run-batch.zsh <slug> [--dry-run]" >&2; exit 2 }

export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/maven/bin:$HOME/.npm-global/bin:$HOME/.local/bin:$PATH"

CONFIG="$HOME/.claude/auto-issue/repos/$SLUG.zsh"
if [[ ! -r "$CONFIG" ]]; then
  echo "[run-batch] missing config: $CONFIG" >&2
  exit 2
fi

# 默认值先置底，config source 覆盖
REPO_PATH=""
DEFAULT_BRANCH="main"  # 通用默认；多分支仓库在配置里显式覆盖
RUN_DIR="$HOME/.claude/auto-issue/run/$SLUG"
WORKSPACES=""
REPORT_DIR=""
REQUIRED_BINS="claude gh git"
EXTRA_DIRS=""
MODEL="sonnet"  # 通用默认=轻量档（GLM profile 映射 glm-5.3-flash[1m]；2026-12-23 操作者改定）
MERGE_POLICY="pr-only"
CLAUDE_LAUNCHER=""
BATCH_SIZE=3
PARALLEL=1  # 并行已废弃（2026-12-25）：单 runner 上 CI 本就串行，串行逐单元无级联、429 风险低
source "$CONFIG"

# 环境变量优先（手动调参用），config 次之
BATCH_SIZE="${ISSUE_BATCH_SIZE:-$BATCH_SIZE}"
PARALLEL="${ISSUE_PARALLEL:-$PARALLEL}"
[[ -n "$REPO_PATH" && -d "$REPO_PATH/.git" ]] || { echo "[run-batch] REPO_PATH invalid: $REPO_PATH" >&2; exit 2 }
[[ -n "$WORKSPACES" ]] || WORKSPACES="${REPO_PATH:h}-workspaces"
[[ -n "$REPORT_DIR" ]] || REPORT_DIR="$HOME/.claude/orchestrator-reviews/${REPO_PATH:t}"
[[ -z "$CLAUDE_LAUNCHER" || -x "$CLAUDE_LAUNCHER" ]] || { echo "[run-batch] CLAUDE_LAUNCHER not executable: $CLAUDE_LAUNCHER" >&2; exit 2 }

LOG_DIR="$RUN_DIR/logs"
mkdir -p "$LOG_DIR" || exit 1
STAMP=$(date +%Y%m%d-%H%M%S)

skip() { echo "[$STAMP] $1" >> "$LOG_DIR/skip.log"; exit 0; }

for c in $=REQUIRED_BINS; do
  command -v "$c" >/dev/null 2>&1 || skip "missing binary: $c"
done

# launchd 下无钥匙串访问：source 凭据 env（存在时），供 claude -p 认证。
# env 文件内的赋值必须带 export（裸赋值不进子进程）；wrapper 兜底再 export 一次。
# 权限非 600 拒绝 source（fail-closed，token 文件群组/他人可读视为误配置）。
ENV_FILE="$HOME/.claude/auto-issue/env"
if [[ -r "$ENV_FILE" ]]; then
  perm=$(stat -f %Lp "$ENV_FILE")
  if [[ "$perm" == 600 ]]; then
    source "$ENV_FILE"
    if [[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]]; then
      export CLAUDE_CODE_OAUTH_TOKEN
    else
      skip "env file present but CLAUDE_CODE_OAUTH_TOKEN empty"
    fi
  else
    skip "env file $ENV_FILE perms $perm != 600; refusing to source"
  fi
fi

# 主 checkout 状态无关（2026-12-27 移除 branch+clean 守卫）：修复单元一律由
# task_workspace 基于 origin/<DEFAULT_BRANCH> 建 worktree（SKILL.md 阶段2 第1步），
# 批次不在主树做任何写操作；其他会话占用主树（如停在 feature 分支）不阻塞轮次。

# 互斥：锁 = lock/pid 文件。noclobber 收在函数内（setopt localoptions），防选项泄漏到
# 整个脚本击穿后续 >> 重定向；持锁进程死亡即接管（接管后再核对 pid 是自己，防竞争双持），
# 活进程在跑则跳过并落 skip.log。锁按 slug 隔离（RUN_DIR 每仓库独立）。
LOCK="$RUN_DIR/lock"
mkdir -p "$LOCK" 2>/dev/null
acquire_lock() {
  setopt localoptions noclobber
  echo $$ > "$LOCK/pid"
}
# 调用处静音：noclobber 的 file exists 报错走 shell 原始 stderr，命令自身 2>/dev/null 拦不住
if ! acquire_lock 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    skip "batch already running (pid $pid)"
  fi
  rm -f "$LOCK/pid"; rmdir "$LOCK" 2>/dev/null; mkdir -p "$LOCK" 2>/dev/null
  acquire_lock 2>/dev/null || skip "lock contention"
  [[ "$(cat "$LOCK/pid" 2>/dev/null)" == "$$" ]] || skip "lock contention (takeover race)"
fi
trap 'rm -f "$LOCK/pid" 2>/dev/null; rmdir "$LOCK" 2>/dev/null' EXIT

LOG="$LOG_DIR/$STAMP.log"

# 批处理工作区在主仓库外的同级目录，必须显式授权访问（fail-closed 下 cwd 外不可写）
mkdir -p "$WORKSPACES" 2>/dev/null
ADD_DIR_ARGS=(--add-dir "$WORKSPACES")
for d in $=EXTRA_DIRS; do
  ADD_DIR_ARGS+=(--add-dir "$d")
done

export ISSUE_BATCH_SIZE="$BATCH_SIZE" ISSUE_PARALLEL="$PARALLEL" AUTO_ISSUE_SLUG="$SLUG" MERGE_POLICY

# 报告落位兜底（2026-12-27）：~/.claude 是 Claude Code 内建敏感目录，headless 会话对
# orchestrator-reviews 的写入连 Bash tee/mv 也实测被拒（12-26 r2/r3、12-27 三轮降级证据），
# 报告降级落 WORKSPACES 后还会被下一轮同名覆盖（12-27 r1 报告丢失）。wrapper 是普通
# shell、无权限系统参与，收尾统一把批报告挪回规范位置；同名冲突加 -r2/-r3 后缀。
# 全量清扫不加 mtime 过滤：顺带救回此前轮次遗留的降级报告（自愈）。
move_reports() {
  mkdir -p "$REPORT_DIR" 2>/dev/null || { echo "[run-batch] REPORT_DIR mkdir failed: $REPORT_DIR"; return }
  local f base stem n cand
  # **/ 兜子目录：12-28 有一轮把报告降级进 tmp-auto-issue/ 子目录，顶层 glob 扫不到
  for f in "$WORKSPACES"/**/*issue-batch*.md(N); do
    base="${f:t}"
    [[ "$base" == latest-issue-batch.md ]] && continue  # 固定名交接副本留在 WORKSPACES，不挪回
    if [[ -e "$REPORT_DIR/$base" ]]; then
      stem="${base:r}"
      n=2
      while [[ -e "$REPORT_DIR/$stem-r$n.md" ]]; do n=$((n+1)); done
      cand="$REPORT_DIR/$stem-r$n.md"
    else
      cand="$REPORT_DIR/$base"
    fi
    mv "$f" "$cand" && echo "[run-batch] report moved: $f -> $cand"
  done
}

# 交接可读性（2026-12-29，issue #19）：报告挪回 REPORT_DIR 后复制一份固定名到 WORKSPACES
# ——headless 会话对已知路径 Read 可达，下轮恢复检查不再依赖 `ls -t` 列举（列举动作在
# headless 部分复合形式下 requires approval，PR #17 审查 MAJOR-1 的真等价路径）。
publish_latest_report() {
  local latest
  # om=mtime 降序（最新在前），[1] 取最新；Om 才是升序（最旧）——方向与直觉相反
  latest=("$REPORT_DIR"/*issue-batch*.md(Nom[1]))
  if [[ -n "${latest[1]:-}" ]]; then
    # 原子写：cp 失败时清掉旧副本，让「副本不存在 → 会话回退 ls -t」保持可信，
    # 不留下被会话当最新交接消费的过期副本；清理只由 cp/mv 失败触发（成功 echo
    # 失败不误删正确副本），return 保住「cp 失败 → 退出码非 0」的 wrapper 契约
    if cp "$latest[1]" "$WORKSPACES/latest-issue-batch.md.tmp" \
      && mv -f "$WORKSPACES/latest-issue-batch.md.tmp" "$WORKSPACES/latest-issue-batch.md"; then
      echo "[run-batch] latest report copied: ${latest[1]:t} -> $WORKSPACES/latest-issue-batch.md"
      return 0
    fi
    rm -f "$WORKSPACES/latest-issue-batch.md" "$WORKSPACES/latest-issue-batch.md.tmp"
    echo "[run-batch] latest copy failed, stale copy removed"
    return 1
  fi
  echo "[run-batch] no issue-batch report in REPORT_DIR, skip latest copy"
}

PROMPT="读取 $HOME/.claude/skills/auto-issue/SKILL.md，严格按其执行一轮完整批处理（目标仓库 slug=$SLUG，仓库 $REPO_PATH，默认分支 $DEFAULT_BRANCH：前置检查 → 阶段1 分诊 → 阶段2 修复 → 轮末复分诊 → 阶段3 报告）。"

# claude 启动方式：配置了 CLAUDE_LAUNCHER（如 GLM 认证路径）则经它透传
RUN_CLAUDE=(claude)
[[ -n "$CLAUDE_LAUNCHER" ]] && RUN_CLAUDE=("$CLAUDE_LAUNCHER")

{
  echo "== issue batch start $STAMP slug=$SLUG (batch=$BATCH_SIZE parallel=$PARALLEL model=$MODEL launcher=${CLAUDE_LAUNCHER:-none}) =="
  cd "$REPO_PATH" || exit 1

  # 空轮前置短路（issue #32）：无可处理 issue 不起 LLM。actionable = 带 auto-fix 的
  # open issue + 未分诊（无 auto-fix 也无 needs-human）的 open issue；needs-human 池
  # 不算可处理（转人工等待中）。fail-open：remote 归一化或 gh 探测失败不短路，照常
  # 起轮次——探测只是省成本的快路径，正确性由批内自有 fail-closed 前置兜底；锁竞争
  # 与环境故障在探测之前已报真实原因（探测只在「本轮真的要起 LLM」时执行）。
  # 空轮 exit 0：不写报告、不动 latest-issue-batch.md（交接文件空轮无权覆盖）。
  # 有意取舍（写进 SKILL.md）：空轮跳过该轮恢复检查/孤儿 worktree 清理——有 auto-fix
  # open issue 的轮次必然非空（清理对象都在 auto-fix 集合内），残留最多等到下一个非空轮。
  repo_url=$(git remote get-url origin 2>/dev/null || true)
  gh_slug=$(print -r -- "$repo_url" | sed -E 's#.*[:/]([^/]+/[^/.]+)(\.git)?$#\1#')
  actionable=""
  if [[ -n "$gh_slug" && "$gh_slug" == */* ]]; then
    actionable=$(gh issue list -R "$gh_slug" --state open --limit 300 \
      --json number,labels \
      --jq '[.[] | select((([.labels[].name] | index("auto-fix"))) or (([.labels[].name] | index("needs-human")) | not))] | length' 2>/dev/null || true)
  fi
  if [[ "$actionable" == 0 ]]; then
    open_n=$(gh issue list -R "$gh_slug" --state open --limit 300 --json number --jq 'length' 2>/dev/null || echo "?")
    echo "== issue batch empty-round $STAMP slug=$SLUG: ${open_n:-?} open / 0 actionable (skip LLM) =="
    exit 0
  fi
  [[ -n "$actionable" ]] && echo "== actionable=$actionable =="

  if [[ "$DRY_RUN" == 1 ]]; then
    echo "== dry-run: prechecks passed, would invoke: ${RUN_CLAUDE[*]} -p <prompt> --model $MODEL --permission-mode acceptEdits ${ADD_DIR_ARGS[*]} =="
  else
    "${RUN_CLAUDE[@]}" -p "$PROMPT" \
      --model "$MODEL" \
      --permission-mode acceptEdits \
      "${ADD_DIR_ARGS[@]}" \
      </dev/null
    rc=$?
    echo "== issue batch end $(date +%Y%m%d-%H%M%S) exit=$rc =="
    move_reports
    publish_latest_report
  fi
} >> "$LOG" 2>&1
