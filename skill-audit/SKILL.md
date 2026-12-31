---
name: skill-audit
description: skills 仓库每日审计（user scope）：增量扫描全部会话 transcript（跨项目）机械抽取信号 + 仓库机械检查，从触发与路由、内容正确性、知识回流、可靠性与权限、效率与成本、价值与防腐六个维度产出改进 findings，去重后自动建 issue（打 skill-audit + auto-fix/needs-human 标签，直接进 auto-issue 修复队列），输出审计报告。定时入口 run-audit.zsh（launchd）。触发：定时审计、用户说「审计 skills」「跑一轮 skill-audit」。
---

# skill-audit：skills 仓库每日审计（会话证据 × 机械检查 → issue）

一轮审计 = 机械预筛（wrapper 已跑完）→ 会话研判（本文件）→ 建单 → 报告。本 skill 只读代码、只建 issue，**不改任何 skill 文件**（修复归 auto-issue，自改审计者 = 自利冲突）。

## 输入（wrapper 产出，先机械验证可读性再继续——读不到就终止本轮并在报告说明，不得凭记忆编）

- `sessions-digest.json`：窗口内全部项目的会话信号（mtime 增量；字段：cwd/title/用户短消息/模型与 token/Skill 与子代理调用/工具报错/权限拒绝/中断/hook 故障）；各会话的 `subagent_models` 按 agentType 聚合子代理请求档位 vs 实际执行档位（`tokens` 含子代理用量，项目级 `models` 保持主会话口径）；顶层 `unparsed_sessions/unparsed_bytes/unparsed_files` 计零信号文件（有行过窗口门控但无 user/assistant 信号——未被解析的格式，审计据此发现覆盖缺口），不计入项目 `n_sessions`/`bytes`；
- `skills-check.json`：仓库机械检查（frontmatter、引用存在性、安装漂移、脚本可运行、description 重叠对）。

digest 是 transcript 的**有损投影**：用户话语按长度排序保 12 条、报错样本保 2 条、超预算丢最旧会话（`dropped_oldest_for_budget` 计数在案）。研判时引用证据写「会话号 + 计数 + 概述」，需要原文时只在报告里注明「digest 不够，下轮考虑收紧抽取」，**不回头读 transcript**（--add-dir 没放行，也不该放行）。

## 六个审计维度（判据 ↔ 证据源）

| # | 维度 | 判据 | 证据源 |
|---|------|------|--------|
| D1 | 触发与路由 | 漏触发（用户意图明显命中某 skill 的 description 却没调用）、误触发、description 触发边界重叠/含糊（用户实际口语 vs description 触发词） | digest 的 title/用户话语/Skill 调用序列；checks 的 overlap_pairs |
| D2 | 内容正确性 | SKILL.md 写的与脚本/hook 实际行为不符；内部章节矛盾；跨 skill 口径冲突（如 task-orchestrator ↔ auto-issue 缝合处）；过时引用（已改名路径/旧约定残留）；引用路径不存在、脚本跑不起来 | 仓库实读（SKILL.md + scripts 对照）；checks 的 missing_refs / script_problems / frontmatter_error |
| D3 | 知识回流 | **会话教训未沉淀**：用户在会话里纠正了 agent（短而具体的否定/纠正类话语），但被纠正的 skill 里找不到对应规则——同样的错下次还会犯。逐条核对纠正话语 ↔ 相关 skill 现文，确认「没写进去」才算命中 | digest 的 user_texts（短消息 = 纠正候选）+ 仓库实读 |
| D4 | 可靠性与权限 | 权限拒绝聚类（headless allowlist 缺口：被拒命令若属批处理必需，说明 allowlist 该补）；失败循环（同错连试 ≥3 次无止损——skill 缺止损/诊断指引）；hook 非零退出；仓库↔安装副本漂移（repo-first 约定被违反） | digest 的 permission_denials / denial_samples（被拒命令形态：tool + input 头部，等价写法沉淀的输入）/ error_samples / interrupts / hook_failures；checks 的 drift |
| D5 | 效率与成本 | 档位错配（重档模型干轻档活、失败循环烧 token）；重复命令序列未脚本化（≥3 会话出现近似多步序列 → 该固化成 script）；SKILL.md 常驻体积可压缩、该下沉 lazy-load 的参考内容 | digest 的 models/tokens/tool_uses/error_samples/subagent_models（子代理请求档位 vs 实际执行档位）；仓库实读 |
| D6 | 价值与防腐 | 长期零触发 skill（窗口内 0 调用且历史低频 → deprecate 候选，**只报告不建单**——deprecate 是产品决策）；「装了但仓库没有」的 skills 清单（提醒归属）；敏感信息泄漏面（digest/issue 是否可能带出其他项目内容——发现抽取器缺口建单修 collect_sessions.py） | digest 调用统计；checks 的 install_only_skills |

优先级：D2 > D3 > D1 > D4 > D5（正确性与知识回流直接造成重犯；D6 多数只进报告）。窗口内 finding 太多时按优先级取前 `AUDIT_MAX_ISSUES`（默认 3）个建单，其余全进报告「未建单清单」（含理由），下轮窗口滚动会自然再覆盖。

## 建单规则

1. **去重**：`gh issue list --state open --limit 200 --json number,title,body,labels` 全量对照；同一根因已 open → 不建单，finding 归入报告「已覆盖」。近 30 天 closed 里同根因**复发** → reopen 原 issue 评论复发证据，不新建。
2. **上限**：本轮新建 ≤ `AUDIT_MAX_ISSUES`。
3. **标签**：`skill-audit` + 分诊对齐 auto-issue 体系——机械可修（改文案/补规则/修引用/脚本小修）打 `auto-fix` + `lvl:L0|L1`；治理面 finding（增补 auto-issue/task-orchestrator/skill-audit/no-comments 的规则或脚本行为，**非删除语义**）打 `auto-fix` + `lvl:L2`（修复批过 Opus 审查门自动处理，2026-12-29 操作者改定：治理文件不再一律 needs-human）；打 `needs-human` 的是：需新产品/设计决策、ops、跨库、deprecate、以及**删除治理语义**类（删规则/删守卫/放宽裁决）。`dom:<skill 名>` 按涉及 skill 打（跨多个取主责者；仓库级用 `dom:仓库通用`）。标签不存在先 `gh label create <名> --force --color <色> --description <述>`（幂等单命令——`--force` 对已存在标签仅更新颜色/描述，无破坏、无竞态，不要「先判断不存在再创建」二段式；auto-fix 绿 / needs-human 橙红 / skill-audit 蓝 / gate-infra 紫）。
4. **body 模板**（四个小节，缺一不可）：

   ```markdown
   ## 维度
   <D1-D6 之一 + 一句话定性>
   ## 证据
   <digest/检查 JSON 的具体字段引用：会话数、计数、文件:行号。**只写归纳信号，不得粘贴其他项目的代码/用户内容/内部信息原文**——issue 会进 GitHub>
   ## 建议
   <具体可执行：改哪个文件哪个章节、预期行为变化>
   ## 影响面
   <涉及 skill 与触发面；修复预估 L0/L1；是否碰治理语义>
   ```

5. 标题格式：`[audit] <skill>: <一句话问题>`（仓库级 finding 用 `[audit] repo: ...`）。

## 报告

落 `<WORKSPACES>/<日期>-skill-audit.md`（wrapper 挪回 `~/.claude/orchestrator-reviews/<repo>/`，与 auto-issue 批报告同目录不同名）：窗口与数据量（扫了多少文件/会话、丢了多少）、六维度 findings 全量（含未建单清单与理由）、建单清单（issue 号 + 标签）、下轮建议（含抽取器改进观察）。digest/checks 里可机械复得的状态不抄进报告。

## 红线

- 本 skill 不修改任何 skill 文件、不 push、不建 PR（修复链路归 auto-issue）；
- issue 与报告**零原文泄漏**：其他项目的代码、密钥形态文本、用户内容一律只写归纳概述；
- skills 仓库外的 skill（如 lark-* 这类非本仓库管理的安装项）只进报告清单，不建单（无处修）；
- 读不到 digest/checks → 本轮直接结束（fail-closed），同 auto-issue 的配置可读性前置；
- deprecate 类判断永不自动执行（D6 只报告）。

## 配置与定时

- 机器配置：`~/.claude/skill-audit/config.zsh`（变量见 run-audit.zsh 头注释；REPO_PATH 必填）；
- 定时：launchd 每日一槽（本机 `com.skill-audit.qiang-tools-skills.plist`，凌晨档，错开 auto-issue 的槽位）；
- 手动：`zsh ~/.claude/skills/skill-audit/run-audit.zsh`（`--dry-run` 只验前置）；
- 新机器接入见同目录 `ONBOARDING.md`。
