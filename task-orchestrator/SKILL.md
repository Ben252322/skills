---
name: task-orchestrator
description: 通用任务编排框架：flash 档为默认主力（一切非硬规则任务默认当前档位执行，杂务子代理显式派发轻量模型别名），CodeBuddy-DeepSeek 承接机械批量，Opus 仅在分档硬规则触发的深度审查、两轮修不掉的失败诊断或用户点名时介入，按认知复杂度在成本、速度与质量之间取平衡；多任务请求先建 ledger 账本（scripts/ledger.py），配 Stop/SessionStart hooks 强制推进到完工；并行任务需要独立 worktree 用 scripts/task_workspace.py。当用户要求编排任务分工、控制模型成本、「设计后交更强模型审查」，或要求多任务连续做完不中途停（"把这些都做完"、"按计划全部实现"、"中间别停"），或需要并行任务工作区、按仓库工作流分级（L0/L1/L2）决定评审强度时使用。
allowed-tools: Read, Bash, Grep, Glob, Agent
---

# 任务编排框架

本框架提供**跨项目通用**的任务分类与委托策略：**flash 档模型承接绝大多数任务**（主会话直接执行 + 显式派发给轻量模型别名的简单任务），CodeBuddy（DeepSeek V4.1 Flash）承接批量机械执行，Opus 只在硬规则强制的深度审查与升级制诊断时介入，优化成本与质量。

**适用范围**：任何软件开发项目——前端、后端、全栈、基础设施、数据工程。框架按认知复杂度而非技术栈分类，不含任何特定项目的事实。

**路径约定**：下文 `<SKILL_DIR>` 指代本 skill 的安装目录（agent 加载提示中的 base directory，如 `~/.claude/skills/task-orchestrator`），装在其他位置时按实际路径替换；若加载提示未给出 base directory，先用 `ls <候选目录>/scripts/ledger.py` 确认 skill 实际位置再替换。skill 的脚本与文档均相对自身取用路径，不依赖特定安装位置；唯 hooks 注册命令需按安装位置调整（见 INSTALL.md）。

## 使用场景

当收到用户请求时，先调用本 skill 分析任务类型，然后：
- **直接执行**：Claude Code 适合的高推理任务
- **委托执行**：CodeBuddy 适合的批量机械任务，通过 `bin/delegate.sh` 调用（见「第 4 步：委托执行契约」）
- **混合编排**：复杂任务拆解为多阶段，指导分工

## 模型编排支持

框架支持多模型协作，实现成本与质量的平衡：

### 模型选择策略

成本姿态：**低档优先，升级需要条件**。默认一切任务由当前档位直接执行或显式派发给轻量别名，更强档位只在满足明确的升级条件时介入——「感觉这个任务比较复杂」不是升级条件（「flash 档」指映射为轻量模型的别名，如某环境下 `sonnet`/`haiku` → glm-5.3-flash，见下方「档位名是能力档」）：

- **Claude Sonnet 5.5**：日常开发、设计、实现（平衡速度与质量）
- **Claude Opus 5.5**：两个自动入口 + 用户点名——①分档硬规则触发的 MODEL_REVIEW（第 0.2 步，审查代理固定 Opus 档）；②升级制诊断（同一问题连续 2 轮修不掉，见下）；③用户点名要求
- **CodeBuddy (DeepSeek V4.1 Flash)**：批量机械执行（按模板扩写、批量重命名、长日志归纳）。测试命令本身直接执行，不委托

**升级条件（flash → Opus），满足任一才升级**：
1. 第 0.2 步任一硬规则触发——必须 MODEL_REVIEW，审查代理固定 Opus 档，不得降级
2. 同一问题连续 2 轮修复失败——spawn 一个 Opus 诊断子代理，只要根因分析与修复建议；改动与验证仍由当前档位执行。判定口径：同一问题 = verify 失败的是同一断言/用例，换用例即重新计数；首次实现失败计第 1 轮。任务级兜底：同一任务 verify 累计失败 ≥3 轮（无论失败用例是否相同）也升级诊断——「同一用例」口径只用于判断诊断子代理的问题范围，防止 A↔B 来回回归把计数永远归零
3. 用户点名要求 Opus

不满足以上条件时不升级，质量靠默认纪律保证：验收清单自查、自查时逐条记录「已核对一致」的事实项（状态码、错误码映射、契约字段等）并用 `git show`/源码复核其中 1–2 条写入交付说明、命中硬规则必审、超大 diff 先拆 PR。一次 Opus 审查/诊断的花费显著高于普通任务（暂无实测倍数，以 `orchestrator-log.jsonl` 实测为准）——把 Opus 花在硬规则强制的审查上，而不是预防性地撒在所有任务上。

**档位名是能力档，不是模型别名。** 以启动环境 `ANTHROPIC_DEFAULT_OPUS/SONNET/HAIKU_MODEL` 的实际映射为准（`env | grep ANTHROPIC_DEFAULT` 可查），不要假设别名与上文档位同名即等价。映射到轻量模型（如 glm-5.3-flash）的别名不承担「独立设计与实现」：设计、状态机/幂等/锁等核心逻辑留在主会话；**审查不派给轻量别名**——命中硬规则或用户点名时按硬规则 5 走 Opus 档审查子代理，不因主会话或别名的档位而降级。该别名只承接**显式派发**的简单任务——设计已完全指定后的机械实现、按模板扩写用例、文档同步（契约/矩阵行）、有界的信息归纳、≥3 文件的批量局部修改（此项实际经判据 B 派 CodeBuddy）——且其产出是待验证的 claim：diff 主会话亲读，verify 主会话亲跑。主会话本身映射到轻量模型时同理：核心逻辑仍在主会话做，审查义务不随主会话档位降低而豁免；何时动 Opus 由「模型选择策略」的升级条件决定，不要把核心逻辑静默降给轻量别名。

### 典型多模型工作流

1. **实现 → 按条件审查模式**（默认）
   - 当前档位直接设计并实现
   - 按验收清单自查，并复核 1–2 条已核对的事实项写入交付说明（口径见「模型选择策略」末段默认纪律）
   - 自查时跑注释卫生检查（装了 no-comments skill 才适用）：`python3 -I ~/.claude/skills/no-comments/scripts/check_comments.py --repo <仓库根>`——findings 在 push 前本地处置（叙述/死代码删，约束类先升级为类型/测试/lint 再删并 `--resolved-by` 声明证据），别拖到 push 后，费一轮 CI
   - 仅当第 0.2 步硬规则触发（或用户点名）时 spawn Opus 审查
   
2. **失败诊断升级制**
   - 当前档位直接分析、修复、重跑测试
   - 同一问题连续 2 轮修不掉 → Opus 诊断一次拿根因，修复与验证回到当前档位

完整真实示例（历史会话的完整 prompt、审查意见与实测记录）见 [MULTI_MODEL_EXAMPLES.md](./MULTI_MODEL_EXAMPLES.md)。

## 仓库工作流分级对接（L0/L1/L2）

各仓库在自己 AGENTS.md / CLAUDE.md 里定义评审触发级别（哪些改动算高风险），本框架只提供机制，两边通过 `.claude/orchestrator.json` 的 `model_review_paths` 机械衔接。通用映射：

| 仓库分级 | 典型触发 | 本框架机制 |
| --- | --- | --- |
| L0（快车道） | 纯文档、文案、样式 | 直接执行 + 主 agent 自查 diff，不 spawn review agent |
| L1（默认） | 常规 bugfix、不触及契约/状态机/迁移/并发的功能 | 默认流程 + 主 agent 自审 diff，不 spawn review agent |
| L2（强制深审） | 业务契约、状态机、Flyway/DB 迁移、事务/锁/并发、跨模块重构 | MODEL_REVIEW 硬规则（第 0.2 步规则 4）：spawn design-reviewer 锚定审查，审查维度必须包含仓库声明的契约符合性与注释卫生（约束类注释的升级是否充分——`--resolved-by` 是声明不是验证，判定标准见 no-comments skill）；P0/P1 修复后复审增量直到闭环 |

要点：

- 级别定义归仓库，机制归本框架。仓库没定义分级时，按第 0.2 步通用硬规则走，不凭感觉发明级别。
- L2 的轮次与停下条件：评审批次控制（3 轮上限）与仓库红线（如「P0 两轮未闭环停下请示」）同时生效，取较严者。
- 审查记录落 `$HOME/.claude/orchestrator-reviews/<仓库名>/<日期>-<任务名>.md`（见 3.4），仓库交付说明引用该路径。

## 并行任务工作区（task_workspace.py）

写域不相交的 ready 任务并行派发时，各自需要独立 worktree 与分支。`scripts/task_workspace.py` 提供通用管理（任意仓库，`--repo` 参数化）：

```bash
python3 <SKILL_DIR>/scripts/task_workspace.py new <name> --repo <仓库根> [--base <基线分支>] \
  [--branch-prefix <前缀>] [--after-new <准备命令>]
# list / clean [--all] / done <name> 同理
```

- 工作区位置：默认仓库同级 `<仓库名>-workspaces/<name>`，分支 `<前缀>/<name>`（`--branch-prefix`，默认 `task`），基线自动探测 `origin/HEAD` → `develop` → `main`（可用 `--base` 覆盖；多 worktree 并行时建议先 `git fetch` 并显式 `--base origin/main`，避免基于陈旧的本地分支建树）。
- `--after-new <命令>`：建树（含子模块初始化）后**经 `/bin/sh -c` 在树内执行**的仓库级准备（如把 hooks 指向本树、装依赖）；命令里 `$(pwd)` 等可正常展开，非 0 退出则**保留现场**并 exit 3。分支已存在时脚本会复用并打印「复用已保留分支」——squash 合并后旧分支含陈旧提交，见此输出先删旧分支再重建。反例锚点：准备命令**只能**经 `--after-new` 传入——把脚本路径当 `new` 的位置参数会被 argparse 以 unrecognized arguments 拒绝（auto-issue 附录初始化脚本误传形态，2026-12-30 审计实证多会话复发）。
- `new` 幂等：同名任务重复执行复用现有 worktree；`done` 删树保留未合并分支，之后 `new` 同名会复用该分支继续做（重建路径）。
- 子模块从主仓库本地对象库（`.git/modules/`）初始化，不走远端——自动化场景下 SSH 克隆可能挂起数分钟；含子模块的 worktree 删除（deinit → 删目录 → prune）与脏树保护（有未提交改动拒绝清理）都已在脚本内处理。
- 脏树永远保留：派发前 `$L` 账本记 worktree 路径；任务 done 前确认改动已提交推送。

## CI 等待与合入收尾原语（wait_for_gate / finish_unit / 本地验证）

推送后不要手写 `sleep N; gh pr checks` 轮询、也不要挂后台 watcher（两者是 transcript 实测的最大墙钟浪费与泄漏源），统一用 `scripts/` 下原语（跨库通用，仓库差异走参数；设计依据见 fufu-wms `docs/design/2026-12-28-harness-efficiency-batch-design.md`）：

```bash
# 等待 PR 门禁：自适应退避轮询；基建类红灯自动 rerun --failed 一次；
# 绿后校验 baseRefOid 是否漂移（漂移 exit 3 给同步路径，不白等）；
# 单 job 排队 >15m 逐轮 WARN（机器级 runner 饿死另有 launchd 看门狗）
python3 <SKILL_DIR>/scripts/wait_for_gate.py --repo OWNER/REPO --pr N \
  [--base develop] [--rerun-infra] [--max-wait 2400] [--workflow ci] [--once]
# 退出码：0 绿 / 1 仍 pending(--once) / 2 未知红灯 / 3 需同步 / 4 超时 / 5 用法错误

# 合入收尾五阶段：policy（可选）→ merged 校验 → 补关 issue → post-merge 命令 → task_workspace done
python3 <SKILL_DIR>/scripts/finish_unit.py --repo OWNER/REPO --pr N [--issues "1,2"] \
  [--policy-cmd "..."] [--post-merge-cmd "..."] [--worktree <name>] [--delete-branch] [--dry-run]
```

- 红灯分类特征（checkout/子模块/网络/runner 掉线）自动重试**一次**即交还主会话诊断；自动 rerun 不计入仓库红线「同一红灯连续修两次停下」的人工修复轮次。
- 本地预检原语：`scripts/e2e_local.sh`（后台起服务 + 探活 + 裸跑 playwright `reuseExistingServer` + 分级清杀自启服务；`--frontend-dir/--test-dir` 支持服务/测试不在仓库根的布局，如 fufu-wms 的 `ui/`）、`scripts/local_baseline.py`（`git worktree add --detach <base>` + 跑测试 + 打印 check-coverage 门禁命令——覆盖率类改动先跑它再推，防「无基线假绿」）。
- 单元推送纪律配套：push 每单元一次，CI 等待期在账本推进下一单元（流水线），parked 放行前 stop_guard 会提醒检查是否有可并行单元。

## 多任务账本：把「跑到完工」变成机制

决策树回答「每个任务派给谁」，账本回答「整个运行还剩什么、能不能停」。请求捆绑多个任务或含多步计划（"把这些都做完"、"按计划全部实现"、"中间别停"），或接手一份仍有未完成项的 handoff/清单时，先建账本再开工。账本在 `~/.claude/runs/$CLAUDE_CODE_SESSION_ID/ledger.json`，状态在磁盘上：compaction 不丢，Stop hook 强制推进。CLI 约定：下文用 `$L` 指代 `python3 <SKILL_DIR>/scripts/ledger.py`，实际执行时把 `<SKILL_DIR>` 解析为实际安装绝对路径写入命令——每次 Bash 调用都是新 shell，不要靠先 `L="..."` 再 `$L ...`（zsh 不做词切分，整串会被当成命令名；变量也不跨调用保留）。只有主会话写账本，子代理与 CodeBuddy 一律不碰。

配套 hooks（安装见 INSTALL.md；未装时本节照常可用，只是失去强制推进与自动恢复，此时关键节点主动 `$L status` 对账，并如实告知用户）：

- **Stop hook（stop_guard.py）**：每次尝试结束回合都读账本。还有 ready 任务就拒绝结束并点名待派任务——所以「要不要继续？」永远不需要问，继续是已授权的。有任务 `running` 时放行结束，完成通知会唤醒会话。同一账本连续 3 次被拦而账本无实质进展（仅 `(id, status)` 变化算进展，记 note 不算）则放行并提示 stalled，防死锁；hook 自身出错一律放行，绝不卡死会话。
- **SessionStart hook（session_context.py）**：compaction/resume 后自动把账本全文注回上下文；新会话与 /clear 会提示同目录遗留的未关账本，可用 `adopt` 接管。
- **PreToolUse 守卫（user scope settings.json，跨库）**：`guard_git_push.py`（force-push/no-verify/保护分支直推/`gh pr merge` 默认全拦——仓库 policy 明文声明的豁免形态除外，hook 看不到 cwd、需显式 `--repo` 判定目标库）与 `guard_fg_sleep.py`（主会话前台 `sleep ≥60s` 拒绝，指向后台 `wait_for_gate.py`）——两者 fail-open，自身出错放行不卡会话。装了 no-comments skill 时另有 `guard_push_comments.py`（普通 push 前 diff 注释扫描，阻断级 findings 拒绝，fail-open 同款，安装见其 INSTALL.md）。

### 拆账本（开工前）

`$L init --goal "<一句话结果>"`，然后逐条 `$L add <id> --title "..." --acceptance "..." --verify "..."`，依赖用 `--deps`（可重复或逗号分隔）。规则：

- 一条任务 = 一个可验证单元（约一个 commit）。写不出 acceptance 和 verify 命令就是还没拆好，先研究再拆（研究本身可以是任务）。
- acceptance 就是「任务完成定义与状态回写」里的验收清单条目；verify 是收工时主会话要亲自跑的命令——子代理/委托的「完成」是 claim 不是证据，与第 4 步委托核对同一原则。
- 用户点名的每一项都要进账本（漏进账本的任务等于不会被做），加上用户期待的收尾步骤（测试、PR）。运行中发现的新任务当场 `$L add`；用户插话的新需求也先 add 再做，别让插话顶替账本成为计划——与目标无关的一次性问答直接做，不动账本。

### 派发与回写

`$L next` 取 ready 任务，然后**同一条消息**里完成：`$L set <id> --status running` + 按决策树派发（CodeBuddy 走第 4 步委托契约；Claude 子代理用下面的 brief）。标 running 不派发、或派发不标记，都会让 hook 与现实脱钩。默认当前分支单任务串行；写域不相交的 ready 任务至多 3 个并行，worktree 用 `task_workspace.py` 创建（见「并行任务工作区」）。

给 Claude 子代理的 brief 模板（一行任务可压成一段）：

```
GOAL        <一句话，无聊天上下文也能执行>
MODEL       <显式指定别名：haiku（杂务）/ opus（仅硬规则审查或升级诊断）；
             与硬规则 5 同一纪律：不写就是继承会话模型，成本随会话档位漂移>
SCOPE       <允许写的路径> / <禁止触碰> / <分支>
CONTEXT     <文件指针；上游任务报告全文贴入；审查类任务附 3.2 的四项锚定>
ACCEPTANCE  <该任务的 acceptance 各条>
VERIFY      <verify 命令与已知坑>
FORBIDDEN   不越 SCOPE；不 merge/rebase/force-push/部署/对外发消息；不跑 ledger.py；
            不停下来提问：做合理决定并记入 DEVIATIONS
REPORT      status (done|blocked)、改动文件、commit SHA、verify 实跑命令与结果、
            DEVIATIONS、发现的后续项
```

**子代理的 model 显式指定规则**（spawn 时 `model` 参数不省略，与硬规则 5 同一纪律）：

- **杂务子代理显式 `model: "haiku"`**：有界的信息归纳、文档/契约同步、简单单文件修改等——把这类任务的读文件与长输出挪出主会话上下文。归纳分流：有界小归纳（单文件/少量文件、一次能读完）走 haiku 子代理；大批量归纳（判据 B 阈值：读 ≥5 文件或数千行日志）走 CodeBuddy。契约同步注意：契约文件常命中 `model_review_paths`，杂务改动照样触发硬规则 4 的 Opus 审查，派发前预期到这一步。映射校验同「档位名是能力档」：haiku 别名实际映射不是轻量模型时，杂务留在主会话自己做（子代理往返核对的成本高于自己做）
- **设计/核心逻辑不派子代理**：主会话自己做。子代理产出是待验证的 claim，设计类任务的往返核对成本通常高于自己做
- **审查子代理固定 `model: "opus"`**（硬规则 5），升级诊断子代理同理（升级条件 2）
- 其余情形：任务留在主会话或委托 CodeBuddy，不 spawn「档位不明」的子代理

完成后：亲自读 diff、跑 verify。通过 `$L set <id> --status done --report "<sha + 一句话>"`；失败则带原始 brief + 失败输出派新的修复子代理（保持 running）；两轮仍败（计数口径见升级条件 2）先走升级条件 2——Opus 诊断一次拿根因，修复回到当前档位再给 1 轮，仍修不掉才 `$L set <id> --status blocked --note "<原因>"`；诊断子代理遇 402/401/429 等可用性错误按硬规则 5 的规则处理（换 Opus 档别名重试一次，仍败标「诊断未完成」并转 blocked），note 如实写明。发现的后续项当场 add。然后立即回到派发——不要在有 ready 任务时结束回合。

设计回退信号（scrap，试行）：实现期每次为同一 shape 加 workaround、特判分支或类型逃生舱（`any`/强转/恒有的可选字段），当场 `$L note` 计一次；同一 shape 累计 ≥2 次即判 sketch 错了而不是实现错了——停手回第 2.4 步重画（新 sketch 先小于旧 sketch 再生长），重画后计数重置（与升级条件 2「换用例即重新计数」同构）。这与升级条件 2 相互独立：升级条件 2 回答「这个 bug 修不修得掉」，scrap 回答「承载它的 shape 对不对」。偏差是信号不是摩擦，不要在错误的设计上继续打补丁。

等运行外部的事（发布流水线、CI、评审人、需要用户的浏览器操作）不是 running：`$L set <id> --status parked --note "<在等什么>"`。parked 保持运行打开但允许会话停止；外部事件发生后置回 running 再派。`running` 超 6 小时（`TASK_ORCHESTRATOR_STALE_HOURS` 可调）会被 hook 视为没有活着的子代理，拦下要求对账。

### 决策词汇：decide 与 gate

- 有合理默认的选择（命名、方案细节、一次实验能裁决的事）：自己定并 `$L decide <id> --question "..." --choice "..."`，继续做；最终报告列出全部 decide 供用户纠偏。本次运行内用户授予的权限（"合并不用问我"）也用 decide 记录，可活过 compaction。
- 只有不可逆动作（merge、部署、生产数据、force-push 共享分支、对外发消息）或真正的产品/偏好分歧，才 `$L gate <id> --question "..." --default "..." --why-human "..."`——why-human 必须说清为什么默认与实验都裁决不了。挂起后继续做所有不依赖它的任务；用户答复后 `$L answer <id> --choice "..."` 回写（答案即终局时 `--status done|dropped`）。审查产出的「阻止发布」类条件若等人工（如用户执行 E2E），用 gate 表达。「是否继续做剩下的」永远不是 gate。
- 用户明确要求中途暂停才 `$L pause --user-quote "<原话>"` 后停，恢复 `$L resume`；取消某任务 `--status dropped --note`。

### 收尾与跨会话

- 全部终态后 `$L close`（把被 blocked 依赖卡死的任务自动标 blocked），写最终报告：landed 清单与验证方式、每个 gate 的问题与所施默认、blocked/dropped 及原因、`$L status` 板面。
- 接手旧运行（handoff、/clear 后）：`$L adopt <旧 session-id>`——running 任务会被重置为 pending（子代理属于旧会话），核对已有输出后再派。`$L list` 列出全机未关账本；没人接的 `abort --reason` 关掉。
- compaction 后迷路：`$L status` 是唯一真源；账本与现实不符时对账，不要跟 hook 争辩。

### 本节要防的失效模式

- 做完两三个任务就问「后面的要继续吗？」——答案永远是继续，剩什么由账本决定。
- compaction 后丢计划——hook 会注回账本；没装 hook 就主动 `$L status`。
- 标 running 没派发、或派发没标记——两者都让 hook 与现实脱钩，必须同一消息完成。
- 让用户的插话顶替账本成为计划。

## 决策树

### 第 -1 步：CodeBuddy 可用性（仅当本次方案含委托时）

委托失败最贵的不是 token，而是「写了 prompt → 等了 50 秒 → 退出码 3 → 返工」。所以**每个会话首次委托前**必须做一次健康检查：

```bash
<SKILL_DIR>/bin/delegate.sh --preflight --cwd "<仓库根>"
```

退出码 0 才允许在本次会话委托；非 0 时在编排方案里显式写一行「CodeBuddy 不可用（原因）」，该任务改由 Claude 直接执行，**不要**在同一个会话里反复试。

会话内熔断：连续 2 次委托失败（任意退出码）后，本会话不再委托，剩余任务全部改由 Claude 执行，并在交付说明里如实写明。

实测记录（2026-11-27/28，keshiqing-miniapp Task 1）：两次委托分别以 exit 3 `no_result_event`（49 秒，工作树无变化）与 exit 5 结束，最终 code-review 也因 deepseek-flash `402 Insufficient Balance` 中断。两次失败日志的 stderr 与 token 字段均为空，事后无法诊断——这就是 `--preflight` 与「日志必须带错误尾部」的来源。


### 第 0 步：加载配置并检查硬规则

**0.1 加载项目配置。** 依次查找 `.claude/orchestrator.json`：
1. `git rev-parse --show-toplevel` 下（当前 worktree 根）
2. 主仓库根（`git rev-parse --git-common-dir` 的上级目录）——git worktree 不会带上未入库的配置文件

两处都没有时，在编排方案里显式输出一行「**未加载项目配置**」，不要静默当作没有——此时硬规则 1/2/4 全部不适用（只剩 ≥5 文件/≥300 行的规则 3），支付、认证、迁移等路径不会触发 Opus 审查；如本次改动涉及这类路径，向用户建议补一份 `orchestrator.json`（至少 `always_claude` 与 `model_review_paths`）。

**0.2 分档硬规则。** 分类不能完全凭当前档位自己判断（成本压力大时，审查最先被省掉）。满足下列**任一**条件，必须走 MODEL_REVIEW，不得降级：
1. diff 命中项目配置 `always_claude` 的路径
2. 同一个改动同时命中项目配置 `interface_boundaries` 中某一组的两端——两端各自测试全绿、契约却对不上，是最隐蔽的一类缺陷。未配置 `interface_boundaries` 时本条记为「不适用（未配置边界）」，不要让执行者自行猜测哪些目录算两端
3. 改动文件 ≥5 个，或新增 ≥300 行
4. diff 命中项目配置 `model_review_paths`——仓库在配置里声明的强制深审路径（业务契约、数据库迁移、并发锁实现等），即该仓库工作流分级中的最高级（详见「仓库工作流分级对接」）。未配置时本条记为「不适用（未配置分级路径）」
5. **审查代理的模型必须显式指定，且固定为 Opus 档。** spawn 审查子代理时 `model` 参数不得省略（省略即继承会话模型，审查质量随会话档位漂移），且只能取映射为最高能力档的别名（通常 `opus`，以实际映射为准）；不得用 Sonnet/haiku 档别名做审查——A/B 实测中映射到轻量模型的 `sonnet` 漏掉了逐字可核的 BLOCKER，却在总结里宣称「吻合」，且报告读起来与 Opus 档同样专业。审查代理返回 `402`/`401`/`429`/模型不存在等**可用性**错误时，换一个 Opus 档内可用的别名重试**一次**，仍失败则标注「审查未完成」并告知用户；不得把「审查没跑成」写成「审查通过」，也不得降到低档位模型凑合

编排方案必须写明触发了哪一条（没触发则写「无」）。同时写入审查记录；若同一任务也有委托，用 `--trigger` 传给 `delegate.sh`（委托本身通常取值「无」），便于事后回看分档是否合理。

**0.3 配置与判据冲突时以判据为准。** 若项目配置把「直接执行」类命令（如 `npm run test:*`）派给 CodeBuddy，按第 B 节判据直接执行，并提示用户更新配置。

### 第 1 步：任务分类

根据任务特征快速分类（按优先级检查）：

#### A. 必须用 Claude Code 的场景（HIGH_REASONING）

触发条件（满足任一即判定）：
1. **架构设计与决策**
   - 新功能的技术方案设计
   - 重构计划与影响评估
   - 跨模块依赖分析
   
2. **业务逻辑实现**
   - 涉及状态机、工作流的代码
   - 数据一致性保证（事务、幂等性、竞态处理）
   - 复杂的业务规则实现
   
3. **测试策略设计**
   - 集成测试的数据库断言设计
   - E2E 测试场景规划
   - Mock 策略设计
   
4. **质量把关**
   - Code Review 执行（需理解上下文和最佳实践）
   - 性能瓶颈分析
   - 安全漏洞评估
   
5. **上下文密集型任务**
   - 需要理解项目特定约束（AGENTS.md / CLAUDE.md 等约定文档）
   - 需要跨文件推理（如重命名 API、追踪调用链）
   - 错误诊断（需要理解症状与根因）

#### B. 适合委托 CodeBuddy 的场景（LOW_COMPLEXITY）

**先判断「值不值得委托」，再判断「能不能委托」。** 每次委托都有固定代价：起进程、加载工具定义（实测默认约 25k input token，用 `--tools` 收窄后约 7k）、数秒延迟，以及主会话写 prompt、读结果、核对 diff 的 token。收益只来自一件事：**把大量机械工作挪出主会话的上下文**。注意主会话本身已是 flash 档时，委托省的主要是上下文而非单价——CodeBuddy 本来就是 flash，不为「多给 flash」而委托 flash，判据照常执行。

**直接执行，不要委托**（一次 tool call 就完成）：
- `npm run test:*` / `lint` / `build` / `check:*` 这类命令本身
- `git status` / `git log` / `git diff`
- 读单个文件、单次 grep、改一两行

命令输出预计很长时，不要为了省上下文去委托：直接执行并用 `| tail -n 40` 或 `grep` 截断。只有**需要理解后归纳**的超长输出（数千行日志、几十个失败用例分类）才值得委托。

**值得委托**（满足任一，且同时满足下面三个前提）：
- 机械地新建/修改 ≥3 个文件，或 ≥100 行模板化改动（按已有测试模板扩写用例、批量重命名、codemod、样板组件）
- 需要读 ≥5 个文件后按固定格式产出摘要
- 超长输出的理解性归纳

三个前提（缺一不可）：
1. 任务边界明确，输入输出无歧义
2. 有自动化验证手段（测试、lint、编译），委托完成后由主会话亲自运行
3. 不触碰「必须强制走 Claude」的路径（见「分档硬规则」与项目配置 `always_claude`）

阈值（≥3 文件 / ≥100 行）只是起步值。`bin/delegate.sh` 会写日志，积累后再据此校准，不要当作定论。

具体任务类型：
1. **样板代码生成**：基于现有模板复制新组件/模块，按已有模式补充测试用例
2. **批量局部性修改**：多文件重命名、统一更新配置值、批量添加注释
3. **信息归纳**：把大量文件或日志读完后按固定格式汇总

#### C. 混合编排场景（HYBRID）

特征：任务可拆解为"设计"+"执行"两阶段，或需要多轮迭代验证。

示例：
- 实现新功能 = 当前档位设计实现 + CodeBuddy 生成样板 + （硬规则触发时）Opus 审查
- 修复失败测试 = 当前档位直接运行测试 + 分析失败 + 重跑验证（无需委托）
- 重构代码 = 当前档位规划 + CodeBuddy 执行机械替换 + 当前档位验证
- 架构设计 = 当前档位初稿 + （命中硬规则或用户点名时）Opus 深度审查 + 当前档位修订

#### D. 多模型审查场景（MODEL_REVIEW）

特征：当前档位完成设计/实现后，由 Opus 进行深度审查。

触发条件（默认只有两类，不凭感觉扩大）：
1. 第 0.2 步任一硬规则触发（机械判定：`always_claude` 路径、`interface_boundaries` 两端、≥5 文件或 ≥300 行、`model_review_paths`）
2. 用户点名要求深度审查

注：升级制诊断（模型选择策略条件 2）走诊断子代理、只出根因分析，不产生设计审查报告，不算 MODEL_REVIEW。

未触发时按「实现 → 按条件审查模式」走：当前档位自查 + 事实项复核，不预防性 spawn Opus。

工作流：
1. 当前档位完成初稿（设计文档或代码实现）
2. 使用 Agent 工具 spawn Opus 子代理进行审查
3. Opus 返回审查意见（类似 code-review 的 BLOCKER/MAJOR/MINOR）
4. 当前档位根据反馈修订
5. （可选）Opus 二次审查确认

### 第 2 步：输出编排方案

根据分类输出结构化方案：

#### 格式 A：直接执行（HIGH_REASONING）
```
【任务分类】HIGH_REASONING
【判定依据】<触发的具体条件>
【执行策略】Claude Code 直接执行
【下一步】<立即开始执行的第一步>
```

#### 格式 B：委托执行（LOW_COMPLEXITY，且通过「值不值得」判据）
```
【任务分类】LOW_COMPLEXITY
【判定依据】<触发的具体条件，必须说明为什么值得委托>
【执行策略】委托给 CodeBuddy
【委托命令】
```bash
<SKILL_DIR>/bin/delegate.sh \
  --cwd "<仓库根绝对路径>" --prompt-file <prompt 文件> \
  --label <任务名> --allow-edit --classification LOW_COMPLEXITY --trigger <触发规则>
```
【委托后必做】核对脚本打印的文件清单（工作树快照差异，A=新增 M=修改 D=删除）；亲自运行对应测试
【失败时】按退出码处理（见第 4 步），不重试，转回主会话
```

如果任务落在「直接执行」清单里，输出：
```
【任务分类】LOW_COMPLEXITY（直接执行）
【执行策略】主会话直接用 Bash 执行，不委托
```

#### 格式 C：混合编排（HYBRID）
```
【任务分类】HYBRID
【判定依据】<为什么需要混合编排>
【执行策略】分阶段协作

阶段 1: <阶段名> - 当前档位（主会话）
  - <具体任务>
  - 输出：<交付物>

阶段 2: <阶段名> - CodeBuddy
  - <具体任务>
  - 命令：`<SKILL_DIR>/bin/delegate.sh --cwd <仓库根> --prompt-file <f> --label <name> --allow-edit --classification HYBRID --trigger <规则或无>`
  - 委托后：核对脚本打印的文件清单（超过 40 个只显示前 40 个） + 主会话亲自跑测试
  - 输出：<交付物>

阶段 3: <阶段名> - 当前档位（主会话）
  - <具体任务>
  - 输出：<交付物>

【当前执行】开始阶段 1
```

#### 格式 D：多模型审查（MODEL_REVIEW）
```
【任务分类】MODEL_REVIEW
【判定依据】<触发的硬规则条目或用户点名>
【执行策略】当前档位设计 → Opus 审查

阶段 1: 设计/实现 - 当前档位 (当前会话)
  - <具体任务>
  - 输出：<设计文档/代码实现>

阶段 2: 深度审查 - Opus (子代理)
  - 使用 Agent 工具 spawn Opus 子代理
  - 审查维度：<架构合理性/安全性/性能/可维护性>
  - 输出：审查报告（BLOCKER/MAJOR/MINOR/NIT）

阶段 3: 修订 - 当前档位 (当前会话)
  - 根据 Opus 反馈修改
  - 输出：修订后的交付物

阶段 4: （可选）二次审查 - Opus
  - 确认 BLOCKER/MAJOR 已解决

【当前执行】开始阶段 1
```

### 第 2.4 步：设计纪律（试行，仅当任务产出 shape 决策时）

「shape 决策」指数据结构、接口边界、状态归属层面的选择；bugfix、机械改动、纯文档不含 shape 决策，编排方案记「不适用（非设计任务）」——与硬规则 2/4 的「不适用」记法相同，不凭感觉降要求也不凭感觉加码。纪律按任务形态分档：

| 任务形态 | grounding | 双稿 | 模板 | 红旗自查 | 唯一安全事实 |
| --- | --- | --- | --- | --- | --- |
| 分类为 MODEL_REVIEW（任一硬规则或用户点名）且交付物含 shape 决策 | 强制（约束带 file:line） | 强制 ≥2 个结构不同的 sketch | 全模板 | 逐条 | 强制 |
| 含 shape 决策但不属 MODEL_REVIEW | 引用约束即带 file:line | 两问 | 可选 | 逐条 | 建议 |
| 用户点名双稿（不论分类） | 强制 | 强制 | 全模板 | 逐条 | 强制 |
| 不含 shape 决策 | 不适用 | 不适用 | 不适用 | 不适用 | 不适用 |

- **grounding**：设计引用的既有约束（不能破坏的调用方、跨边界 invariant、必须兼容的表示）带 `file:line`，只点名文件不算。设计输入错了，后面的审查全在验证一个虚构前提。
- **双稿（design it twice，借鉴 pstack architect）**：同模型、主会话内产出 ≥2 个 sketch，不 spawn 子代理。两稿各先写一行结构前提（状态归属 / 同步调用 vs 事件 / 单聚合 vs 按实体——至少一个结构轴不同）再展开，先写完的不给第二稿当底稿；按接口深度（简单接口藏复杂实现）对比后合成，决策记入模板 Synthesis decision 节。「同一形状的第二种口味」不算备选。同模型产出非重合结果有 3.3 的 A/B 实测间接支撑；本机制试行，按 3.4 审查记录与「迭代优化」校准。
- **两问**（轻量档）：①调用方视角先行了吗（usage 决定 shape）？②考虑过第二个结构不同的形状吗？
- **红旗自查**：设计完成时按 `<SKILL_DIR>/references/design-red-flags.md` 逐条过，命中即改 shape 再送审——红旗在送审前消掉，比在审查轮次里消掉便宜。
- 模板：`<SKILL_DIR>/references/design-doc-template.md`（全模板档）；给子代理的路径由主会话解析成绝对路径（见第 4 步「路径写法」）。
- 门控复用既有分类词汇，不新造「L2 设计」定义：`always_claude` 是禁止委托轴不是分级轴；设计文档目录未配置进 `model_review_paths` 时按第二行走，不凭路径猜。第 1 步 A.1「架构设计与决策」分类与本步门控相互独立——分类决定谁执行，本步决定设计怎么做。

设计类交付物进入第 3 步时，3.1 只核对门控表已执行，不重复本步。

### 第 2.5 步：设计文档漂移检查（仅当存在设计文档时）

实现前，对设计文档里**用反引号括起来**的路径、函数名、action 名、页面名，各用 `ls` / `git grep -n` 验证一次是否真实存在。跨端 DTO 的字段名（接口返回值、请求参数）同样核对。不存在的列入「漂移清单」，先确认是文档写错还是代码缺失，再动手。不要逐个核对普通散文里的字段名，噪声太大。

试点中三处漂移（页面名、函数名、缺失的读取接口）都是实现到一半才发现，这步成本接近零。

文档引用可达性另有一条机械校验：目标项目已采用 docs-hygiene 的 `check-docs-links.js`（接线为 `npm run check:docs`）时，把它并入本地预检一并跑——死链与契约根越权引用属机械门禁，交付前不应留给人工发现。

### 第 3 步：执行多模型审查

当任务被分类为 MODEL_REVIEW 时，执行以下流程：

#### 3.1 当前档位完成初稿

正常完成设计或实现工作。设计类交付物已按第 2.4 步执行（grounding、双稿门控、模板——按门控表档位），本步只核对不重复：
- 设计文档按门控表档位套用模板（全模板档）或两问（轻量档）
- 代码实现符合基本规范
- 关键决策有清晰说明

#### 3.2 Spawn Opus 审查子代理

**审查对象必须被锚定，不能依赖子代理继承的 cwd。** 试点中第一轮审查的子代理继承了主仓库的 cwd，审了一批完全无关的提交，报告看起来却完全正常。spawn 前，主会话先自己取这四样并写进 prompt：

```bash
git -C <repo> rev-parse --show-toplevel   # 期望仓库根
git -C <repo> rev-parse --short HEAD      # 期望 HEAD
# diff 范围：未提交改动用 `git diff HEAD`；整个分支用 `origin/main...HEAD`
git -C <repo> diff --name-only <范围>      # 期望文件清单
```

```javascript
Agent({
  subagent_type: "design-reviewer",   // 定义见 $HOME/.claude/agents/design-reviewer.md
  model: "opus",
  prompt: `审查对象（以下四项由调用方给出，你必须逐项核对）：
- 期望仓库根：${toplevel}
- 期望 HEAD：${head}
- diff 范围：${range}
- 期望文件清单：${files}

第 0 步（必做）：用 git -C ${toplevel} 和绝对路径执行，不依赖当前 cwd：
  git -C ${toplevel} rev-parse --show-toplevel
  git -C ${toplevel} rev-parse --short HEAD
  git -C ${toplevel} diff --name-only ${range}
把结果写在报告第一行。任何一项与上面不符，立即停止并报告「锚定失败」。
读取项目约束文档时也从 ${toplevel} 下读，不要读主仓库的副本。

审查类型：${reviewKind}（design=设计审查 / code=实现审查，主会话按交付物填写）
${designSection}
审查维度：设计类 = 红旗清单逐条 + 安全 + 数据一致性 + 性能（设计层定论：N+1、同步/异步取舍）+ 项目约束（AGENTS.md/CLAUDE.md 符合性）；实现类 = 安全、数据一致性、性能、可测试性、项目约束。
每个发现只标严重级（BLOCKER/MAJOR/MINOR/NIT）；处置（Act on/Consider/Noted/Dismissed）由主会话在 3.4 记录，审查报告不给处置结论。
按 BLOCKER/MAJOR/MINOR/NIT 分级，并把「有条件通过」的条件分成两栏：阻止提交 / 阻止发布。`
})
```

`${designSection}` 仅设计审查非空，内容固定为：`第 1 步（必做）：Read ${redFlagsAbs}（设计红旗清单，8 条），逐条筛查并在报告中给出每条「命中/未命中」。`；`${redFlagsAbs}` 由主会话解析为绝对路径再传入——子代理不保证继承 cwd，也不展开 `<SKILL_DIR>` 与 `~`，相对路径会让红旗筛查静默跳过。实现类审查传空串并省略红旗维度。

如果 `design-reviewer` 无法加载（报 `Agent type ... not found`），改用 `subagent_type: "general-purpose", model: "opus"`，并在 prompt 里要求先读取 `$HOME/.claude/agents/design-reviewer.md` 作为角色定义。

#### 3.3 处理审查结果

Opus 子代理返回后：
1. **原样转述**审查意见给用户（不要自己复述）
2. **识别 BLOCKER/MAJOR**：这些必须修复。**「已核对一致」清单不作为已验证证据**——同一模型对同一 diff 审查两次，BLOCKER 只重合一部分（2026-12-16 实测：3 个 BLOCKER 重合 1 个、4 个 MAJOR 重合 1 个）。证据核实按对象分工，**叠加不替换**：
   - **审查代理的一致性声明**（diff 层）：对报告声称一致、且命中 `model_review_paths` 的事实项（状态码、错误码映射、幂等键格式、状态机边、锁序），主会话用 `git show`/源码各抽查 1–2 条并记入审查记录（口径不变）
   - **设计文档的唯一安全事实**（设计层，试行）：设计文档按模板第 7 节声明了 load-bearing fact 时，主会话把每个事实沿证据阶梯推到能证伪它的最低一档（说了 → `file:line` → 走查失败路径 → 跑真实脚本/项目 verify → 运行时复现）；被证伪即回设计（连第 2.4 步 scrap 路径），证不了如实写「未证明」。设计完成时推一次，处理审查结果时再推一次——审查意见可能动摇原有事实

   diff 触及契约/状态机/锁且本轮审出 BLOCKER 时，增量复审之外再 spawn 一个**新的** Opus 审查代理对未变更部分全量过一遍——它没有上一轮的上下文，能补上同一代理的盲区。spawn 前主会话先 `env | grep ANTHROPIC_DEFAULT` 把各 Opus 档别名解析成实际映射的模型（解析结果写入审查记录）：存在映射到**不同模型**的别名时换用它，两个审查的发现按「独立（不同模型）」标注；只有同模型别名时用同别名复扫（即现状行为），如实标注「同模型复扫（新上下文）」，**不宣称独立**——同模型复扫的价值来自新上下文补盲区，不来自模型多样性。发现加权：2+ 个审查命中且标注「独立」的权重最高；solo 降权只作用于 MINOR/NIT 的处理优先级，BLOCKER/MAJOR 不因 solo 或「同模型复扫」而降权。第二审查者与本轮复审同轮并行，不另计评审批次的轮次，发现并入本轮清单按 3 轮上限处理
3. **询问用户**：是否要立即修复，还是先看完整报告
4. **执行修订**：根据反馈修改设计/代码
5. **增量复审续聊同一子代理**：BLOCKER/MAJOR 修复后，用 SendMessage 续聊**同一个**审查子代理复审增量（保留其上下文），prompt 附三样——新 HEAD、增量 diff 范围（`上一轮HEAD..新HEAD`）、上一轮问题清单；要求逐条回答「已关闭 / 未关闭 / 新引入」，只对增量做完整扫描，「新引入」按同级问题处理。原代理无法恢复时才 spawn 新代理，并附完整历史清单。复审通过即闭环
6. **有条件通过**：条件必须分两类处理——「阻止提交」类（代码/测试缺陷）修完才能提交；「阻止发布」类（环境/流程条件，如 E2E 未执行、未部署验证）允许提交，但必须在交付说明中如实写明未满足，不得写成通过
7. **审查通过后的合入遵循仓库红线**：`gh pr merge` 直呼默认会被 guard_git_push.py 拦截（设计如此：合入咽喉只留仓库 policy 入口或人工，见守卫段；hook 看不到 cwd、无法判定目标库，fail-closed——仓库 policy 明文声明的豁免形态，如显式 `--repo` 的 squash，除外）——不存在「脚本拒绝了就用同款命令代执行」的旁路。仓库有自动合入脚本的，先跑脚本（exit 0 即已合入）；脚本按仓库策略拒绝（如门禁基建须人工合并的例外）而操作者已明确授权本次合入时，走仓库声明的 policy 入口（裁决者是仓库 policy/脚本自身的授权规则，通常经收尾脚本 `finish_unit.py --policy-cmd` 包裹执行——它是执行器不是裁决者，统一做 merged 校验、补关 issue；policy 命令宜带 `--match-head-commit` 锚定被审 head；拒绝原因与授权来源记入交付说明）；仓库无 policy 入口时停在「审查通过，待人工合入」，请操作者在 PR 页手动合入。不绕过脚本另造合入方式

#### 3.4 审查结论记录

审查记录写到用户目录，**不要写进项目仓库**（避免制造未跟踪文件，保持框架跨项目、不污染项目）：

`$HOME/.claude/orchestrator-reviews/<仓库名>/<日期>-<任务名>.md`

用 Bash 创建（`mkdir -p` + heredoc）。内容：设计摘要、审查代理实际使用的 `model` 别名及其映射到的模型（含别名解析结果与「独立 / 同模型复扫」标注）、BLOCKER/MAJOR/MINOR 清单（每个发现标「谁提出 + 主会话处置分桶」）、主会话对「已核对一致」项的抽查结果与唯一安全事实的证明档位、修订记录、最终结论（通过 / 有条件通过 / 不通过，条件分「阻止提交 / 阻止发布」两栏）。日期取当天实际日期。

处置分桶纪律：分桶由主会话做，不由审查代理做（审查者定严重级，作者定处置）。BLOCKER/MAJOR 只能 Act on——评审批次 3 轮上限触发时如实记「交用户决定」，不得记 Dismissed；Consider/Noted/Dismissed 仅限 MINOR/NIT，Dismissed 附一行理由。

### 第 4 步：委托执行契约

委托统一经 `<SKILL_DIR>/bin/delegate.sh`（`<SKILL_DIR>` 见开头「路径约定」），不要手写 `codebuddy` 命令。它做了这些事：prompt 走 stdin（避开引号与长度限制）、固定注入「委托边界」声明（CodeBuddy 会自动加载项目 AGENTS.md，必须禁止它去执行项目级流程）、默认收窄 `--tools`、超时控制、并追加一行日志到 `$HOME/.claude/orchestrator-log.jsonl`。

**安全边界只来自工具集白名单，不来自提示词**：只读工具 {Read,Grep,Glob}；加 `--allow-edit` 才允许 {Edit,Write}；加 `--unsafe-bash` 才允许 Bash。工具集字符串会被按逗号和空白拆分，每一项必须精确匹配这几个名字之一，其他一律拒绝（包括 `default`、带括号的规则、大小写变体）。Bash 没有沙箱（`--disallowedTools` 实测拦不住 `rm -rf`），所以必须显式放开。「委托边界」声明只是提示词，不保证压得住项目 AGENTS.md。

**改动检测**：委托前后各用临时 index 对整棵工作树做一次 tree 快照，对比得到精确的改动清单（含新建文件、含委托前就已脏的文件）。不要求工作区干净，也不污染真实 index。盲区：.gitignore 忽略的文件看不到。

**退出码**（不要信任 `codebuddy` 自身退出码：模型名错误和轮数耗尽时它返回 0、stdout 为空）：

| 码 | 含义 | 处理 |
|---|---|---|
| 0 | CodeBuddy 正常结束 | **不等于任务完成**，必须做下面的核对 |
| 2 | CodeBuddy 报告 `is_error` | 转回主会话，不重试 |
| 3 | stdout 为空/无法解析（原因在 stderr） | 转回主会话，不重试 |
| 4 | 参数或环境错误 | 修正调用 |
| 5 | 超时 | 转回主会话，如实报告 |
| 6 | 有权限被拒 | 转回主会话。仅兜底：`-p` 模式下不加 `-y` 也不会拒绝工具调用，真正的边界只有工具集白名单 |

**委托前**：同一个 worktree 不要并发委托（工作树快照会互相污染）；本会话首次委托前必须先通过 `--preflight`（见第 -1 步）。

**`--preflight` 的行为**：用最小只读 prompt（`Reply with OK`，工具集 `Read`，超时 90 秒）调一次 codebuddy，只判断「能不能正常返回 result 事件」。退出码 0 = 可用；非 0 时 stderr 会给出 `exit_reason` 与 codebuddy 的 stderr 尾部（含 402 余额不足、401 认证失败、模型名错误等原文）。它同样会追加一行日志（`label: preflight`），所以回顾时能看出 CodeBuddy 在哪些时段不可用。

**退出码 0 之后的必做核对**（缺一不可，任一不符按失败处理，转回主会话，不重试）：
1. 看 `delegate.sh` 在 stderr 打印的文件清单（工作树快照前后差异，含新建文件、含委托前就已脏的文件）。超过 40 个文件时只显示前 40 个并提示总数。范围必须与委托时声明的一致，没有多改、没有漏改
2. 编辑类委托：主会话亲自运行对应测试，不采信 CodeBuddy 的口头汇报
3. 留意脚本 stderr 的 `tree_changed` 与警告：允许编辑却无任何变化，说明任务很可能没做成；HEAD 移动说明它擅自提交了

**外部长时间工具一律设超时**：调用 DevTools 自动化、部署、远程服务等外部工具时必须有超时；超时或被占用就报告「未执行」，不要等待、不要重试。具体的端口探测等项目特定逻辑放到项目自己的 skill 里，不写进本框架。

**路径写法**：Bash 命令里用 `$HOME/.claude/...`；给 Read 工具或子代理 prompt 的路径，由主会话先解析成绝对路径再传（它们不保证展开 `~`）。

**调用方的 Bash 工具超时必须大于 `--timeout` + 10 秒**（脚本默认 `--timeout 300`），或用 `run_in_background: true`；否则宿主先杀掉脚本，会留下没有日志的失败。外部 TERM/INT/HUP 信号会终止 codebuddy 的整个进程组并返回 exit 5。

## 通用性设计

本框架设计为**通用的流程编排框架**，适用于所有软件开发项目，不限于特定技术栈或项目类型。

### 适用场景
- 前端项目（React、Vue、微信小程序等）
- 后端项目（Node.js、Python、Java、Go等）
- 全栈项目
- 基础设施代码（Terraform、Kubernetes等）
- 数据工程项目
- 机器学习项目

### 通用任务分类
框架的任务分类基于**认知复杂度**而非技术栈：
- 需要深度推理 → 默认仍在当前档位做，动 Opus 需满足「模型选择策略」的升级条件；硬规则触发的审查 → Opus
- 需要设计思考 → 当前档位（低档优先，升级需条件）
- 机械性执行 → CodeBuddy（按判据 B 的文件数/行数下限决定是否值得委托；低于下限直接执行）

### 项目特定配置

执行本 skill 前按「第 0 步」查找 `.claude/orchestrator.json`（worktree 根和主仓库根两处），如有则加载作为项目特定规则：

```json
{
  "delegate_min": {
    "files": 3,
    "lines": 100
  },
  "model_review_paths": [
    "**/contracts/**",
    "**/db/migration/**"
  ],
  "interface_boundaries": [
    ["<客户端目录>/**", "<服务端目录>/**"]
  ],
  "always_claude": [
    "**/*migration*",
    "**/*payment*",
    "**/*auth*",
    "**/*security*"
  ],
  "delegate_patterns": [
    "为 <模块> 按模板批量扩写单元测试",
    "批量重命名/codemod（≥3 文件）"
  ],
  "custom_patterns": {
    "integration_test_design": "HIGH_REASONING",
    "unit_test_expansion": "LOW_COMPLEXITY"
  }
}
```

配置字段说明：
- `delegate_min`: 值得委托的**下限**：机械改动涉及的文件数/行数达到才委托，低于则直接做（旧字段 `codebuddy_threshold` 的「≤3 才委托」语义相反，已废弃）
- `model_review_paths`: 仓库工作流分级中最高级（L2）的强制深审路径模式，命中即触发第 0.2 步硬规则 4，必须 MODEL_REVIEW
- `interface_boundaries`: 声明哪些目录构成「接口两端」，供硬规则 2 机械判定；未配置时硬规则 2 记为「不适用（未配置边界）」，不要凭感觉猜
- `always_claude`: 命中即触发硬规则 1 → 必须 MODEL_REVIEW（审查代理 Opus 档）；同时该路径禁止委托 CodeBuddy
- `delegate_patterns`: 值得委托 CodeBuddy 的**任务类型**（不是命令；`npm run test:*` 等一次 tool call 就完成的命令不属于此列，直接执行）。与 `delegate_min` 配合：任务类型匹配且达到文件数/行数下限时才委托
- `custom_patterns`: 项目特定的任务分类覆盖。取值除 `HIGH_REASONING` / `LOW_COMPLEXITY` / `HYBRID` / `MODEL_REVIEW` 外，还可用 `DIRECT_EXEC`（= LOW_COMPLEXITY 且直接执行、不委托）

**注意**：项目配置为可选，不配置时框架仍可正常工作，使用通用的决策规则。

## 成本估算

不要在方案里写「节省 xx%」这类数字，除非有 `$HOME/.claude/orchestrator-log.jsonl` 里的实测记录支撑。已知事实：

- 模型相对单价：Opus > Sonnet >> DeepSeek（具体价格随时间变化，以各自官方定价为准）
- **最大的成本杠杆通常不是委托，而是 Opus 的使用纪律**：一次 Opus 审查/诊断的花费显著高于普通任务（以 `orchestrator-log.jsonl` 实测为准）。硬规则之外的每次 Opus 调用都要能说出触发了哪条升级条件，说不出就不该调
- CodeBuddy 每次调用有固定开销：默认工具集约 25k input token，`--tools` 收窄后约 7k；另有数秒启动延迟
- `codebuddy` 返回的 `total_cost_usd` 实测恒为 0，不能用于统计
- 真正的成本通常不是 DeepSeek 的 token，而是主会话写委托 prompt、读结果、核对 diff 所花的 token，以及委托失败后的返工
- 杂务子代理显式派发 haiku（flash 档）省的是主会话上下文（读文件、长输出不进主上下文），从而降低主会话后续每一轮的缓存与输入开销

## 示例场景

### 示例 1：修复单个文件的 bug
```
用户：修复 user-service.js 里的并发写入问题

【任务分类】HIGH_REASONING
【判定依据】涉及数据一致性保证 + 需要理解项目特定约束
【执行策略】主会话直接执行
【下一步】Read user-service.js，定位写入路径
```

### 示例 2：运行测试套件
```
用户：跑一下所有测试

【任务分类】LOW_COMPLEXITY（直接执行）
【判定依据】一次 tool call 就能完成；委托反而多出进程启动和上下文交接
【执行策略】主会话直接用 Bash 执行，不委托
【命令】npm run test:verify 2>&1 | tail -n 60
【失败时】主会话直接分析失败原因
```

### 示例 3：实现新的批量导入接口
```
用户：为订单模块添加批量导入功能

【任务分类】HYBRID
【判定依据】核心逻辑需设计（去重、验证、事务），但测试可基于模板

阶段 1: 接口设计 - 主会话（当前档位）
  - 设计批量导入的数据流和错误处理策略
  - 实现核心业务逻辑
  - 编写第一个单元测试作为模板
  - 输出：核心代码 + 测试模板

阶段 2: 测试扩展 - CodeBuddy（通过判据：≥3 个文件的模板化扩写）
  - 基于模板生成边界条件测试用例，经 bin/delegate.sh --allow-edit
  - 委托后：核对文件清单 + 主会话亲自跑测试
  - 输出：完整的测试覆盖

阶段 3: 集成验证 - 主会话（当前档位）
  - 设计集成测试的数据断言
  - 执行 code review：若改动 ≥5 文件或 ≥300 行（核心代码加多个测试文件很容易达到），触发硬规则 3，**必须**走 Opus，不得降级

【当前执行】开始阶段 1：接口设计
```

### 示例 4：设计一个跨模块的状态机（MODEL_REVIEW）
```
用户：设计订单状态流转方案

【任务分类】MODEL_REVIEW
【判定依据】设计文档所在路径已配置进 model_review_paths（硬规则 4；设计文档目录需一并配置才会机械命中）；用户点名「设计后交更强模型审查」同样触发
【执行策略】当前档位设计 → Opus 审查 → 当前档位修订

阶段 1: 设计初稿 - 当前档位（主会话）
阶段 2: 深度审查 - Opus（子代理，design-reviewer）
阶段 3: 修订 - 当前档位（主会话）
阶段 4: 复核 - Opus（仅当出现 BLOCKER 时）
```

未命中任何硬规则且未点名时，同一任务按 HYBRID 走：当前档位设计 + 验收清单自查 + 事实项复核，不 spawn Opus。

## 任务完成定义与状态回写（多任务编排）

多任务运行的会话内推进由「多任务账本」强制：`running/done/blocked/parked` 每次变化当场 `$L set`，账本是会话真源。下面四条约束的是仓库侧状态，与账本并行：**仓库侧状态载体由各仓库 AGENTS.md 声明**（可以是编排文档、状态表、设计文档的 `**状态：**` 头、docs 索引等——本框架不规定具体载体），它们是仓库真源，不因会话结束而消失。仓库未声明载体时，文档类默认约定按 docs-hygiene skill（若已安装）执行：设计文档头 `**日期：**`/`**状态：**`、`docs/README.md` 索引登记、`design/` 目录生命周期；未安装则沿用仓库既有惯例，不临时发明。

一个任务「完成」的判据不是文件清单，而是验收清单：

1. **开工前写验收清单**：接口契约项（字段、错误码、拒绝路径）、测试项（单元/集成/E2E）、文档项（设计文档状态、docs 索引登记）。清单放在仓库声明的状态载体里（账本 entry 的 acceptance 同步承载一份），合并前逐条勾选。
2. **范围变化先改计划再写代码**：实现中发现某任务被另一个任务吸收（例如 Task 1 的审查修复顺手完成了 Task 2 的服务端路径），必须在仓库声明的状态载体里**当场**更新，不能等到交接时才发现「已合并但标未开始」。
3. **状态载体随代码同一 PR 提交**：每个任务合并后，仓库声明的状态载体（状态表、设计文档的 `**状态：**` 头、docs 索引的状态列等）在同一 PR 内更新；临时 handoff 只承载会话上下文，不作为项目状态的真源。
4. **每任务一 PR**：并行任务各自基于 `main` 建 worktree 与分支，不维护长期集成分支，不用 cherry-pick 把子分支拼进集成分支——这与各仓库 AGENTS.md「每次改动独立 worktree、经 PR 合并」的要求一致，也避免集成时的冲突解决成本落在主 agent 身上。

## 评审批次控制

审查轮次是最容易被低估的成本来源。规则：

1. **一轮问题一次修完**：审查报告里的 BLOCKER/MAJOR 全部修完再复审，不要修一条审一次。
2. **复审只审增量与关闭情况**：优先用 SendMessage 续聊同一个审查子代理（保留上下文，见 3.3 第 5 条）；复审 prompt 里明确列出上一轮的问题清单，要求子代理逐条确认「已关闭 / 未关闭 / 新引入」，并只对新增改动做完整扫描。
3. **3 轮上限**：同一改动连续 3 轮仍有 BLOCKER/MAJOR 时暂停，把三轮问题清单与修复记录原样交给用户决定（缩小范围、拆 PR、还是接受已知限制），不得继续无限循环。
4. **超大 diff 先拆 PR**：单个 PR 超过约 1500 行或 20 个文件时，先按「可独立通过门禁的切片」拆分，再分别审查；一轮审查吞不下 3000 行的事务与对账代码。

实测记录（2026-11-27/28）：Task 1 的最终整改 PR 含 27 个文件、+3465 行，审查 6 轮。若按「验收清单 + 拆 PR + 一轮一次修完」执行，预计 2–3 轮可收敛。

## 迭代优化

`bin/delegate.sh` 每次调用都会向 `$HOME/.claude/orchestrator-log.jsonl` 追加一行（任务、模型、耗时、轮数、token、退出码与原因、是否改动工作区、stderr 摘要）。用它回答这些问题，而不是凭感觉：
- 哪类任务经常以退出码 2/3/5/6 失败 → 提高该类任务由主会话直接做的概率
- 委托的 token 与耗时是否真的低于直接做 → 校准「≥3 文件 / ≥100 行」阈值
- 哪类任务经 Opus 审查发现 BLOCKER → 加入分档硬规则
- 第 2.4 步的双稿是否产出过结构不同的 shape——每次都收敛到同一形状时，说明同模型双稿在此环境不产生多样性，把双稿收紧到用户点名才触发
- `preflight` 失败率 → 若某时段 preflight 连续失败，说明 CodeBuddy 不可用，应直接走 Claude，不要靠委托失败去发现
- 每条日志现在还带 `codebuddy_version`、`stderr_tail`（错误尾部 2000 字符）与 `out_file`（原始输出保留路径，仅失败时）；排查 exit 3 `no_result_event` 时先看这三项

## 注意事项

1. **安全边界**：涉及生产环境、删除操作、认证/授权逻辑的任务，无论复杂度都留在主会话（是否升级 Opus 按升级条件判定），不委托 CodeBuddy
2. **上下文保持**：委托后需要将 CodeBuddy 的输出完整带回，并按第 4 步核对 diff，避免信息丢失与误信
3. **失败快速回退**：CodeBuddy 失败时立即切回主会话，不要多次重试
4. **用户偏好优先**：如果用户明确指定工具或模型，跳过决策树直接执行
5. **诚实报告**：CodeBuddy 执行失败或未执行时如实说明，不得写成通过
6. **用户说「尽量委托」时的处理**：先 `--preflight`，再只把白名单内的机械任务（模板测试扩写、文档同步、批量重命名、长日志归纳）交给 CodeBuddy；事务/金额/幂等/契约设计/code review/失败诊断一律 Claude。preflight 不过就如实说明并改走 Claude，不要「先委托再返工」
7. **hooks 未安装时的降级**：没有 Stop/SessionStart hook，账本退化为自觉维护——开工、回写、收尾各节点主动跑 `$L status`，并如实告知用户缺少强制推进
