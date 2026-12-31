---
name: no-comments
description: 代码注释卫生门禁（跨仓库通用，零 per-repo 配置）。机械扫描 diff 新增注释行并分类处置：叙述性注释、注释掉的死代码、裸 lint 抑制删除；约束说教（"do not remove"/IMPORTANT/别删/workaround 等）先升级为类型/测试/lint 再删，以 --resolved-by 声明证据；外部约束引用、许可证头、工具指令、API 契约文档放行。PreToolUse 守卫挂 git push，阻断级 findings 拦下（fail-open；漏做必被拦，规避靠审查）。当需要清理或审查代码注释、判断某条注释该不该留、配置 allow_patterns 豁免、或给仓库接 CI 注释检查时使用。分类哲学源自 pstack 的 no-comments，执行层为本仓库 guard 学说。
---

# 注释卫生（no-comments）

## 目的

注释是**最弱的不变量表达**：「别动这段」写在注释里，人和 agent 都会失手；写成类型、
测试或 lint，机器会拦。本 skill 治理的不是「注释的数量」，是「注释替代了本应可执行
的约束」这件事：约束说教升级成可执行物后删除；复述代码的叙述删除；只有代码表达不了
的外部事实（依赖/平台/协议强加的行为、issue/RFC 链接、许可证头、API 契约文档）才保留。

分类哲学借鉴 pstack 的 `no-comments`（默认处理 + 白名单 + 约束升级）；执行哲学不照搬——
pstack 靠会话内流程纪律（专用子代理 + 验收环），本 skill 用机械门禁兜「漏做」，
语义质量交给既有审查环节（task-orchestrator 的 MODEL_REVIEW 维度）。两层互补：
漏做必被拦，规避（改写措辞、远程建 PR、web UI）靠审查。

## 分类判定

| 类别 | 例子 | 处置 |
| --- | --- | --- |
| 叙述/横幅 | `// 获取用户`、`// ===== 分割线 =====` | 直接删 |
| 注释掉的死代码 | 连续 ≥2 行带代码特征的注释 | 直接删（git 历史即备份） |
| 约束说教 | `// do not remove`、`# 别删`、`IMPORTANT:`、`too risky`、无引用的 `workaround` | **先升级**为类型/测试/lint/CI 规则，删注释，跑检查时 `--resolved-by <file:line>` 指向新增的非注释行；确实无法升级而纯删除的，`--resolved-by deleted --reason "<理由>"` 且理由写进交付说明 |
| 裸 lint 抑制 | `@ts-ignore`、无规则名的 `eslint-disable`、bare `# noqa` | 修根因或收窄成带规则+理由的形式 |
| 带注解抑制（警告） | `@ts-expect-error`、`eslint-disable-next-line <rule> -- <理由>`、`# noqa: F401` | 可留，自清理 |
| 白名单（放行） | 文件头 5 行内许可证/版权、`prettier-ignore` 等工具指令、**带 URL/issue 引用的外部约束**（`// Workaround for Node 16 bug, see #123` 恰是最想保留的那类）、纯链接 | 不报 |

机械层判定顺序：**许可证 → 工具指令 → 纯链接 → allow_patterns → 抑制 → 约束关键词 → 死代码 → 横幅**。
只扫 diff **新增行**；基线已有的行、开发期加了又删的行自动过滤——报的就是会进 PR 的行。

## 工作流

### 1. 主检查点：提 PR 前（self-review 时，push 之前）

```bash
python3 -I ~/.claude/skills/no-comments/scripts/check_comments.py --repo <仓库根>
```

此时修 findings 是普通本地 commit，PR 的 CI 只跑一遍干净 diff——这是整个设计里
唯一省 CI 的挂点，**不要把首次处置拖到 push 之后**。

### 2. 处置 findings

- 叙述/死代码/横幅：删，本地 commit。
- 约束说教：判断约束是否真实存在（读邻近代码追符号）。真实→升级（加测试/类型/lint）
  再删注释，重跑时带 `--resolved-by <新增非注释行的 file:line>`；不真实或已过时→
  直接删；无法机械升级又必须留的→改写成不含关键词的**事实陈述**（「解析器依赖字段
  顺序」就是合规形态，说教形态不是）或配仓库 `allow_patterns`。
- 守卫拦下时（exit 2）：按 stderr 指引本地处置后重试 push；**不要**用 `gh api`、
  `-R` 远程建 PR 等方式绕——那是规避，审查会按 BLOCKER 处理。

### 3. 机械兜底：push 守卫

`guard_push_comments.py` 挂 user-scope PreToolUse（安装见 INSTALL.md），对普通
`git push` 推送前重扫一遍 diff，阻断级 findings 直接拒绝。挂点是 `git push` 而非
`gh pr create`/merge：前者是所有编辑离开本机的唯一咽喉，覆盖追加 push；后两者
在 agent 流里要么太晚（分支已推送）要么根本不存在（合入走 policy 脚本）。
守卫 fail-open：自身故障放行，绝不卡会话。改 `cd` 目标可定位 worktree 仓库根。

### 4. 豁免与迁移

- 仓库级：`.no-comments.json`（根目录）配 `allow_patterns`（正则）/`report_only`/`disabled`/`base`
  （显式基线 ref，默认分支陈旧/多开发线仓库的基线纠偏），见 INSTALL.md。
  改 allow_patterns 的 PR 可见，团队可见的豁免优于口头约定。
- 迁移期：存量仓库先 `report_only: true` 两周测误报率再转正。
- 单条合法保留走改写措辞（对注释而言，换个说法避开关键词**就是**合规）；模式化的
  仓库约定走 allow_patterns；不做逐条 inline ack（那本身是新注释，且必然被批量盖）。

## 与其他 skill 的衔接

- **task-orchestrator**：单元 self-review 步骤条件引用本检查；L2 的 MODEL_REVIEW
  增加注释卫生维度——约束类注释的升级是否充分（`--resolved-by` 是声明不是验证，
  语义判断由审查代理兜底）。
- **auto-issue**：其 scan-gate-diff 扫「放松信号」且命中不阻断；本 skill 扫「注释
  质量」且默认阻断——两者威胁模型不同，不互相替代。无人值守批处理接入前先在
  该仓库配 `report_only` 观察误报率。

## 边界（机械层的诚实声明）

- 检测不到：跨未变更行打开的块注释里的新增行、无关键词特征的语义级叙述、
  「升级是否充分」的语义验证。这三层由 MODEL_REVIEW 维度兜底。
- 不验证：纯删除是否恰当（`--resolved-by deleted --reason` 只是记录，不是放行条件——
  删除后的 diff 自然没有 findings，机械层无从比对）。
- 不覆盖：force push（由 guard_git_push 拦）、非 diff 途径（web UI 编辑等）、
  不在语法表里的文件类型。
- 扫描面与推送面的偏差：refspec src≠HEAD 的形态（如 `git push origin other:target`）
  扫的是 HEAD 工作树相对基线的 diff，不校验 src ref 指向的内容——src 与 HEAD 分叉时
  被推送的内容与被扫描的内容可能不同（checker 尚无 `--head` 参数，属已知边界）。
- 扫描基线（#43 修正）：follow-up push 取 push 目标分支的远端跟踪 ref
  `refs/remotes/<remote>/<branch>`（守卫从 refspec 解析，不联网 fetch）——「新增」=
  相对该分支远端现值，默认分支陈旧/多开发线仓库不再把别线已合入内容算成新增；
  首推/解析不出回退「配置 base > origin/HEAD -> develop/main」探测，探测选错的仓库
  靠配置 `base` 纠偏。deny 信息里带 base 可核对；本地长期不 fetch 时远端已合入的行
  仍可能误报为新增，`git fetch` 一次即可消除；确属仓库约定的进 allow_patterns。
- 误报处置优先级：改写措辞 > allow_patterns > report_only 迁移期 > 放弃阻断。
