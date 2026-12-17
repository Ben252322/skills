# skills

可复用的 agent skills 集合。每个子目录是一个独立 skill，遵循
[SKILL.md 规范](https://code.claude.com/docs/zh-CN/skills)（YAML frontmatter：name + description；多 agent 工具通用格式）。

## Skills 列表

| Skill | 用途 |
| --- | --- |
| [docs-hygiene](./docs-hygiene/) | 项目文档防腐：目录约定、设计文档生命周期、引用可达性门禁 |
| [task-orchestrator](./task-orchestrator/) | 多模型任务编排：按认知复杂度在 Opus/Sonnet/CodeBuddy 间分工，ledger 账本推进多任务完工，并行任务独立 worktree |

## 使用方法

**作为 agent skill 加载**（面向兼容 SKILL.md 规范的通用 agent）：

```bash
# 用户级（所有项目可用）
cp -r docs-hygiene ~/.agents/skills/

# 或项目级（随仓库共享给协作者）
cp -r docs-hygiene <项目>/.agents/skills/
```

`.agents/skills/` 为通用约定位置；所用 agent 工具若另有自己的 skill 目录，以其文档为准。

**`task-orchestrator` 例外**：其 hooks 与脚本按 `~/.claude/skills/task-orchestrator/` 写死路径，
Claude Code 用户请安装到该目录（`cp -r task-orchestrator ~/.claude/skills/`）；若坚持装到
`.agents/skills/`，需同步改 hooks.json 两条命令及 stop_guard.py / session_context.py 各一处 `LEDGER_CMD`。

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
