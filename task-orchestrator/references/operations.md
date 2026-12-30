# 运营参考：通用性设计 / 成本估算 / 迭代优化

> 来源：自 `task-orchestrator/SKILL.md` 三章原文搬移（2026-12-31，#38），行为语义不变。何时读：新建或审阅项目配置、写成本表述、或按 `orchestrator-log.jsonl` 实测校准框架参数时。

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

## 迭代优化

`bin/delegate.sh` 每次调用都会向 `$HOME/.claude/orchestrator-log.jsonl` 追加一行（任务、模型、耗时、轮数、token、退出码与原因、是否改动工作区、stderr 摘要）。用它回答这些问题，而不是凭感觉：
- 哪类任务经常以退出码 2/3/5/6 失败 → 提高该类任务由主会话直接做的概率
- 委托的 token 与耗时是否真的低于直接做 → 校准「≥3 文件 / ≥100 行」阈值
- 哪类任务经 Opus 审查发现 BLOCKER → 加入分档硬规则
- 第 2.4 步的双稿是否产出过结构不同的 shape——每次都收敛到同一形状时，说明同模型双稿在此环境不产生多样性，把双稿收紧到用户点名才触发
- `preflight` 失败率 → 若某时段 preflight 连续失败，说明 CodeBuddy 不可用，应直接走 Claude，不要靠委托失败去发现
- 每条日志现在还带 `codebuddy_version`、`stderr_tail`（错误尾部 2000 字符）与 `out_file`（原始输出保留路径，仅失败时）；排查 exit 3 `no_result_event` 时先看这三项
