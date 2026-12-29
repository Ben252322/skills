# 任务编排框架使用指南

本框架是一个**通用的 AI 辅助开发流程编排系统**，适用于任何软件开发项目。

## 核心理念

通过智能任务分类和多模型协作，在**成本**、**速度**和**质量**之间找到最佳平衡。成本姿态是**低档优先，升级需要条件**：

- **Flash 档（默认主力）** → 一切非硬规则任务默认由当前档位直接执行；映射为轻量模型的别名承接显式派发的简单任务
- **Claude Sonnet** (平衡性能) → 日常开发、设计实现
- **CodeBuddy/DeepSeek** (高效执行) → 批量机械任务（测试命令本身直接执行，不委托）
- **Claude Opus** (深度推理) → 仅三个入口：分档硬规则触发的深度审查、连续 2 轮修不掉的诊断升级、用户点名

## 快速开始

### 1. 在对话中使用

当你收到任务请求时，只需说：

```
使用任务编排框架分析这个任务
```

或者使用 slash command：

```
/task-orchestrator
```

框架会自动分析任务，告诉你应该用 Claude Code 还是 CodeBuddy，并给出具体的执行方案。

### 2. 为项目配置自定义规则（可选）

框架开箱即用，但你可以为特定项目添加自定义规则：

```bash
mkdir -p .claude
cp <SKILL_DIR>/orchestrator.example.json .claude/orchestrator.json
# <SKILL_DIR> 为本 skill 的安装目录（如 ~/.claude/skills/task-orchestrator）
```

然后根据项目需求编辑配置文件。

**注意**：不配置也能正常工作，框架会使用通用决策规则。

### 3. 多任务运行：账本 + hooks（可选）

请求捆绑多个任务时（"把这些都做完"、"按计划全部实现"），框架先建 ledger 账本再开工：任务带验收标准和验证命令，状态落盘 `~/.claude/runs/<session-id>/ledger.json`。装上 hooks（见 `INSTALL.md`）后：Stop hook 拦住提前收工并点名待派任务，SessionStart hook 在 compaction 后自动把账本注回上下文。不装 hooks 账本仍可用，只是没有强制推进与自动恢复。

## 决策逻辑

### 当前档位适合的任务（日常开发）

- ✅ 架构设计初稿与技术调研
- ✅ 业务逻辑实现（状态机、事务、幂等性）
- ✅ 测试策略设计与实现
- ✅ 代码重构与优化
- ✅ 错误诊断和修复
- ✅ 跨文件重构

### Opus 的介入条件（升级制，不是默认选项）

一次 Opus 审查/诊断的花费显著高于普通任务（以 `orchestrator-log.jsonl` 实测为准），所以只在满足以下任一条件时升级：

- ✅ 分档硬规则触发（第 0.2 步：`always_claude` 路径、`interface_boundaries` 两端、≥5 文件或 ≥300 行、`model_review_paths`）→ 必须 MODEL_REVIEW，审查代理固定 Opus 档
- ✅ 同一问题连续 2 轮修复失败 → spawn 一个 Opus 诊断子代理拿根因，修复与验证回到当前档位
- ✅ 用户点名要求 Opus
- ❌ 不满足以上条件时「感觉任务复杂」→ 不升级，按验收清单自查 + 抽查纪律保证质量

### CodeBuddy (DeepSeek V4.1 Flash) 适合的任务（批量机械执行）

委托有固定代价（起进程、加载工具定义、主会话写 prompt 与核对结果），所以**只有批量机械工作才值得委托**。主会话本身已是 flash 档时，委托省的主要是主会话上下文而非单价——判据照常执行：

- ✅ 按已有模板批量扩写测试（≥3 个文件）
- ✅ 批量重命名 / codemod / 格式迁移（≥3 个文件）
- ✅ 读 ≥5 个文件后按固定格式归纳，或归纳超长日志
- ❌ **不要委托**：`npm run test:*` / `lint` / `build` / `git status` / 读单个文件 —— 一次 tool call 就完成，直接执行（输出太长就 `| tail -n 40`）

委托统一经 `bin/delegate.sh`，退出码 0 之后必须核对脚本打印的文件清单并亲自跑测试。详见 SKILL.md「第 4 步」。

### 混合编排（复杂任务拆解）

典型模式：**当前档位设计实现 → CodeBuddy 执行机械部分 → 按硬规则决定是否 Opus 审查**

示例：
- 实现新功能 = 设计实现（当前档位）+ 生成样板（CodeBuddy）+ 审查（硬规则触发时 Opus）
- 修复失败测试 = 运行 + 分析 + 重跑（当前档位直接执行，无需委托；连续 2 轮修不掉才升级 Opus 诊断）
- 重构代码 = 规划（当前档位）+ 机械替换（CodeBuddy）+ 验证（当前档位）

此外，杂务子代理（信息归纳、文档同步、简单单文件修改）显式 `model: "haiku"` 派发（前提：haiku 别名实际映射为轻量模型，否则留在主会话自己做，见 SKILL.md「档位名是能力档」），把读文件与长输出挪出主会话上下文。

## 配置详解

### `always_claude`：强制使用 Claude Code

用 glob 模式匹配文件路径，这些路径的任务总是用 Claude Code：

```json
"always_claude": [
  "**/*write-path*",      // 涉及写入路径的代码
  "**/*payment*",         // 支付相关
  "**/*auth*",            // 认证相关
  "**/*security*"         // 安全相关
]
```

### `delegate_patterns`：值得委托的任务类型

声明哪些**任务类型**值得委托给 CodeBuddy。注意这里写的是任务类型，不是命令：`npm run test:*` 等一次 tool call 就完成的命令不属于委托范围，直接执行。

```json
"delegate_patterns": [
  "为 <模块> 按模板批量扩写单元测试",
  "批量重命名/codemod（≥3 文件）"
]
```

> 旧版本的 `always_codebuddy` 字段已废弃：它把测试命令派给 CodeBuddy，反而比直接执行更贵。配置与框架判据冲突时以判据为准。

### `custom_patterns`：任务类型分类

定义项目特定的任务分类：

```json
"custom_patterns": {
  "integration_test_design": "HIGH_REASONING",     // 集成测试设计 → Claude
  "integration_test_execution": "LOW_COMPLEXITY",  // 集成测试执行 → 直接执行
  "unit_test_expansion": "LOW_COMPLEXITY",         // 批量单测扩展 → 满足阈值时委托
  "code_review": "HIGH_REASONING"                  // Code review → Claude
}
```

### `workflow_templates`：工作流模板

定义常见任务的多阶段编排：

```json
"workflow_templates": {
  "new_feature": [
    {"stage": "design", "tool": "Claude Code", "task": "设计 API"},
    {"stage": "implement", "tool": "Claude Code", "task": "实现核心逻辑"},
    {"stage": "test_expand", "tool": "CodeBuddy", "task": "扩展测试"},
    {"stage": "verify", "tool": "主会话", "task": "直接运行测试"},
    {"stage": "review", "tool": "主会话", "task": "Code review（命中硬规则时 spawn Opus）"}
  ]
}
```

## 实际案例

### 案例 1：用户说"跑一下测试"

**框架分析**：
```
【任务分类】LOW_COMPLEXITY（直接执行）
【判定依据】一次 tool call 就能完成；委托反而多出进程启动和上下文交接
【执行策略】主会话直接用 Bash 执行，不委托
【命令】npm run test:verify 2>&1 | tail -n 60
```

**你的行动**：直接运行，失败时直接分析

### 案例 2：用户说"实现支付退款功能"

**输入**：
```
用户：实现支付退款功能
```

**框架分析**：
```
【任务分类】MODEL_REVIEW
【判定依据】命中 always_claude 规则（硬规则 1，强制深审不得降级）+ 需要事务和幂等性保证
【执行策略】主会话实现 → Opus 审查（硬规则 1 强制）

阶段 1: 实现 - 主会话
1. 读取现有支付相关代码
2. 设计退款接口和数据模型
3. 实现退款业务逻辑
4. 编写集成测试

阶段 2: 深度审查 - Opus（design-reviewer，按 SKILL.md 3.2 锚定四项）
```

**你的行动**：先在主会话实现（不委托），完成后 spawn Opus 审查，按反馈修订

### 案例 3：用户说"为用户模块添加批量导入"

**输入**：
```
用户：为用户模块添加批量导入功能
```

**框架分析**：
```
【任务分类】HYBRID
【判定依据】核心逻辑需设计，但测试可基于模板

阶段 1: 接口设计 - Claude Code
  - 设计批量导入的 API 和错误处理
  - 实现核心业务逻辑
  - 编写第一个单元测试作为模板

阶段 2: 测试扩展 - CodeBuddy（通过「值得委托」判据：≥3 个文件的模板化扩写）
  - 经 bin/delegate.sh --allow-edit 基于模板生成边界条件测试用例
  - 委托后：核对文件清单 + 主会话亲自跑测试
  
阶段 3: 验证 - 主会话
  - 直接运行 npm run test:verify

阶段 4: Code Review - 主会话（改动 ≥5 文件或 ≥300 行时命中硬规则 3，spawn Opus）
  - 执行 code-review skill

【当前执行】开始阶段 1
```

**你的行动**：
1. 执行阶段 1（Claude Code）
2. 阶段 2 通过 `bin/delegate.sh` 委托 CodeBuddy，退出码 0 后核对脚本打印的文件清单并亲自跑测试
3. 之后执行阶段 3、4

## 成本说明

不要凭估算宣称「节省 xx%」。已知事实：

- 模型相对单价 Opus > Sonnet >> DeepSeek，具体价格以官方定价为准
- **最大的成本杠杆通常不是委托，而是 Opus 的使用纪律**：硬规则之外的每次 Opus 调用都要能说出触发了哪条升级条件
- CodeBuddy 每次调用有固定开销：默认工具集约 25k input token，`--tools` 收窄后约 7k，另有数秒启动延迟
- `codebuddy` 返回的 `total_cost_usd` 实测恒为 0，不能用于统计
- 真正的成本往往是主会话写委托 prompt、读结果、核对 diff 的 token，以及失败后的返工
- 杂务子代理显式派发 haiku（flash 档）省的是主会话上下文，降低主会话后续每一轮的输入开销

要回答「到底省没省」，用 `$HOME/.claude/orchestrator-log.jsonl` 里的实测记录。

## 最佳实践

### 1. 不要过度委托

❌ **错误**：将复杂任务强行委托给 CodeBuddy
```
用户：修复支付流程的竞态条件
你：这个可以交给 CodeBuddy...（错！需要深度分析）
```

✅ **正确**：识别任务需要推理
```
用户：修复支付流程的竞态条件
你：这涉及并发控制和数据一致性，需要 Claude Code 来分析...
```

### 2. 充分利用混合编排

✅ **正确**：拆解任务
```
新功能 = 设计实现（当前档位）+ 样板生成（CodeBuddy）+ 审查（硬规则触发时 Opus）
```

### 3. 快速失败回退

如果 CodeBuddy 执行失败（如生成的代码不符合预期），立即切换到 Claude Code，不要多次重试。

### 4. 保持上下文

委托给 CodeBuddy 后，把它的 result 文本完整带回，并先核对再采信：
```
CodeBuddy 汇报：<result>
脚本打印的文件清单：<实际改动>
（二者一致，我已亲自运行测试：…）
```

### 5. 方案设计质量纪律（试行）

设计类任务在送审前自查三样（门控分档见 SKILL.md 第 2.4 步）：

- **红旗筛查**：8 条设计红旗（浅模块、信息泄漏、时间分解、双写状态……）逐条过，命中即改 shape
- **双候选**：MODEL_REVIEW 且含 shape 决策的设计至少产 2 个结构不同的 sketch 再合成，不把第一个「显然」的形状锁死
- **唯一安全事实**：找到方案安全依赖的 1–2 个事实，证明到能证伪它的最低一档；证不了就写「未证明」

## 委托日志

`bin/delegate.sh` 每次调用自动向 `$HOME/.claude/orchestrator-log.jsonl` 追加一行，字段包括：任务标签、模型、耗时、轮数、token、退出码与原因、是否改动工作区、stderr 摘要。回顾周期里用它校准委托阈值和分档规则，而不是凭感觉。

## 进阶：自定义决策规则

如果你想调整决策逻辑，可以修改 `SKILL.md` 中的决策树，或者在项目配置中添加更多规则。

## 故障排查

### Q: 框架总是建议用 Claude Code？
A: 检查项目配置中的 `always_claude` 规则，可能匹配范围过宽

### Q: CodeBuddy 经常失败？
A: 看 `$HOME/.claude/orchestrator-log.jsonl` 里的 `exit_reason`。常见：模型名错误或轮数耗尽（exit 3，原因在 stderr）、超时（exit 5）、权限被拒（exit 6）。也可提高 `delegate_min`，让更少的小任务被委托

### Q: 成本没有明显降低？
A: 检查任务分布，如果大部分任务确实需要推理，这是正常的

## 反馈与改进

欢迎根据实际使用情况调整规则。建议每周回顾一次委托统计，优化决策模型。
