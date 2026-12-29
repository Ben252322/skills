# skill-audit 接入与运行时配置（user scope）

skill 本体（SKILL.md + run-audit.zsh + scripts/）随 skills 源码仓库维护，安装位置
`~/.claude/skills/skill-audit/`；改动先落源码仓库再同步安装位置（repo-first）。
运行时实例目录 `~/.claude/skill-audit/` 只放配置、锁与窗口 marker，不进源码仓库。

## 接入清单

1. 同步安装：`rsync -a --delete <仓库>/skill-audit/ ~/.claude/skills/skill-audit/`
2. 写 `~/.claude/skill-audit/config.zsh`（最小配置只填 REPO_PATH）：

```zsh
# skill-audit 配置（变量语义见 run-audit.zsh 头注释）
REPO_PATH="$HOME/haibin/qiang-tools/skills"
MODEL="sonnet"  # GLM profile 映射轻量档；审计是研判型任务，成本优先默认轻档
CLAUDE_LAUNCHER="$HOME/.claude/skills/auto-issue/claude-glm-headless.zsh"  # launchd 下无钥匙串，走 GLM 认证
EXTRA_DIRS="$HOME/.claude/skills"
AUDIT_MAX_ISSUES=3
AUDIT_WINDOW_DAYS=7  # 仅首次无 marker 时用；之后 marker 增量
```

3. 前置：目标仓库 `.claude/settings.local.json` 已按 auto-issue ONBOARDING 配好
   （审计会话需要 `gh issue` 读创编、`gh label` 系列；审计不改文件，allow 面比修复批小）；
4. launchd（可选，不装则只手动触发）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.skill-audit.<slug></string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>/Users/<user>/.claude/skills/skill-audit/run-audit.zsh</string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>5</integer><key>Minute</key><integer>23</integer></dict>
  <key>StandardOutPath</key><string>/Users/<user>/.claude/skill-audit/run/launchd.out</string>
  <key>StandardErrorPath</key><string>/Users/<user>/.claude/skill-audit/run/launchd.err</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
```

   多仓库复制 plist 改 Label 与 config（当前实现单目标：config 只有一份 REPO_PATH；
   第二目标需先扩 wrapper 为 slug 参数化——未做前不要硬塞）。

## 手动操作

- 跑一轮：`zsh ~/.claude/skills/skill-audit/run-audit.zsh`
- 只验前置不真跑：`... run-audit.zsh --dry-run`
- 只重放抽取（不起会话）：`python3 -I ~/.claude/skills/skill-audit/scripts/collect_sessions.py --days 2 --out /tmp/digest.json`
- 重置增量窗口（下次全量回看 7 天）：`rm ~/.claude/skill-audit/run/last-run.epoch`
