# skills

可复用的 agent skills 集合。每个子目录是一个独立 skill，遵循
[SKILL.md 规范](https://code.claude.com/docs/zh-CN/skills)（YAML frontmatter：name + description；多 agent 工具通用格式）。

## Skills 列表

| Skill | 用途 |
| --- | --- |
| [docs-hygiene](./docs-hygiene/) | 项目文档防腐：目录约定、设计文档生命周期、引用可达性门禁；可 user scope 安装（项目自有文档约定优先），与 task-orchestrator 在状态载体默认约定与文档校验两处衔接 |
| [task-orchestrator](./task-orchestrator/) | 多模型任务编排：低档优先（flash 档默认主力），Opus 按升级条件介入，CodeBuddy 承接机械批量；ledger 账本推进多任务完工，并行任务独立 worktree；「有问题」声明与提新 issue 按证据纪律（claim 三件套、置信三档、提单门，试行） |
| [auto-issue](./auto-issue/) | GitHub issue 自动分诊与批量修复批处理（跨仓库通用骨架）：打标分层 → 串行修复单元 → PR → 按仓库合入策略收尾；每仓库差异由 `~/.claude/auto-issue/repos/` 实例配置驱动（接入见其 [ONBOARDING.md](./auto-issue/ONBOARDING.md)）；verdict/止损评论与批次报告按证据纪律（与 task-orchestrator 同一契约，试行） |
| [no-comments](./no-comments/) | 代码注释卫生门禁：diff 新增注释行分类处置（叙述/死代码删除、约束类升级为类型/测试/lint 后删并声明证据、外部约束引用放行）；PreToolUse 守卫挂 `git push`，漏做必被拦、规避靠审查；user scope 零 per-repo 配置（安装见其 [INSTALL.md](./no-comments/INSTALL.md)） |
| [skill-audit](./skill-audit/) | skills 仓库每日审计：增量扫全部会话 transcript 机械抽信号 + 仓库机械检查，六维度（触发路由/内容正确性/知识回流/可靠性与权限/效率成本/价值防腐）产出 findings，去重建 issue 直进 auto-issue 修复队列；launchd 定时（接入见其 [ONBOARDING.md](./skill-audit/ONBOARDING.md)） |

## 维护约定

**本仓库是这些 skill 的源码真源（repo-first）**：改动先落本仓库，原则是通用——
不绑定具体某一个业务仓库（业务仓库差异一律走实例配置或目标仓库自身文档，不写死在 skill 正文）；
合入后再同步到本机安装位置（task-orchestrator / auto-issue / docs-hygiene 均为
`~/.claude/skills/<name>/`）。auto-issue 的每仓库运行时配置
（`~/.claude/auto-issue/repos/`）是实例数据，不进本仓库。

## 使用方法

**作为 agent skill 加载**（面向兼容 SKILL.md 规范的通用 agent）：

```bash
# 用户级（所有项目可用）
cp -r docs-hygiene ~/.agents/skills/

# 或项目级（随仓库共享给协作者）
cp -r docs-hygiene <项目>/.agents/skills/
```

`.agents/skills/` 为通用约定位置；所用 agent 工具若另有自己的 skill 目录，以其文档为准。

**`task-orchestrator` 说明**：脚本与文档按相对自身位置取用路径，装在任意位置均可；
唯 `hooks.json` 模板按 `~/.claude/skills/task-orchestrator/` 写死两条 hook 注册命令——
装到别处时合并进 settings.json 前先改这两条路径（详见其 [INSTALL.md](./task-orchestrator/INSTALL.md)）。

加载后，各 skill 按 description 自动触发：`docs-hygiene` 管文档结构、文档去留、文档漂移、设计文档归档时机；`task-orchestrator` 管任务分工编排、多任务账本与并行工作区（hooks 安装见其 [INSTALL.md](./task-orchestrator/INSTALL.md)）。

**只取机械门禁**（不想引入整套标准）：

```bash
cp docs-hygiene/scripts/check-docs-links.js <项目>/scripts/
# 按脚本头注释调整配置区，然后 package.json：
#   "check:docs": "node scripts/check-docs-links.js"
#   "test:verify": "npm run lint && npm run check:docs && <既有门禁>"
```

## 新增 skill

1. `mkdir <skill-name>`，按规范写 `SKILL.md`（第三人称 description，正文用指令式）
2. 重资源放 `scripts/`（可执行）、`references/`（按需加载的参考）、`assets/`（输出素材）
3. 回到本 README 登记一行

## 来源

- `docs-hygiene`：提炼自 keshiqing-miniapp 仓库 2026-10-16/17 的文档重组实践
  （16 篇文档清点 → reviewer subagent 评审 → 重组 + 门禁落地），含评审修正后的结论。
- `task-orchestrator`：提炼自 keshiqing-miniapp 等项目的多模型编排实践
  （2026-11/12 试点实测：委托失败熔断、审查锚定、评审批次控制、ledger 账本机制）。
- `auto-issue`：提炼自 fufu-wms 仓库 2026-12 的 issue 自动分诊与无人值守批量修复实践
  （分诊打标、gate-infra 机械防线、串行修复单元、止损与批次报告），骨架已通用化，
  与特定业务仓库解耦。
- `no-comments`：提炼自 2026-12-29 对 pstack `no-comments` 的对比设计与 Opus 评审
  （BLOCKER 修正：守卫挂点 `gh pr create` → `git push`；M3 修正：约束类 finding 补
  `--resolved-by` 证据关闭）。分类哲学借 pstack（默认处理+白名单+约束升级），
  执行哲学为本仓库 guard 学说（fail-open，漏做必被拦、规避靠审查）。
- `skill-audit`：2026-12-29 设计的「审计 → 建单 → 自动修复」闭环上游。机械预筛
  （`collect_sessions.py` 会话信号抽取 + `check_skills.py` 仓库机械检查）喂给轻档会话研判，
  六维度体系含「会话教训未回流」（用户纠正过但 skill 没沉淀，同类错会重犯）这一最高价值信号。
- `task-orchestrator` 的设计纪律（第 2.4 步：红旗清单、双稿、唯一安全事实、设计文档模板）借鉴
  [pstack](https://github.com/PickleBoxer/pstack)（poteto / Lauren Tan，MIT）的 architect /
  blast-radius / rationale-template 机制，按本框架语境裁剪本地化（2026-12-29）。
  其证据纪律（claim 三件套、置信三档、提单门；`auto-issue` 评论契约同源）借鉴 pstack 的
  principle-prove-it-works / show-me-your-work / benny triage-issue-reports / why epistemics
  （2026-12-31）。
