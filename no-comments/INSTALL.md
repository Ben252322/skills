# 安装（no-comments）

## 1. skill 本体

```bash
cp -r no-comments ~/.claude/skills/
```

装完后 agent 可按 SKILL.md description 自动触发（清理注释、判定注释去留、配置
allow_patterns 等问句都会命中）。

## 2. PreToolUse 守卫（push 门禁，可选但推荐）

守卫不装，本 skill 只是一套「跑得到的检查」；装了才是「漏不掉的检查」。
把 `hooks.json` 里的 PreToolUse 段合并进 `~/.claude/settings.json`（user scope，
跨库生效——任何仓库的普通 `git push` 都会在推送前过一遍注释扫描）：

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash",
        "hooks": [ { "type": "command",
                     "command": "python3 -I ~/.claude/skills/no-comments/scripts/guard_push_comments.py",
                     "timeout": 30 } ] }
    ]
  }
}
```

注意：

- `hooks.json` 模板按 `~/.claude/skills/no-comments/` 写死路径，装到别处先改。
- 与 `guard_git_push.py`（force-push/保护分支拦截）同层共存：本守卫只管普通 push
  的 diff 内容，force/mirror/--no-verify 仍由它拦。
- fail-open：守卫自身或 checker 出错一律放行，不会卡会话。

## 3. 迁移期建议（report-only 两周）

存量在途分支的新增行里常带着合法的存量式注释，装守卫当天就 enforce 会在下一次
CI 修复 push 时误拦。建议先在常改动仓库的根放一份：

```json
// .no-comments.json（仓库根）
{ "report_only": true }
```

观察两周 findings 的误报率，把确属仓库约定但命中关键词的模式加进
`allow_patterns`（正则数组），然后删掉 `report_only` 转正。
误报基线也可以直接测：`python3 -I scripts/check_comments.py --repo <仓库> --report-only`。

## 4. per-repo 配置（`.no-comments.json`）

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `disabled` | bool | `false` | 整体停用（守卫与 CLI 都直接放行） |
| `report_only` | bool | `false` | 只报告不阻断（迁移期/观察用） |
| `allow_patterns` | string[] | `[]` | 正则数组；命中的注释行直接放行（白名单优先于一切分类）。改它会在 PR diff 里可见——团队可见的豁免比口头约定可靠 |
| `base` | string | — | 显式基线 ref（如 `"origin/develop"`，推荐全限定 ref）：默认分支陈旧/多开发线仓库的基线纠偏。优先级：CLI `--base`（守卫按 push 目标传入远端跟踪 ref）> 此配置 > 探测（origin/HEAD → develop/main）。注意这是显式豁免面：不得配 `HEAD`/`@`/当前分支名——diff 恒空等于整仓豁免，`load_config` 直接报配置错（rc 2）。指向不存在的 ref 同样报配置错（rc 2），守卫侧按 fail-open 放行并留 note（含 checker stderr 原因），不会静默回落到错误基线扫描 |

## 5. CI 可选增强（仓库 opt-in）

想要物理级保障（绕过 agent 会话也能拦）的仓库自行接线，CI 模式复用同一脚本
（`actions/checkout` 需 `fetch-depth: 0`，本地 diff 逻辑即 CI 模式，无需 `gh pr diff`）：

```yaml
- run: python3 -I no-comments/scripts/check_comments.py --repo . --base origin/${{ github.base_ref }}
```

阻断级 findings 让 check 变红，修复 push 后同一轮 CI 重跑——与任何 CI 修复的成本
一致，不产生额外环节。

## 6. 卸载

从 `~/.claude/settings.json` 删掉对应 PreToolUse 段，再删 `~/.claude/skills/no-comments/`。
