#!/bin/zsh
# skill-audit 每日审计入口（user scope）。
# 用法：zsh ~/.claude/skills/skill-audit/run-audit.zsh [--dry-run]
# launchd 定时调用（每日一槽），也可手动执行。单目标（skills 仓库），锁单把。
#
# 配置（可选，存在才 source）：~/.claude/skill-audit/config.zsh
#   REPO_PATH（必须，缺了直接失败）；MODEL（默认 sonnet=轻量档）；
#   RUN_DIR（默认 ~/.claude/skill-audit/run）；WORKSPACES（默认 <repo> 同级 <名>-workspaces）；
#   REPORT_DIR（默认 ~/.claude/orchestrator-reviews/<repo 目录名>）；
#   REQUIRED_BINS（默认 "claude gh git python3"）；EXTRA_DIRS（默认追加 ~/.claude/skills）；
#   CLAUDE_LAUNCHER（默认空=直接 claude；GLM 认证路径复用 auto-issue 的 headless launcher）；
#   AUDIT_MAX_ISSUES（默认 3）；AUDIT_WINDOW_DAYS（默认 7，仅首次无 marker 时用）；
#   MAX_DIGEST_BYTES（默认 262144）。
# 凭据与 run-batch.zsh 同协议：存在 ~/.claude/auto-issue/env（0600）时 source
# （launchd 下无钥匙串的 OAUTH token 路径；GLM launcher 路径不走这里）。
#
# 窗口语义：$RUN_DIR/last-run.epoch 是增量窗口起点；本轮 claude 退出 0 才更新——
# 失败重跑会重复覆盖同一窗口，无害（issue 去重 + 报告同名加后缀）。
set -u

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.npm-global/bin:$HOME/.local/bin:$PATH"

SKILL_DIR="$HOME/.claude/skills/skill-audit"
SKILLS_BASE="$SKILL_DIR:h"
CONFIG="$HOME/.claude/skill-audit/config.zsh"

# 默认值先置底，config source 覆盖
REPO_PATH=""
MODEL="sonnet"
RUN_DIR="$HOME/.claude/skill-audit/run"
WORKSPACES=""
REPORT_DIR=""
REQUIRED_BINS="claude gh git python3"
EXTRA_DIRS="$HOME/.claude/skills"
CLAUDE_LAUNCHER=""
AUDIT_MAX_ISSUES=3
AUDIT_WINDOW_DAYS=7
MAX_DIGEST_BYTES=262144
[[ -r "$CONFIG" ]] && source "$CONFIG"
[[ -n "$REPO_PATH" && -d "$REPO_PATH/.git" ]] || { echo "[run-audit] REPO_PATH invalid: $REPO_PATH" >&2; exit 2 }
[[ -n "$WORKSPACES" ]] || WORKSPACES="${REPO_PATH:h}-workspaces"
[[ -n "$REPORT_DIR" ]] || REPORT_DIR="$HOME/.claude/orchestrator-reviews/${REPO_PATH:t}"
[[ -z "$CLAUDE_LAUNCHER" || -x "$CLAUDE_LAUNCHER" ]] || { echo "[run-audit] CLAUDE_LAUNCHER not executable: $CLAUDE_LAUNCHER" >&2; exit 2 }
[[ -x "$SKILL_DIR/scripts/collect_sessions.py" && -x "$SKILL_DIR/scripts/check_skills.py" ]] \
  || { echo "[run-audit] collector scripts missing under $SKILL_DIR" >&2; exit 2 }

RUN_DATE=$(date +%Y%m%d)
LOG_DIR="$RUN_DIR/logs"
mkdir -p "$LOG_DIR" "$WORKSPACES" || exit 1
STAMP=$(date +%Y%m%d-%H%M%S)
LOG="$LOG_DIR/$STAMP.log"

skip() { echo "[$STAMP] $1" >> "$LOG_DIR/skip.log"; exit 0; }

for c in $=REQUIRED_BINS; do
  command -v "$c" >/dev/null 2>&1 || skip "missing binary: $c"
done

# 凭据（与 run-batch.zsh 同协议；GLM launcher 路径下这段是空操作）
ENV_FILE="$HOME/.claude/auto-issue/env"
if [[ -r "$ENV_FILE" ]]; then
  perm=$(stat -f %Lp "$ENV_FILE")
  if [[ "$perm" == 600 ]]; then
    source "$ENV_FILE"
    [[ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]] && export CLAUDE_CODE_OAUTH_TOKEN
  else
    skip "env file $ENV_FILE perms $perm != 600; refusing to source"
  fi
fi

# 互斥锁（单把；持锁进程死亡即接管，活进程在跑则 skip）
LOCK="$RUN_DIR/lock"
mkdir -p "$LOCK" 2>/dev/null
acquire_lock() { setopt localoptions noclobber; echo $$ > "$LOCK/pid"; }
if ! acquire_lock 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
    skip "audit already running (pid $pid)"
  fi
  rm -f "$LOCK/pid"; rmdir "$LOCK" 2>/dev/null; mkdir -p "$LOCK" 2>/dev/null
  acquire_lock 2>/dev/null || skip "lock contention"
  [[ "$(cat "$LOCK/pid" 2>/dev/null)" == "$$" ]] || skip "lock contention (takeover race)"
fi
trap 'rm -f "$LOCK/pid" 2>/dev/null; rmdir "$LOCK" 2>/dev/null' EXIT

# 增量窗口：marker = 上次成功轮次起点；首次回看 AUDIT_WINDOW_DAYS
MARKER="$RUN_DIR/last-run.epoch"
SINCE_EPOCH=$(date +%s)
if [[ -r "$MARKER" ]]; then
  SINCE_EPOCH=$(cat "$MARKER" 2>/dev/null || echo $SINCE_EPOCH)
else
  SINCE_EPOCH=$(( SINCE_EPOCH - ${AUDIT_WINDOW_DAYS%%.*} * 86400 ))
fi

# 报告落位兜底（同 run-batch.zsh：~/.claude 是内建敏感目录，headless 写不进
# orchestrator-reviews，报告先落 workspaces、由 wrapper 挪回；同名冲突加 -r2/-r3）
move_reports() {
  mkdir -p "$REPORT_DIR" 2>/dev/null || { echo "[run-audit] REPORT_DIR mkdir failed: $REPORT_DIR"; return }
  local f base stem n cand
  for f in "$WORKSPACES"/*skill-audit*.md(N); do
    base="${f:t}"
    if [[ -e "$REPORT_DIR/$base" ]]; then
      stem="${base:r}"
      n=2
      while [[ -e "$REPORT_DIR/$stem-r$n.md" ]]; do n=$((n+1)); done
      cand="$REPORT_DIR/$stem-r$n.md"
    else
      cand="$REPORT_DIR/$base"
    fi
    mv "$f" "$cand" && echo "[run-audit] report moved: $f -> $cand"
  done
}

# 机械预筛（普通 shell 无权限系统；digest 落 workspaces，会话只消费 digest 不碰 transcript 原文）
DIGEST="$WORKSPACES/sessions-digest.json"
CHECKS="$WORKSPACES/skills-check.json"

{
  echo "== skill audit start $STAMP repo=$REPO_PATH (model=$MODEL launcher=${CLAUDE_LAUNCHER:-none} since=$(date -r $SINCE_EPOCH +%Y-%m-%dT%H:%M:%S)) =="

  # 先检查后收集：部署自愈必须在 collect 消费（可能是旧的）抽取器之前完成
  python3 -I "$SKILL_DIR/scripts/check_skills.py" \
    --repo "$REPO_PATH" --install-dir "$SKILLS_BASE" --out "$CHECKS" \
    || { echo "check_skills failed"; exit 1 }

  # 部署自愈：安装副本落后 repo（repo-first，install 仅为部署产物）会让当轮审计拿旧代码跑
  # （2026-12-30 实证：旧抽取器把窗口外陈旧会话计进统计；2027-01-02 #53 实证自愈原只覆盖
  # skill-audit，其余 skill 已修规则经旧安装位复发，扩为遍历机械检查输出的全部 repo skills）。
  # 每 skill 独立判定：drift 非空且 only_in_install 为空 → rsync 自 repo 同步；
  # only_in_install 非空（含与 changed 并存）= 安装位有 repo 没有的文件，机器不得
  # 反向覆盖——该 skill 跳过留人工，其余 skill 照常同步，drift 留给审计会话按需转人工。
  # note（未安装）形态视作 drift → 自动安装进 user scope（repo-first，安装位是部署产物）。
  # 同步后重跑 check_skills 并复核已同步 skill 的 drift 清零再进 collect（「先检查后收集」
  # 次序不变）；复核仍有 drift = 同步未生效，fail-closed 停机。
  # 自愈正确性依赖安装位 check_skills.py 的 drift schema 稳定：schema 变更未同步时
  # 探针 .get() 链安全落 rc0，自愈静默失效（改 drift schema 前先想这层）；real_drift
  # 在探针与复核两段 inline python 各一份，改 schema 两处同改。
  HEAL_RC=0
  HEAL_LIST=$(python3 -I -c '
import json, sys
def real_drift(drift):
    if not isinstance(drift, dict):
        return False
    if drift.get("note"):
        return True
    return any(drift.get(k) for k in ("only_in_repo", "only_in_install", "changed"))
d = json.load(open(sys.argv[1]))
sync = []
skips = 0
for name, info in sorted((d.get("skills") or {}).items()):
    drift = (info or {}).get("drift")
    if not real_drift(drift):
        continue
    inst_only = drift.get("only_in_install") or []
    if inst_only:
        print("only_in_install:", "%s:%s" % (name, ",".join(inst_only)), file=sys.stderr)
        skips += 1
    else:
        sync.append(name)
if sync:
    print(",".join(sync))
elif skips:
    print("SKIP_ONLY")
sys.exit(3 if sync else 0)
' "$CHECKS") || HEAL_RC=$?
  if [[ "$HEAL_RC" -eq 3 ]]; then
    echo "install drift behind repo; self-heal sync per skill: $HEAL_LIST"
    if [[ "$DRY_RUN" == 1 ]]; then
      echo "dry-run: would rsync -a --delete + re-run check_skills + drift recheck; skipped (dry-run only verifies prechecks)"
    else
      for s in "${(s:,:)HEAL_LIST}"; do
        if [[ ! -d "$REPO_PATH/$s" ]]; then
          echo "self-heal repo dir missing (fail-closed): $s"
          exit 1
        fi
        rsync -a --delete --exclude=.git --exclude=__pycache__ "$REPO_PATH/$s/" "$SKILLS_BASE/$s/" \
          || { echo "self-heal rsync failed: $s"; exit 1 }
        echo "self-heal synced: $REPO_PATH/$s/ -> $SKILLS_BASE/$s/"
      done
      python3 -I "$SKILL_DIR/scripts/check_skills.py" \
        --repo "$REPO_PATH" --install-dir "$SKILLS_BASE" --out "$CHECKS" \
        || { echo "check_skills (post-heal) failed"; exit 1 }
      python3 -I -c '
import json, sys
def real_drift(drift):
    if not isinstance(drift, dict):
        return False
    if drift.get("note"):
        return True
    return any(drift.get(k) for k in ("only_in_repo", "only_in_install", "changed"))
d = json.load(open(sys.argv[1]))
skills = d.get("skills") or {}
left = []
for name in [s for s in sys.argv[2].split(",") if s]:
    if name not in skills:
        left.append("%s:<absent from post-heal skills>" % name)
        continue
    drift = (skills.get(name) or {}).get("drift")
    if real_drift(drift):
        left.append("%s:%s" % (name, json.dumps(drift, ensure_ascii=False, sort_keys=True)))
if left:
    print("drift-after-heal:", "; ".join(left), file=sys.stderr)
sys.exit(1 if left else 0)
' "$CHECKS" "$HEAL_LIST" \
        || { echo "self-heal drift not cleared (see drift-after-heal above); refusing to collect on stale deploy"; exit 1 }
    fi
  elif [[ "$HEAL_RC" -eq 0 && "$HEAL_LIST" == "SKIP_ONLY" ]]; then
    echo "install has repo-absent files (only_in_install, see probe stderr); NOT syncing (avoid reverse-cover), continuing on installed copy"
  elif [[ "$HEAL_RC" != 0 ]]; then
    # 探针失败（CHECKS 缺失/损坏）≠ 已知需部署而失败：状态未知回退到 PR 前行为
    # （不部署继续）；rsync/post-heal/drift-recheck 是已知需部署而失败，才 fail-closed 停机。
    echo "self-heal probe failed rc=$HEAL_RC (stderr above); continuing without heal"
  fi

  python3 -I "$SKILL_DIR/scripts/collect_sessions.py" \
    --since-epoch "$SINCE_EPOCH" --out "$DIGEST" --max-total-bytes "$MAX_DIGEST_BYTES" \
    || { echo "collect_sessions failed"; exit 1 }

  WINDOW_DAYS=$(( ( $(date +%s) - SINCE_EPOCH + 86399 ) / 86400 ))
  PROMPT="读取 $HOME/.claude/skills/skill-audit/SKILL.md，严格按其执行一轮完整审计（仓库 $REPO_PATH；会话 digest=$DIGEST，仓库机械检查=$CHECKS，窗口约 ${WINDOW_DAYS} 天：$(date -r $SINCE_EPOCH +%Y-%m-%d) 至今；本轮新建 issue 上限 $AUDIT_MAX_ISSUES；报告落 $WORKSPACES/${RUN_DATE}-skill-audit.md）。"

  RUN_CLAUDE=(claude)
  [[ -n "$CLAUDE_LAUNCHER" ]] && RUN_CLAUDE=("$CLAUDE_LAUNCHER")

  if [[ "$DRY_RUN" == 1 ]]; then
    echo "== dry-run: prechecks passed, would invoke: ${RUN_CLAUDE[*]} -p <prompt> --model $MODEL --permission-mode acceptEdits --add-dir $WORKSPACES $(echo $EXTRA_DIRS | tr ' ' '\n' | sed 's/^/--add-dir /' | tr '\n' ' ') =="
  else
    ADD_DIR_ARGS=(--add-dir "$WORKSPACES")
    for d in $=EXTRA_DIRS; do
      ADD_DIR_ARGS+=(--add-dir "$d")
    done
    cd "$REPO_PATH" || exit 1
    "${RUN_CLAUDE[@]}" -p "$PROMPT" \
      --model "$MODEL" \
      --permission-mode acceptEdits \
      "${ADD_DIR_ARGS[@]}" \
      </dev/null
    rc=$?
    echo "== skill audit end $(date +%Y%m%d-%H%M%S) exit=$rc =="
    if [[ "$rc" == 0 ]]; then
      date +%s > "$MARKER"
    fi
    move_reports
  fi
} >> "$LOG" 2>&1
