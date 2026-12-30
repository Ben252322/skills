# auto-issue 新仓库接入与运行时配置（user scope，跨仓库）

skill 本体（SKILL.md 通用骨架 + run-batch.zsh 通用入口 + scan-gate-diff.py 机械防线）随
skills 源码仓库维护，安装位置 `~/.claude/skills/auto-issue/`；改动先落源码仓库，再同步到安装位置。
本文件描述的 `~/.claude/auto-issue/` 是**运行时实例目录**：只放每仓库的差异配置、运行时状态与凭据，
实例配置不进源码仓库；**没有配置文件的仓库不参与定时批处理**。

## 目录结构

- `~/.claude/auto-issue/repos/<slug>.zsh` — 机器配置，被 wrapper `source`。必须定义 `REPO_PATH`；可选：
  `DEFAULT_BRANCH`（默认 main）、`RUN_DIR`（默认 `~/.claude/auto-issue/run/<slug>`）、
  `WORKSPACES`（默认仓库同级 `<名>-workspaces`）、`REPORT_DIR`（默认 `~/.claude/orchestrator-reviews/<repo 目录名>`，
  批报告收尾挪回目标，wrapper 同名冲突自动加 `-r2` 后缀）、`REQUIRED_BINS`（默认 `claude gh git`）、
  `EXTRA_DIRS`（追加 `--add-dir`）、`MODEL`（默认 sonnet=轻量档）、
  `BATCH_SIZE` / `PARALLEL`（默认 3 / 1；并行已废弃，串行逐单元）、
  `DOM_LABELS`（dom 互斥标签列表，空则不打 dom 标签）、`RISKY_PATHS`（重修复路径提示）、
  `GATE_INFRA_PATHS`（分诊级文本提示：预打 gate-infra 标签，外延/裁决由 PR 级机械复核分流，见 SKILL.md「gate-infra 处置程序」）、
  `PATH_CLASSIFIER`（PR 级分级脚本说明）、`CLAUDE_LAUNCHER`（默认空=直接 claude；设为可执行脚本则经它启动 claude）、
  `MERGE_POLICY`（`auto-policy` = CI 绿后按仓库 policy 自动合入；`pr-only` = 停在 PR 等人工，**缺省按 pr-only 处理**）。
- `~/.claude/auto-issue/repos/<slug>.json` — `scan-gate-diff.py --tier` 的门禁路径清单（priority_absolute /
  absolute_reviewable / semi / extension / dotdir_absolute 五类 + non-gate 兜底；`absolute_reviewable`
  未声明的仓库其裁决面按 `absolute` 止损）。仓库附录 `<slug>.md` 中的清单文字是它的镜像；
  不变量：五类并集 = 仓库 policy isGateInfra 全集。
- `~/.claude/auto-issue/repos/<slug>.md` — 仓库流水线附录（可选但推荐）：PR body 机械要求、合入细节、
  子模块规则、仓库级前置依赖。headless 会话按 SKILL.md 指引必读。
- `~/.claude/auto-issue/run/<slug>/` — 每仓库运行时目录（锁、日志、launchd 输出）。

## 新仓库接入清单

1. **仓库内权限 allowlist（前置，硬要求）**：headless 是 fail-closed，目标仓库需有 gitignored 的
   `.claude/settings.local.json`，allow 覆盖批处理所需的 git/gh/构建命令，deny 拦截 force-push、
   `gh pr merge`、`--no-verify`、直接 push 默认分支等红线拼写。allow 刻意不含 `git -C` 与 `gh api`
   （逼逐段校验拼写；可参照本机既有实例仓库的规则抄）。
   allow 还需含 `python3 -I -c`（前置探活，或等价宽条目）——缺则 SKILL.md 前置检查的探活首查即拒，
   必验项按不满足处理整轮不跑。
2. **配置/附录可读性（前置，硬要求）**：headless 会话读不到 `~/.claude/auto-issue/repos/` 下的文件时会
   **静默跳过**（有真实事故证据）——配置里必须设 `EXTRA_DIRS` 把 `~/.claude/auto-issue/repos`（与报告目录）
   放进 `--add-dir`，或在仓库 allowlist 加对应 Read 规则；SKILL.md 前置检查会先验这一点，验不过本轮不跑。
3. 写 `repos/<slug>.zsh`（从本机既有实例裁剪）。
4. 写 `repos/<slug>.md` 附录：仓库 AGENTS.md/CLAUDE.md 指引、PR body 要求、合入策略细节、
   门禁基建三类清单（与 `<slug>.json` 同步）。仓库没有像样文档时，skill 走保守模式
   （只分诊、除 L0 外全部 needs-human）。
5. 仓库标签初始化（首轮分诊也会自建，可提前手工建好上色）：`auto-fix`、`needs-human`、
   `lvl:L0|L1|L2`、`dom:*`。
6. **launchd 凭据（用 launchd 时前置，两条路径二选一）**：launchd 下 claude 拿不到钥匙串
   （真实事故：定时轮次 "Not logged in" 数秒失败）。
   - **GLM 路径（本机当前实例采用）**：配置 `CLAUDE_LAUNCHER="$HOME/.claude/skills/auto-issue/claude-glm-headless.zsh"`
     ——keys 在 `~/.zshrc.local`（GLM_API_KEYS/GLM_API_KEY），经本地 failover 代理认证
     （与 `~/.zshrc` 的 `claude-glm` 函数同协议，代理脚本 `~/.claude/scripts/claude-glm-proxy.py`）。
     该 launcher 不带 `-d`：批处理权限仍是 acceptEdits + 仓库 allowlist。
   - **OAUTH token 路径（订阅账号、其他机器）**：一次性 `claude setup-token`，把
     `export CLAUDE_CODE_OAUTH_TOKEN=<token>` 写进 `~/.claude/auto-issue/env`
     （**必须 chmod 600**——非 600 wrapper 拒绝 source；赋值**必须带 `export`**——wrapper 会兜底 export）。
     两条路径不要同时用（双凭据易混淆）。手动跑批（终端内）不依赖这两者。
7. launchd（可选，不装则只手动触发）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.auto-issue.<slug></string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string>
    <string>/Users/<user>/.claude/skills/auto-issue/run-batch.zsh</string>
    <string><slug></string>
  </array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>2</integer><key>Minute</key><integer>30</integer></dict>
  <key>StandardOutPath</key><string>/Users/<user>/.claude/auto-issue/run/<slug>/launchd.out</string>
  <key>StandardErrorPath</key><string>/Users/<user>/.claude/auto-issue/run/<slug>/launchd.err</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
```

   多仓库把 Hour/Minute 错开；锁按 slug 隔离，同名 slug 不会双跑。

   每小时调度：StartCalendarInterval 只留 `Minute`（缺 `Hour` 即每小时该分钟）。要避开特定时段
   （如套餐高峰）用数组逐 dict 枚举（dict 可带 `Weekday`，0/7=周日…6=周六）；
   本机实例见 `~/Library/LaunchAgents/com.auto-issue.*.plist`。

   每小时槽 + 空轮短路是组合动机（2026-12-30 起）：高频槽保证「issue 创建 → 打标」的
   可见延迟上界为一个调度周期，wrapper 的空轮探测让无可处理 issue 的轮次不起 LLM
   （日志 `empty-round` 行，见 SKILL.md 前置检查节）——高频调度的成本由短路兜住。

## 合入后同步（repo-first 收尾）

治理改动 squash 合入默认分支后，安装位不会自动更新——遗漏同步 = 定时链路持续消费旧代码
（2026-12-30 实证：抽取器修复合入后未同步，次日审计仍跑旧版）。每个有改动的 skill 目录收尾两步：

```zsh
rsync -a --delete <仓库>/<skill>/ ~/.claude/skills/<skill>/
python3 -I ~/.claude/skills/skill-audit/scripts/check_skills.py --repo <仓库根>  # drift 清零才算收尾完成
```

- auto-issue 批处理由附录 `finish_unit.py --post-merge-cmd` 自动执行（见各仓库 `<slug>.md`「门禁与合入」节）；
- skill-audit 自身的遗漏由 `run-audit.zsh` 部署自愈兜底：定时轮次在 collect 前检测 skill-audit
  安装副本 drift，repo 侧新（`changed`/`only_in_repo`）即自动同步后重跑检查；安装位存在 repo 没有
  的文件（`only_in_install` 任一非空，**含与 `changed` 并存**）视为绕过 repo-first 的人为改动，
  机器不反向覆盖——**整体**跳过同步（不是部分同步）照常审计，drift 留给审计会话按需转人工；
  `--dry-run` 只验前置，不含真实自愈。

## 手动操作

- 跑一批：`zsh ~/.claude/skills/auto-issue/run-batch.zsh <slug>`
- 只验前置不真跑：`... run-batch.zsh <slug> --dry-run`
- 调批参数：`ISSUE_BATCH_SIZE=5 zsh ... run-batch.zsh <slug>`（ISSUE_PARALLEL 已废弃，固定串行）
