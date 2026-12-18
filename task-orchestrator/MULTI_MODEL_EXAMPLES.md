# 多模型编排使用示例

> 以下为历史会话记录（当时主会话为 Sonnet 档）；触发与升级的现行策略以 SKILL.md「模型选择策略」与本文件「何时触发 Opus」节为准。

## 场景：实现合同退款功能

### 完整工作流

```
用户：实现合同退款功能

↓

【任务分类】MODEL_REVIEW
【判定依据】涉及支付逻辑 + 数据一致性 + 需要幂等性保证
【执行策略】Sonnet 设计 → Opus 审查 → Sonnet 修订 → Sonnet 实现 → Opus Code Review

阶段 1: 设计 - Sonnet (你当前的会话)
阶段 2: 设计审查 - Opus (子代理)
阶段 3: 修订 - Sonnet (你当前的会话)
阶段 4: 实现 - Sonnet
阶段 5: 代码审查 - Opus (子代理)
```

### 阶段 1：Sonnet 设计（5 分钟）

我（Sonnet）完成设计文档：

```markdown
# 合同退款功能设计

## 背景
学生退课后需要退还已支付的学费...

## 技术方案

### API 设计
POST /contract-refund
- 输入：contractId, refundAmount, reason, idempotencyKey
- 输出：{ ok: true, refundId }

### 数据模型
Contract 集合新增字段：
- refundedAmount: Number
- refundStatus: 'none' | 'partial' | 'full'

新增 ContractRefund 集合：
- refundId, contractId, amount, reason, status, createdAt
- 唯一索引：idempotencyKey

### 核心流程
1. 验证：合同存在、金额合法、幂等性检查
2. 事务写入：创建退款记录 + 更新合同状态
3. 回滚机制：任一步骤失败全部回滚

### 风险控制
- 幂等性：idempotencyKey 唯一索引 + DUP_KEY_CODES 处理
- 并发：使用事务保证原子性
- 金额精度：Math.round(amount * 100) / 100
```

### 阶段 2：Opus 审查（3 分钟）

我（Sonnet）调用：

```javascript
const repoRoot = await Bash({command: "git rev-parse --show-toplevel"});
const currentBranch = await Bash({command: "git branch --show-current"});
const baseCommit = await Bash({command: "git merge-base HEAD origin/main"});
const designDoc = await Read({file_path: `${repoRoot}/docs/design/contract-refund.md`});

Agent({
  subagent_type: "design-reviewer",
  model: "opus",
  prompt: `锚定（必须在回复开头确认）：
  仓库：${repoRoot}
  分支：${currentBranch}
  基线：${baseCommit}
  工作目录：${process.cwd()}

设计文档：
${designDoc}

你是架构审查专家。请审查合同退款的设计方案，重点关注：
  1. 是否符合 write-path invariants (docs/runbooks/2026-10-16-write-path-false-success-audit.md)
  2. 幂等性保证是否完整
  3. 事务边界是否正确
  4. 金额精度处理 (paidamount-floating-point-bug memory)
  5. 错误处理和回滚逻辑
  
  按 BLOCKER/MAJOR/MINOR/NIT 分级反馈。`
})
```

Opus 返回：

```markdown
# 设计审查报告

## BLOCKER 🚫

1. **退款记录状态机缺失**
   - 问题：ContractRefund 只有 status 字段，没定义状态流转
   - 风险：无法区分"退款中"和"已完成"，影响幂等性判断
   - 建议：定义状态：pending → processing → completed/failed

2. **缺少退款总额校验**
   - 问题：没有检查 refundedAmount + refundAmount <= paidAmount
   - 风险：可能退款超过已付金额
   - 建议：在验证步骤添加金额校验

## MAJOR ⚠️

1. **事务实现细节不明确**
   - 问题：说"使用事务"但没说是 Cloudbase 的哪种事务
   - 建议：明确是 runTransaction 还是其他机制

## 审查结论
❌ 不通过：有 2 个 BLOCKER，必须修复
```

### 阶段 3：Sonnet 修订（2 分钟）

我（Sonnet）根据 Opus 反馈修改设计：

```markdown
## 修订内容

1. ContractRefund 状态机：
   - pending: 初始创建
   - processing: 退款处理中
   - completed: 退款完成
   - failed: 退款失败

2. 金额校验逻辑：
   const totalRefunded = contract.refundedAmount || 0;
   if (totalRefunded + refundAmount > contract.paidAmount) {
     throw new Error('REFUND_AMOUNT_EXCEEDS_PAID');
   }

3. 事务实现：
   使用 db.runTransaction() 包裹：
   - 创建 ContractRefund 记录（status: pending）
   - 更新 Contract.refundedAmount
   - 更新 ContractRefund.status 为 completed
```

### 阶段 4：Sonnet 实现（10 分钟）

我（Sonnet）实现代码 + 测试...

### 阶段 5：Opus Code Review（5 分钟）

调用 code-review skill（内部会 spawn Opus）...


---

**对比全用 Sonnet**（没有设计审查）：
- 风险：可能遗漏 BLOCKER，上线后发现问题代价更高
- 权衡：省下审查步骤，但可能导致生产事故

**对比全用 Opus**：
- 优势：每个阶段都有最高质量保证
- 权衡：机械实现阶段用 Opus 性价比低


## 何时触发 Opus？（升级制，现行策略以 SKILL.md「模型选择策略」为准）

### 触发只来自三个升级条件

1. **分档硬规则触发**（SKILL.md「第 0.2 步」）：命中 `always_claude` 路径、命中 `interface_boundaries` 的两端同改、改动 ≥5 文件或 ≥300 行、命中 `model_review_paths`——任一条即必须走 Opus 审查，不得降级。旧的 `auto_review_threshold` / `complexity_score` / 按任务类别字符串（`review_triggers`）打分的方案没有机械判定依据，已废弃——该固化的场景请配置到 `always_claude` / `model_review_paths` 的路径模式里，由硬规则机械命中
2. **同一问题连续 2 轮修复失败**：spawn 一个 Opus 诊断子代理拿根因，修复与验证回到当前档位
3. **用户点名**：用户明确说「用 Opus 审查一下这个设计」「这个方案让 Opus 看看」「需要深度 review」

「感觉这个设计比较复杂」不是触发条件；不预防性 spawn，也不在交付说明之外推销加审——未覆盖的风险点在交付说明如实列出，由用户决定是否点名加审（用户点名即升级条件 3）。未命中条件时按「实现 → 按条件审查模式」自查 + 复核事实项。

## 成本说明

不要在方案里写固定的「节省 xx%」。Opus 单价高于低档模型，全程低档最便宜但质量风险自负，升级制的意义就是把 Opus 花在硬规则强制的审查上。具体数字取决于任务规模与当时的官方定价。审查的价值主要在质量：试点中 Opus 抓到了一个所有单元测试都漏掉的必现 BLOCKER（客户端按错误字段名解析服务端返回，设置页静默回滚）。

## 实践建议

### ✅ 应通过项目配置固化为硬规则的场景

以下场景不要临场判断，写进 `.claude/orchestrator.json` 的 `always_claude` / `model_review_paths` 路径模式，让第 0.2 步硬规则机械命中：

1. **涉及资金**：支付、退款、账务
2. **数据一致性关键**：事务、幂等性、并发控制
3. **安全敏感**：认证、授权、权限控制
4. **架构契约**：模块边界、接口契约、状态机
5. **大规模重构**：影响多个模块的重构

### ❌ 不需要 Opus 的场景

1. **简单 CRUD**：标准的增删改查
2. **UI 调整**：样式修改、文案更新
3. **Bug 修复**：局部性小问题
4. **测试补充**：基于现有模式的测试扩展
5. **文档更新**：非技术决策的文档修改

### 💡 日常策略

- **常规开发**：当前档位直接做，按验收清单自查 + 事实项复核
- **审查节奏**：不按时间表集中审查（旧的「每周 Review」已废弃）；每次改动由硬规则机械判定是否升 Opus
- **修不掉的失败**：连续 2 轮修复失败再升级 Opus 诊断，不预防性升级

## 审查记录管理

每次 Opus 审查后，记录写到用户目录（不写进项目仓库，避免产生未跟踪文件）：

```bash
~/.claude/orchestrator-reviews/<仓库名>/
├── <日期>-contract-refund.md
├── <日期>-payment-idempotency.md
└── <日期>-auth-refactoring.md
```

记录内容：
- 设计摘要
- Opus 审查意见
- 修订记录
- 最终结论

**作用**：
1. 团队知识沉淀
2. 后续维护参考
3. 新人学习材料
4. 复盘改进依据
