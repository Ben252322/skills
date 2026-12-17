# 安装账本 hooks（可选，强烈建议）

skill 本体（SKILL.md + scripts/）无需安装即可使用。hooks 不装时，`ledger.py` 仍是可用的普通 CLI，只是失去两件事：Stop hook 的强制推进、compaction 后账本的自动恢复。

## 步骤

1. 把 `hooks.json` 里的两个 hook 合并进 `~/.claude/settings.json` 的 `"hooks"` 对象：`SessionStart` 与 `Stop` 各自 append 进现有数组，**不要替换已有的 hook 条目**。合并时把命令里的脚本路径改成实际安装位置（模板按 `~/.claude/skills/task-orchestrator/` 写）；hook 脚本内部路径均相对自身解析，装在哪都能用，只有这两条注册命令需要改。

2. 重启 Claude Code。

3. 验证（会话内执行，结束后别忘了清理；`<SKILL_DIR>` 为实际安装目录，如 `~/.claude/skills/task-orchestrator`）：

   ```bash
   python3 <SKILL_DIR>/scripts/ledger.py init --goal smoke-test
   # 随后尝试结束回合，应被拦下并显示账本板面；
   python3 <SKILL_DIR>/scripts/ledger.py abort --reason cleanup
   # abort 后即可正常结束会话。
   ```

## 说明

- 依赖 `python3`（纯标准库，无第三方包）。账本写在 `~/.claude/runs/<session-id>/ledger.json`。
- 测试：`cd <SKILL_DIR>/scripts && python3 -m unittest test_task_orchestrator`
- `running` 超时阈值默认 6 小时，可用环境变量 `TASK_ORCHESTRATOR_STALE_HOURS` 调整。
- 若同时安装了 task-relay（两者共用 `~/.claude/runs` 路径与账本格式）：hooks 只装其中一个 skill 的，避免同一账本被两个 Stop hook 重复拦截。
