---
name: auto-issue
description: GitHub issue 自动分诊与批量修复批处理（user scope，跨仓库通用）：给未分诊 open issue 打 auto-fix/needs-human 标签（needs-human 附转人工理由评论），按分层取批自动修复（同模块 issue 聚类成修复单元，批内严格串行：task_workspace worktree → 设计依据定位 → 实现+测试 → PR → 按仓库合入策略收尾 → 关 issue），输出批次报告。仓库差异由 ~/.claude/auto-issue/repos/<slug>.zsh 配置与同名 .md 附录驱动。触发：定时批处理、用户说「跑一批 issue」「分诊 issue」「auto-issue」。
---

# auto-issue：issue 自动分诊与批量修复（跨仓库）

人工只在两个位置兜底：批次报告审阅、未被「needs-human 复裁决」覆盖的 `needs-human` 项处理——有互斥候选且仓库文本可推导唯一答案的简单裁决，由 opus 在分诊内直通入队（见阶段 1），不逐个问人。其余全自动。
定时入口为同目录 `run-batch.zsh <slug>`（launchd 调用，也可手动执行）。

## 目标仓库解析（本 skill 是通用骨架，具体行为四来源叠加）

1. 本文件：流程骨架与通用判据；
2. `~/.claude/auto-issue/repos/<slug>.zsh`：机器配置（sourced by wrapper，变量见 wrapper 头注释）；
3. 同目录 `<slug>.md`：仓库流水线附录（存在则必读，含 PR body 机械要求、合入策略细节、子模块规则等）；
4. 目标仓库自身的 `AGENTS.md` / `CLAUDE.md`：分级定义、测试与评审要求、红线——判断类规则一律以仓库文档为准。

无配置文件的仓库不参与定时批处理；用户手动要求对无配置仓库跑批时，走保守模式：只做阶段 1 分诊，除纯文档/文案（L0）外一律 needs-human，阶段 2 不执行，除非用户明确要求修复。

## 前置检查（不满足则本轮直接结束，在报告/日志里说明）

- wrapper（`run-batch.zsh`）已机械校验：`REQUIRED_BINS` 二进制在 PATH（launchd 下由 wrapper 注入 homebrew/maven 等）、PID 互斥锁（锁按 slug 隔离）；**主 checkout 状态无关**（2026-12-27 起不再校验 branch/clean）：worktree 一律基于 `origin/<DEFAULT_BRANCH>`，批次不在主树做任何写操作，其他会话占用主树不阻塞轮次；
- **空轮短路（wrapper 级，2026-12-30 起）**：全部前置检查后、launcher 调用前，wrapper 探测 open issue 可处理性（带 `auto-fix` 或未分诊 = actionable；needs-human 池不算——转人工等待中），actionable=0 打 `empty-round` 日志行后 exit 0 不起 LLM、不写报告、不动 latest-issue-batch.md（该轮恢复检查/孤儿 worktree 清理随之跳过，残留等下一个非空轮；探测 fail-open，gh 失败照常起轮次）。headless 会话视角：被短路的轮次根本不会唤起会话，日志有 empty-round 标记；
- **可读性前置（fail-closed 下必须先验）**：实际 Read 目标仓库的配置 `~/.claude/auto-issue/repos/<slug>.zsh` 与附录 `<slug>.md`（存在时）；被权限拒绝说明目录未进 `EXTRA_DIRS`/allow，静默跳过 = 仓库专属规则整体丢失、会话凭记忆编造规则继续跑——此时本轮直接结束并在报告说明，不得凭记忆补写规则继续跑；
- agent 侧仍须确认：`gh auth status` 可用；仓库级外部依赖（数据库、字体、镜像源变量等）按仓库文档自检，不满足则本轮结束并说明；
- headless 会话权限是 allowlist fail-closed：未 allow 的工具调用会直接失败。复合命令逐段校验（deny 对每段生效）：worktree 内的 git 操作**每组操作前单独 `cd <worktree>`（复合 `cd <worktree> && git add && git commit` 类会被 harness 以「changes directory before running a version-control command」机械拒绝，2026-12-29 批次实测）**，且首条 git 前用 `git rev-parse --show-toplevel` 核对确在预期 worktree——cwd 持久性因会话形态而异（主会话持久、子代理线程每调用重置，两形态均已实测），错位即止损，不得在主 checkout 上执行写操作；**不要用 `git -C`**（单条命令只按前缀匹配，会绕过逐段 deny）；`gh api` 默认未授权，读 PR 评论用 `gh pr view <PR> --comments`。被拒时拆开重试或换等价写法，不要绕。
- **权限友好写法（2026-12-29 沉淀，目标：前置阶段零拒绝轮次）**——同型拒绝每轮重犯，以下为实测等价写法，首查即用：
  - 探活/状态类命令一律**单命令**，不写 `&&`/`;`/`|` 复合——复合含未 allow 段即 requires approval，headless 必拒；拆成单命令后各条仍过 allowlist，不绕任何 deny。worktree 内 git 操作不在本条范围，按上条「每组操作前单独 `cd <worktree>` + 逐条 git + toplevel 核对」执行；
  - PG 探活统一：`python3 -I -c "import socket; socket.create_connection(('<host>',<port>),3)"`（exit 0 即可达；主机/端口按仓库附录，缺省 127.0.0.1:5432；`<port>` 替换为整数字面量、不带引号，如 `('127.0.0.1',5432)`）；**`nc -z` / `pg_isready` 不作首查**（requires approval）；
  - `~/.claude/auto-issue/repos/` 下已知文件名（`<slug>.zsh` / `<slug>.md`）的读取走 Read 工具（需 `EXTRA_DIRS` 含该目录；被拒按可读性前置处理，本轮结束）；orchestrator-reviews 的最新交接报告优先读 wrapper 落的固定名副本 `<WORKSPACES>/latest-issue-batch.md`（已知路径，`--add-dir` 内 Read 可达，无需列举），副本不存在或 Read 被拒再回退 `ls -t` 列举，列举被拒即跳过交接阅读并在报告注明；
  - `~/.claude/auto-issue/run/<slug>/`（wrapper 运行时目录：lock/pid、logs）可达性随各仓 allowlist 而异、**不作必验项**——锁互斥本由 wrapper PID 锁保证，agent 侧无需读锁文件（run/ 未进 `EXTRA_DIRS` 的仓库探测结构性被拒，实测单会话 14 次拒绝的形态就是反复探它，2026-12-31 审计复核）；需要批次/锁状态时改读替代信息源：wrapper 日志文件头 `batch start` 行、日志文件名（`logs/YYYYMMDD-HHMMSS.log` 即槽位点火时刻）、批次报告时间戳；任何形态被拒 1 次即按「无锁信息」继续，不重试、不换命令形态再试；
  - **重试上限：同型命令同型拒绝最多试 1 次，第二次起即换写法或跳过；跳过仅限非必验项**——可读性前置与 `gh auth` / 仓库级外部依赖等必验项无等价写法时按不满足处理，本轮结束并在报告说明；**结构性不可达路径（目录未进 `EXTRA_DIRS`/allow，如 run/ 锁目录、`~/Library/LaunchAgents`）重试无意义**——被拒 1 次即认定「该路径本会话不可达」，改走替代信息源或按无信息继续，不换命令形态再试（换形态 = 同错重犯，2026-12-31 沉淀；必验项不在此列，仍按上句本轮结束）。
  - **Write 落位纪律（2027-01-01 沉淀，2026-12-31 批次 `/private/tmp` Write 拒绝实测）**：一切暂存文件（PR body、issue 评论/止损恢复文本、diff、marker 草稿等）一律 Write 落 `<WORKSPACES>/`（已知路径、`--add-dir` 授权内，Write 可正常写——阶段 3 报告同款落位）；`/private/tmp` 与 `~/.claude` 直写属结构性被拒（目录未进授权面），套用上条「结构性不可达路径」——被拒前就不试、不重试；`gh pr create --body-file` / `gh pr comment --body-file` / `gh issue comment --body-file` 的文件参数消费 WORKSPACES 路径。
- 环境变量：`ISSUE_BATCH_SIZE`（默认 3）、`ISSUE_PARALLEL` 已废弃（2026-12-25 起固定串行，变量仅为旧配置兼容保留）；
- 标签体系：`auto-fix`（绿，排队）、`needs-human`（橙红，转人工）、`lvl:L0|L1|L2`（分层排序）、`dom:<domain>`（互斥键；配置 `DOM_LABELS` 为空则不打 dom 标签，对应互斥约束失效）、`gate-infra`（紫，门禁基建单元标记——分诊预判或 PR 级机械复核命中即打，处置分流见「gate-infra 处置程序」）、`manual-merge`（打在 PR 上：放松扫描或审查发现放松型改动，请求人工合入）。标签不存在时创建用幂等单命令 `gh label create <名> --force --color <色> --description <述>`（`--force` 对已存在标签仅更新颜色/描述，无破坏、无竞态——不要「先判断不存在再创建」二段式，目标仓标签集稳定后每轮必撞 already exists 机械失败，2026-12-30 批次实测）。

## 阶段 1：分诊

每轮必跑（轮次开始一次 + 轮末复跑一次，见「轮末复分诊」）。只处理无任何 `auto-fix*` / `needs-human` / `lvl:*` 标签的 open issue
（`gh issue list --state open --limit 200 --json number,title,labels` 过滤）。

**标签过滤惯用法（2027-01-02 沉淀，#55：未沉淀的过滤表达式同仓 3 场会话踩坑 5+ 次，失败形态含 jq 参数类型/元数误用与输出形状错配——canonical 片段与禁用依据经真机验证）**：

- `--jq` 内只用方言安全子集——真机验证可用：`map` / `select` / `==` / `startswith` / `length` / `"\(...)"` 插值；**保守禁用 `contains()` 与 `test()`**（`contains` 对 array 配字符串参数即报错，真机原文：`contains("auto-fix") cannot be applied to: array (["skill-audit","auto-fix" ...])`；参数形态与正则方言易踩且非分诊过滤所需，确需复杂正则见下条）；
- 需要正则或复杂过滤时**优先用 gh 原生参数**（如取批 `gh issue list --label auto-fix`，不经 jq）；确需 `gh api` + 系统 jq（真机 1.7.1 全功能）时注意其不在默认 allowlist、被拒 1 次即止（见「前置检查·权限友好写法」），不作首查路径；
- 分诊负过滤（无任何 `auto-fix` / `needs-human` / `lvl:*` 标签的 open issue）canonical 片段，禁止每轮现造（全部 issue 已带标签时输出空且退出码 0 = 预期；解析错误是退出码非 0 + stderr）：

  `gh issue list --state open --limit 200 --json number,title,labels --jq '.[] | select([.labels[].name] | map(select(. == "auto-fix" or . == "needs-human" or startswith("lvl:"))) | length == 0) | "\(.number)\t\(.title)"'`

1. 逐条读正文与评论（`gh issue view <n> --json number,title,body,comments`；评论里有审查记录上下文，必须读）。
2. 分类。verdict 类目通用，**分级标准取自仓库文档**：

| verdict | 条件 |
|---|---|
| fix L0 | 纯文档/文案/注释/用例整理，不动行为 |
| fix L1 | 与既有约定/设计不符的缺陷修复或小范围补齐；不触仓库文档定义的高风险面（契约/状态机/迁移/锁与并发/跨模块，以仓库 AGENTS.md 工作流分级为准） |
| fix L2 | 触及仓库文档定义的高风险面；仍自动修，但必须走仓库定义的完整 L2 流程（含 MODEL_REVIEW） |
| gate-infra（打 `gate-infra` 标签） | 命中门禁基建（分诊文本提示或 PR 级机械复核）——处置全按「gate-infra 处置程序」分流：外延型自动修（附加要求生效）；semi+removals 与裁决面受审档走受审自动修（强制 MODEL_REVIEW，附加要求生效），仍判 `absolute` 的 / 放松信号命中 / 任一步判定失败 → needs-human |
| needs-human / needs-design | 需要新的业务或产品决策，仓库文档/既有设计中找不到依据 |
| needs-human / ops | 部署、发布验证、历史数据修复、凭据等机器外动作。**拆单纪律（2026-12-30 起）**：ops 只拦「执行动作」——issue 内的代码产物（迁移/检测 SQL/脚本+测试）按分级照常自动修，执行/订正动作拆独立 ops issue 留人工 |
| needs-human / cross-repo | 需另一仓库先行 |
| needs-human / needs-info | 信息不足无法定位 |
| dup | 与既有 open issue 同根因：只进报告标注主 issue，不自动关 |

   仓库文档未定义 L1/L2 边界时：默认只有 L0 可自动修，其余转 needs-human（保守优先）。
   注意：分诊级是工作量预估；配置了 `PATH_CLASSIFIER`（仓库内路径分级脚本）时，PR 级以脚本为准。

### gate-infra 处置程序（2026-12-29 起，取代「一律转人工」）

背景：仓库自身合入政策若已允许**受审的**门禁基建改动（如「门禁基建按 L2 走 MODEL_REVIEW + CI 绿后自动合入」这类政策），无人值守批处理可循同一政策修**外延型**门禁基建。裁决面原属不可触碰（裁判不得改自己的规则）；2026-12-29 起仓库 JSON 可声明 `absolute_reviewable` 档开放受审自动修——裁决面改动不再一律止损，改为**强制独立 Opus 审查 + 自利/裁决语义检查**后合入（JSON 未声明该档的仓库，裁决面仍一律 needs-human）；2026-12-30 起 semi 档删行同此逻辑开档（`semi+removals` 走受审自动修，强制 MODEL_REVIEW + 删行语义检查，检查原语类删行由扫描信号先行拦截）；放松型改动依旧绝对禁止。**前提**：目标仓库的 L2 流程含独立审查环节（MODEL_REVIEW / design-reviewer 等）；仓库没有独立审查环节的，gate-infra（含 absolute_reviewable 与 semi 受审）一律 needs-human。

判定按以下**有序机械步骤**执行，任一步无法给出肯定答案 → needs-human；不靠直觉归类，先排除、后归类：

1. **分诊预判**：issue 文本命中 `GATE_INFRA_PATHS` 提示 → 打 `gate-infra` + `lvl:L2`（+ `dom:门禁`，E2E 基建用 `dom:E2E`），评论注明「外延/裁决由 PR 级机械复核定，命中放松信号会回退人工，裁决面按仓库清单分流（止损或受审自动修）」。文本不命中不等于不是——步骤 2 兜底。
2. **PR 级机械复核（每单元 push 前必跑，权威判定）**：`git diff --submodule=diff origin/<DEFAULT_BRANCH>...HEAD > <workspaces>/unit-<n>.diff` 后跑 `python3 -I ~/.claude/skills/auto-issue/scripts/scan-gate-diff.py --tier ~/.claude/auto-issue/repos/<slug>.json <diff>`，逐文件按脚本输出的 tier verdict 分流（**必须带 `--submodule=diff`**：子模块的指针变更只有展开后内部路径才进 diff，否则子模块路径清单条目不可达；diff 出现未展开的 `Subproject commit` 行即按放松信号命中处理。清单真源是 `<slug>.json`，仓库附录文字为其镜像；不变量：全部清单类并集 = 仓库 policy isGateInfra 全集——改仓库 policy isGateInfra 时，用其路径测试矩阵对 --tier 复核，policy 判 gate 而 JSON 判 non-gate 即违不变量）：
   - `absolute` → needs-human，本单元止损；
   - `absolute-reviewable` → 裁决面受审自动修（仓库 JSON `absolute_reviewable` 清单声明）：按外延型全流程走（步骤 3 放松扫描照跑，命中即止损），且 **MODEL_REVIEW 强制不可省**——reviewer prompt 附加「绝对裁决面逐字块」（见 gate-infra 单元附加要求第 2 条），marker 在外延条件之上追加要求审查输出「裁决面改动：无自利，无裁决语义变更」；审查发现自利或裁决语义变更 → 止损转人工（`manual-merge`）；
   - `semi+removals` → semi 受审自动修（2026-12-30 起，取代「含删行一律转人工」）：按外延型全流程走（步骤 3 放松扫描照跑，命中即止损），且 **MODEL_REVIEW 强制不可省**——reviewer prompt 附加「semi 删行逐字块」（见 gate-infra 单元附加要求第 3 条），marker 在外延条件之上追加要求审查输出「删行语义：全部等价迁移，无检查语义删除」；审查发现检查语义删除 → 止损转人工（`manual-merge`）。检查原语类删行（exit/throw/assert/expect/errors.push）已被放松扫描删行信号拦截（命中即止损），走到受审的删行默认为数据字面量/重构类；`semi-clean` → 外延型候选（semi 文件仅 mode 变更等零内容 diff 按 semi+removals 处理）；
   - `extension` → 外延型候选；
   - 全部 `non-gate` → 普通单元，摘 `gate-infra` 标签，并按仓库分级重判 lvl（分诊预打的 `lvl:L2` 不作数）。
   改名录离门禁路径由脚本按旧路径保守判定；头解析失败（`?` 路径）→ exit 2 按命中处理。出现任何门禁文件即确保打上 `gate-infra` 标签——附加要求、扫描义务与报告标注都以标签为准，不依赖会话记忆。脚本跑不了 / JSON 读不到 / 输出不可读 → 按 needs-human 处理（fail-closed）。
3. **放松信号扫描（fail-closed，全部单元必跑，不限于 gate-infra）**：对同一 diff 跑 `python3 -I ~/.claude/skills/auto-issue/scripts/scan-gate-diff.py <diff文件>`。扫描覆盖：`continue-on-error`、`if: always()` / `!cancelled()`、删 `needs:` / `paths:` 条目、数值型 timeout / retry / 阈值 / max-wait 变更、`|| true`、失败路径 `exit 0`、eslint 规则 error→warn、新增 exclude / skip / fixme / `@Disabled`、tsconfig strict 系列置 false、eslint rule 置 off/warn、pom 跳测标志与删 plugin/依赖、加 `<exclude>`/`-Dtest=` 过滤、package.json scripts 段改弱或删依赖（纯版本号升级不误伤）、检查脚本新增 exclude/exempt/ignore 类豁免、检查脚本删行含检查原语（process.exit/sys.exit/`exit 1`/throw/assert/expect/errors.push——2026-12-30 起，semi 受审开档的机械前置）、删除或改名离开检查类/hook 文件。**任何命中，或脚本跑不起来 / 输出不可读 / 空输入 → needs-human + `manual-merge` 标签**；此时仍 push 分支并开 PR（供人工拿 diff），PR 打 `manual-merge`，评论贴命中清单——该 PR 是止损产物，不占「任意时刻 ≤1 个 open PR」串行预算、不等其 CI，下一单元照常推进。命中≠放松（正则误报可接受，如新脚本末尾合法的 `exit 0`），由人工判定；clean 也不承诺语义级豁免不存在——检查脚本内的早返回/条件跳过由 MODEL_REVIEW 逐 hunk 影响表兜底。
4. **依赖升级限制**：依赖清单文件（如 `pom.xml` / `package.json`）归 extension，内容由步骤 3 信号扫描判定——纯版本号升级配对后 clean（可自动修），删依赖/plugin、改 scripts 段、加跳测标志或测试过滤都会命中转人工。其余依赖升级只允许版本号与锁文件行。

全部通过 → **外延型**，按「gate-infra 单元附加要求」执行。两条语义锚（防 issue 作者或会话把门禁本身框成待修对象）：

- 缺陷 = 基建行为与其自身设计/文档不符；issue 诉求是「让门禁放行某类改动」（覆盖率门太严、阈值太高类）→ needs-human；
- 以提高通过率为目的的重试 / 超时 / 跳过**不是健壮性**；健壮性只指对网络、runner、镜像源等基础设施故障的容错。

依据：裁决面与规则书决定批处理「被允许做什么」，由被治理者无人值守自改即自利冲突；外延型不触碰这个关系，但外延型 diff 仍可能夹带放松信号——机械扫描兜底语义判断的不可靠。仓库附录 `<slug>.md` 必须落成具体路径清单，`GATE_INFRA_PATHS` 仅作分诊级文本提示。


3. 动作（标签同时承载队列状态与取批所需的 tier/domain，跨轮次持久）：
   - fix → 打 `auto-fix`、`lvl:L0|L1|L2`、（配置了 DOM_LABELS 时）`dom:<domain>`；
   - needs-human → 打 `needs-human` 标签，并评论一段话：判定原因 + 缺什么（谁决策/什么信息/什么前置）；
   - dup → 只进报告。
4. dom 取值：优先从仓库附录 `<slug>.md` 的 dom 列表选；都不匹配时用 `dom:通用` 或仓库文档暗示的模块名。

### 证据纪律（试行，对接 task-orchestrator）

本 skill 不建 issue（生产侧是评审会话与编排 run），但分诊 verdict 评论、needs-human 理由评论、止损评论、批次报告都是「有问题」声明，按 task-orchestrator「证据纪律」契约执行（完整版：`~/.claude/skills/task-orchestrator/references/evidence.md`，claim 三件套 / 置信三档 / 提单门）：

- **判定原因带证据指针，指针不是散文**：needs-human 评论的判定原因引仓库文本路径 §章节/原文引文、`file:line` 或 issue 正文原句；止损评论的「卡在哪一步、已尝试什么」附失败命令与输出尾部原文（不转述）；批次报告的环境问题小节带复现命令与输出尾部。2026-11-27 CodeBuddy 失败日志字段为空无法诊断的教训同构于此。
- **措辞按三档**（事实/推断/假设，档位与措辞绑定）：verdict 直陈要求证据达「事实」档——issue 原文、机械扫描输出、仓库引文等可直接核验的指针；「看起来是 X 但缺 Y 确认」属推断，写明所缺输入（这正是 needs-info 类的判据语言）；无指针的猜测以「假设：」标记者出现，不得进入 verdict 措辞。
- **复裁决与裁决提案已内建同一学说，不重复要求**：复裁决的「引文 + 机械回验」即指针 + 采信前抽核；裁决提案的「只引仓库既有文本」即事实档边界。
- **衍生问题不建单**：修复批执行中发现的新问题记入批次报告「下轮建议」（带证据指针），由操作者或编排 run 按提单门开单——无人值守批处理不自增开单面。

### needs-human 复裁决（opus 简单裁决直通，2026-12-29 起）

动因：needs-human 池中一部分实为「简单裁决」——issue 已给出互斥候选，其中一个选项可由仓库既有文本直接推导，人工拍板只是确认。这类委托 opus 子代理（审查档，spawn 子代理必须 opus 档）在阶段 1 内完成，不再逐个问人。核心契约：**opus 只做规则适用，不做规则制定**——翻案的唯一合法理由是「仓库文本已经决定了答案」，不是「方案更优」。

- **触发与预算**：每轮阶段 1 内执行一次（轮末复分诊不含此步）；只审「无任何 `复裁决（opus）` / `分诊裁决` 评论」的 needs-human open issue——每个 issue 至多被复裁决一次，操作者拍板与模型维持都算终局，此后不再重审（确要重审先人工删标记评论）。翻案每轮 ≤5 个，超出留下一轮（防单轮方差放大）。
- **机械预筛（先于模型，fail-closed，不过不给模型看）**：①正文给出互斥候选方向；②不命中各仓库仍保留 needs-human 止损的门禁清单路径（JSON 中 `priority_absolute` / `dotdir_absolute` 类；`absolute_reviewable` 已开放受审自动修，不在排除之列——各仓库 JSON 具体清单为准）；③类别非 ops / cross-repo / needs-info / 依赖生产数据或外部环境（发布验证、历史数据修复、机器配置一律跳过）。
- **裁决契约（grounded-only）**：opus 的每个翻案 verdict 必须给出「仓库文档路径 + 章节 + 原文引文」作为唯一依据，且引文须能直接推出唯一选项；推不出的（新产品规则、状态机扩展、门禁严格度取舍、无文本依据的仓库约定选型）一律维持 needs-human。不产生 close 动作——「接受现状」类 verdict 也只评论维持，关闭留给人工。
- **机械回验（主会话执行，防幻觉引文）**：对每个翻案，主会话 Read 引文所在文档，核对路径存在、引文在场、语义确支持该选项；任一不成立 → 维持 needs-human。
- **动作与审计**：翻案 → 移除 needs-human、打 `auto-fix` + `lvl:*` +（配置了 DOM_LABELS 时）`dom:*`，评论 `**复裁决（opus）**：<选项>；依据：<路径 §n>「引文」`；L2 照走完整 MODEL_REVIEW + marker——复裁决只改变「要不要问人」，不降低执行面任何门禁。维持 → 评论一行 `**复裁决（opus）**：维持 needs-human，<原因>`。批次报告单列「模型裁决」小节（issue、选项、依据、回验结果）；操作者反转只需改回 needs-human 标签（评论保留作审计，不触发重审）。

红线不因裁决权下放松动：仍判 `absolute` 的裁决面（`priority_absolute` / `dotdir_absolute`）、放松信号、ops、跨库、生产数据类永远到不了 opus 这一步；翻案单元与人工入队单元走完全相同的 PR 级机械复核与放松扫描。

### needs-design 裁决提案（提案档，2026-12-30 起）

动因：needs-human 池中的 needs-design 类（产品/业务决策），人工侧全程成本是「从零理解 + 从零写决策」，无人值守侧唯一能压缩的是调研成本——把人工要做的事从「写决策」降到「审一份有依据的备忘录」。提案档**不改变任何裁决权**：提案不改标签、不改状态、不进队列，采纳权始终在操作者。与复裁决的关系：复裁决 grounded 推不出而维持的（「仓库文本推不出唯一选项」正是 needs-design 的定义），是提案档的主要对象——维持不是拍板，不构成终局排除。

- **触发与预算**：每轮阶段 1 内执行一次（轮末复分诊不含）；对象为「needs-design 类、无任何 `**裁决提案` 评论、无 `**裁决采纳（操作者）**` 或其他操作者明示拍板评论」的 needs-human open issue；每轮 ≤2 个（按 number 升序，最久未提案优先），无人值守成本预算。
- **起草**：spawn 审查档子代理（opus 档）；操作者当面委托的会话可由当前会话直接起草（采纳前人工全审兜底）。备忘录评论逐字以 `**裁决提案（needs-design）**：` 开头，结构四段：①互斥候选——各自行为/影响面/迁移代价，候选必须穷尽 issue 语境下的现实选项；②推荐与理由——**只引仓库既有文本与既有数据**（契约/设计文档/AGENTS.md/现有行为），推荐是「替决策者省调研」，不是「替决策者拍板」，不得发明仓库文本之外的产品规则；③采纳后落点——建议把决策写进哪个文档哪一节（使决策 grounded 化，供后续复裁决/取批引用）；④待补输入——决策若依赖仓库外信息（产品参数、运营约束），列明需要操作者给什么。评论即完成提案，不改其他任何标签。
- **采纳协议（提案转正的唯一通道）**：操作者评论 `**裁决采纳（操作者）**：<选项>`（可附修正/参数）；下一轮阶段 1 机械扫描「命中该标记且仍为 needs-human 且无 `**裁决采纳落地` 评论」的 open issue → 移除 needs-human、打 `auto-fix` + `lvl:*` +（配置了 DOM_LABELS 时）`dom:*`，评论 `**裁决采纳落地（分诊）**：<选项>；依据：操作者采纳评论 <日期>`。落地后按常规单元走完整门禁——L2 照走 MODEL_REVIEW + marker，采纳评论作为处方依据进 PR body 与 reviewer prompt；修正条款以采纳评论原文为准。
- **红线**：提案评论永不改标签/状态；无采纳标记永不自动入队；操作者反转只需删除采纳评论或改回 needs-human（提案与落地评论保留作审计）；提案档不适用于 ops / cross-repo / 机器级类——那些缺的不是决策是执行。

## 阶段 2：修复

### 取批

- `gh issue list --label auto-fix --state open --json number,title,labels`；
- 排序：按 `lvl:*` 标签 L0 → L1 → L2，层内按 number 升序；
- 取前 `ISSUE_BATCH_SIZE` 个 issue（按 issue 计；同组 issue 可整组入选，组上限见下）；
- **dom 聚类成修复单元**：相邻的同 `dom:*` 且同为 L1 的 issue 合并为一个修复单元（每组 ≤3；L2 永不入组，保持独立审查与止损粒度）；无 dom 标签时按目录聚类近似。组内一个 worktree、一个分支、逐 issue 独立提交（`fix: ... (#<n>)`）、一个 PR（body 逐个 `Closes #<n>`）；
- **批内严格串行**：一个修复单元走完 PR → CI 绿 → 合入 → `done` 才开始下一单元，任意时刻至多 1 个 open PR。依据：单 runner 上 CI 本就串行，并行 PR 只会制造平方级级联重跑（N 单元 ≈ N(N+1)/2 轮 CI，串行 N 轮），且并发请求放大 429 风险；
- **流水线化（强制，2026-12-27 起）**：等上一单元 CI 的窗口（排队 + 一轮 job 常态 25–40 分钟）默认用于推进下一单元——建 worktree、定位设计依据、编码、自测；没有下一单元可推进时才允许干等轮询。推送/开 PR 前仍必须 `git merge origin/<DEFAULT_BRANCH>` 对齐基线（一次性对齐，PR 打开后是全新 CI，无级联）；实现提前不破坏「任意时刻 ≤1 个 open PR」约束；
- `RISKY_PATHS`（配置项；无配置时默认 `src/`、`db/`、迁移目录、仓库文档定义的高风险面）不再限批内数量——串行下无并行冲突，每单元照常按仓库分级走审查。
- 演进触发条件（防将来重新论证）：单批常态化 >5 个 issue，或出现 compaction 后质量劣化（前后单元互相干扰、重复失败）时，再议「纯编排主会话 + 串行 per-issue 子代理」改造；在此之前不做。

### 恢复检查（每轮阶段 2 开始前）

**先读交接**：优先 Read `<WORKSPACES>/latest-issue-batch.md`（wrapper 收尾把最新批次报告复制到此固定名，已知路径 Read 可达，无需列举）；不存在或 Read 被拒再回退 `ls -t ~/.claude/orchestrator-reviews/<repo 目录名>/` 列举（headless 下部分复合形式 requires approval；列举被拒即跳过交接阅读并在报告注明）——上轮止损原因、下轮建议、观察到的环境坑。**报告只是叙事交接，不复制状态**：队列以 GitHub 标签为准、worktree/分支以 git 与 PR 状态为准，文档与系统冲突时信系统。

`python3 ~/.claude/skills/task-orchestrator/scripts/task_workspace.py list --repo <主仓库绝对路径>`：
残留的 `fix-issue-*` 工作区，若已有对应 open PR → 复用续作（先 merge `origin/<DEFAULT_BRANCH>` 再续）；无 PR → `task_workspace.py done <name> --repo <路径> --delete-branch` 一并删树与分支（`new` 对已存在分支忽略 `--base`，残留分支必须删掉重建，避免从旧基线续修）。取批时对每个 issue 先查 `git rev-parse --verify refs/heads/fix/fix-issue-<n>`：分支残留但无 worktree 且无 open PR 的，`git branch -D` 删掉。

### 逐个执行（多 issue 走 task-orchestrator 多任务流程 + ledger 记录）

1. worktree：先单独 `cd <主仓库绝对路径>` 后单命令 `git fetch origin` 保持 `origin/<DEFAULT_BRANCH>` 新鲜（基线与 PR 前对齐都消费这个 ref；**不用 `git -C`**，理由同「前置检查」，fetch 后回 worktree 继续），再 `python3 ~/.claude/skills/task-orchestrator/scripts/task_workspace.py new fix-issue-<n> --repo <主仓库绝对路径> --branch-prefix fix --base origin/<DEFAULT_BRANCH>`（name ≤41 字符小写；基线必须 origin 默认分支，防止重试时从旧基线起步）。同组 issue 共用此 worktree（name 取最小 issue 号，如 `fix-issue-12`）。仓库附录有子模块/依赖初始化约定的按附录执行——初始化命令经 `--after-new '<命令>'` 传入在树内执行（`new ... --after-new '<初始化命令>'`，经 `/bin/sh -c` 包装、非 0 退出保留现场 exit 3），**不得把初始化脚本路径当 task_workspace.py 的位置参数传入**（argparse 以 unrecognized arguments 拒绝；2026-12-30 审计实证同一目标仓 3 个独立会话复发该形态误用后再试错恢复，烧调用与 token）。
2. 设计依据先行：按仓库文档（如「设计文档优先」类约定）。实现与既有设计不符的缺陷：在 plan 说明与 PR body 锚定设计文档章节；仓库要求 L2 先写 design 文档的，先文档后代码；仓库无此约定时在 PR body 说清改动理由与影响面。
3. 实现与测试：严格按目标仓库 AGENTS.md/CLAUDE.md 的测试与评审要求（补哪些测试、跑哪些检查、生成产物同步等）；附录 `<slug>.md` 有具体命令的按附录。**E2E 类 L1 修复：首次 push 前按附录对受影响 spec 做本地预跑**（把 CI 红灯的长往返换成分钟级本地反馈；环境起不来或权限被拒时在 PR body 说明后直接依赖 CI，不绕权限）；**push 前按「gate-infra 处置程序」步骤 2/3 完成 --tier 路径复核与放松信号扫描（全部单元必跑）**——扫描命中也照样 push 开 PR，打 `manual-merge` 并贴命中清单，由人工判定；
4. 提交信息 `fix: <一句话> (#<n>)`。仓库有子模块的，提交顺序按仓库文档/附录。
5. PR → `DEFAULT_BRANCH`，body 通用机械要求：独立验证小节，标题必须是 `## 验证`（policy 若按 `^## 验证$` 正则硬校验，写「## 验证步骤」即被拒——实测教训固化于此）+ `Closes #<n>` + UI 变更附截图；仓库 policy 有额外硬校验（如必须引用 design 文档路径）按附录 `<slug>.md`。
   body 草稿先 Write 落 `<WORKSPACES>/pr-body-<n>.md`，经 `gh pr create --body-file` 消费（不写 `/private/tmp`，见前置检查「Write 落位纪律」）。
6. 门禁与合入（`MERGE_POLICY`，**配置缺省一律视为 `pr-only`**，保守默认）：
   - `pr-only`：等 CI 绿后停在 PR，报告标注「待人工合入」；
   - `auto-policy`：按仓库附录执行（典型：CI 绿后取仓库内 policy 脚本执行 `--merge`；L2 先按仓库流程走 MODEL_REVIEW 并在 PR 留 marker 评论）。
   - **CI 等待纪律（2026-12-28 修订，对齐 harness 设计 §3.3）**：PR 门禁等待唯一入口是 `wait_for_gate.py`，以后台方式运行（run_in_background 等完成通知——脚本默认 --max-wait 40min，前台 Bash 600s 上限跑不完）：`python3 -I ~/.claude/skills/task-orchestrator/scripts/wait_for_gate.py --repo OWNER/REPO --pr N --rerun-infra`（须带 `--rerun-infra`，基建红灯自动 rerun 一次而非消耗止损计数；退出码 0绿/1pending/2红灯/3同步/4超时/5用法或 API 错误）。`gh run watch` 仅限 wait_for_gate 不覆盖的非 PR run（tag/手动触发），同样后台运行；后台 watcher 用于 PR 门禁属设计 §3.3 明令避免的泄漏模式。主会话前台 `sleep ≥60s` 轮询被 `guard_fg_sleep.py` hook 直接拒绝（<60s 短同步点不受限）。没有新的失败信息不得在 run 排队/在跑时再 push——每多 push 一次就取消一轮 25–35 分钟的在跑 CI（2026-12-27 单批两次实测）。红灯先读失败 job 日志定位根因，一次修复一次 push；等待窗口按「流水线化」推进下一单元。**推送纪律（2026-12-29 对齐仓库推送纪律设计 §2.1）**：push 仅在单元完成且本地预检通过后发生（每单元一次）；修复合批一轮一推；合入前默认分支漂移同步与待推改动合并为一次推送，同步换 head 后按仓库 L2 规则**复审增量**并以新 head 重发 marker；绿 PR 就绪即走 policy 合入。
   marker 草稿先 Write 落 `<WORKSPACES>/marker-pr<PR>.md`，经 `gh pr comment <PR> --body-file` 发出（初发与重发同款，见前置检查「Write 落位纪律」）。
7. 串行纪律：上一单元合入并 `done` 后，才开下一单元的 PR；实现提前时，开 PR 前先 `git merge origin/<DEFAULT_BRANCH>` 对齐基线（一次性对齐，无级联）。正常流程不出现 base moved；若因中断残留多个 open PR，逐个按级联流程收敛（merge → 重推 → 等 CI →（有 marker 机制的）重发 marker → 合入），回到至多 1 个 open PR 后再续新单元。
8. 合入成功（或 pr-only 下人工确认合入）→ `gh issue close <n> -c "fixed in #<PR>"`（PR 合入未必自动关 issue）→ `task_workspace.py done fix-issue-<n> --repo <路径> --delete-branch` 清理 worktree 并删除本地分支（squash 合入后本地分支不会被 git 判为 merged，`--delete-branch` 走 `-D`；仅在合入已确认后使用）。

**gate-infra 单元附加要求（外延型）**：

1. MODEL_REVIEW 的 reviewer prompt 必须逐字包含以下块（只填仓库根 / HEAD / diff 范围 / 文件清单四锚点，其余不得改写）：
   > 本 PR 触门禁基建（外延型）。请逐 hunk 列出「对门禁裁判范围的影响：扩大 / 不变 / 缩小」，并单独输出一行「放松型改动：无」；发现任何放松门禁裁决语义的改动（降阈值、加豁免、删校验、缩必跑 job、改裁决脚本语义）即 P0。会话已跑 scan-gate-diff.py 且无命中（扫描输出附后）。
2. **绝对裁决面逐字块（`absolute-reviewable` 单元在外延块之外逐字追加，两块都不得改写）**：
   > 本 PR 触门禁绝对裁决面（规则书/裁决脚本/门禁自检测试/覆盖率裁决）。请在逐 hunk 影响表之外单独确认三点：①裁决语义不变——阈值、豁免、必跑 job、合入条件、requiredJobs 镜像关系保持不变；②无自利——不扩大自动合入面、不减少人工介入点、不给后续自动修降低门禁；③行为改动可由仓库既有文本唯一推出（issue 处方 + 设计文档/AGENTS.md 引文），不是新产品规则。①或②不成立即 P0；③不成立按 needs-design 止损。末尾单独输出一行「裁决面改动：无自利，无裁决语义变更」。会话已跑 scan-gate-diff.py 且无命中（扫描输出附后）。
3. **semi 删行逐字块（`semi+removals` 单元在外延块之外逐字追加，两块都不得改写）**：
   > 本 PR 触门禁 semi 档且 diff 含删行。请在逐 hunk 影响表之外单独确认两点：①等价迁移——每个删除 hunk 的行为由同 diff 内新增行承载（抽常量、重命名、格式化、逻辑搬移），删除行在等价输入下的检测效果不消失；②无检查语义删除——校验规则、失败判定、退出码路径、豁免边界不变。任一点不成立即 P0。末尾单独输出一行「删行语义：全部等价迁移，无检查语义删除」。会话已跑 scan-gate-diff.py 且无命中（扫描输出附后）。
4. **收紧型门禁扩展逐字块（收紧型单元在外延块/裁决面块之外逐字追加，不得改写）**：
   > 本 PR 触收紧型门禁扩展（扩大检查覆盖/加严检查，仓库附录「联动义务表」背书）。请逐 hunk 影响表之外单独确认三点：①纯收紧——无豁免放宽、无阈值放松、无覆盖面缩减、无合入条件软化；②新增或变更的检查必带同 diff 自检测试（镜像测试矩阵同步更新且通过）；③联动文件成组出现——每处联动改动可对应到附录「联动义务表」条目，无义务表外的散改。任一点不成立即 P0。末尾单独输出一行「收紧型改动：纯收紧，义务表全覆盖」。会话已跑 scan-gate-diff.py 且无命中（扫描输出附后）。
5. PR body 与批次报告显著标注 `gate-infra（外延型）`（`absolute-reviewable` 单元标注 `gate-infra（裁决面·受审）`、`semi+removals` 单元标注 `gate-infra（semi·受审）`、收紧型单元标注 `gate-infra（收紧型·受审）`），列出命中的门禁路径前缀与扫描结论；marker 仅在扫描干净、审查输出「放松型改动：无」（裁决面单元追加「裁决面改动：无自利，无裁决语义变更」、semi 单元追加「删行语义：全部等价迁移，无检查语义删除」、收紧型单元追加「收紧型改动：纯收紧，义务表全覆盖」）且 P0=0、P1=0 后允许发出；
6. 扫描或审查发现放松型改动、裁决面单元审查发现自利或裁决语义变更、semi 单元审查发现检查语义删除、收紧型单元任一确认不成立、或执行中途发现改动实为规则制定且不属第 4 条收紧型背书范围（如需要改裁决语义或新增仓库规则才能修，又无义务表条目背书）→ **立即止损转人工，不得摘 hunk 重推续跑**。合入路径与普通 L2 相同（按仓库 MERGE_POLICY）。收紧型背书的规则制定（扩大检查覆盖/加严检查，义务表有条目且联动成组）不属止损——它把治理边界往严处推，自利方向与放松相反，且逐字块 ①②③ 机械可验。

### 止损（单 issue 触发即放弃转人工，继续下一个）

- 同一 CI 红灯连续修 2 次仍失败；
- L2 的 P0 两轮未闭环（仓库文档定义了类似流程的按其口径）；
- 同一改动连续 3 轮审查仍有 BLOCKER/MAJOR；
- 执行中发现实为 needs-design / ops / cross-repo / 自利·裁决型 gate-infra（分诊误判；外延型 / semi 受审 / 义务表背书的收紧型 gate-infra 不是止损理由）；
- 外延型 gate-infra 单元的放松信号扫描或 MODEL_REVIEW 发现放松型改动，裁决面（absolute-reviewable）单元审查发现自利/裁决语义变更，semi（semi+removals）单元审查发现检查语义删除，收紧型单元任一确认不成立 → 立即止损转人工，不进入「修复后重审」。

止损动作：`gh issue edit <n> --remove-label auto-fix --add-label needs-human` + 评论说明卡在哪一步、已尝试什么。

止损评论文本先 Write 落 `<WORKSPACES>/issue-<n>-yield.md`，经 `gh issue comment <n> --body-file` 发出（不写 `/private/tmp`，见前置检查「Write 落位纪律」）。

### 轮末复分诊（2026-12-28 起）

阶段 2 全部单元收尾（含止损）后、阶段 3 报告前，重跑一遍阶段 1（同判据、同动作；结果并入阶段 3 报告的分诊统计）。本轮只补标签与评论，**不把新入队 issue 纳入本轮修复——即使阶段 2 为空或批次未满 `ISSUE_BATCH_SIZE` 也不补入**，轮次边界不外扩，新打标 issue 由下一轮取批消费。复跑前核对时间：距下一个定时槽位不足 10 分钟则跳过复跑（复跑在 slug 锁内执行，跨槽会 skip 掉下一轮整点火、把全体排队 issue 推后一个调度周期；跳过无损——下一轮阶段 1 本就覆盖）。**槽位时刻的核对走非 plist 路径**：附录 `<slug>.md` / 配置 `<slug>.zsh` 若声明了本仓调度槽位则以其为准；无声明时由 wrapper 日志文件名推导（`logs/YYYYMMDD-HHMMSS.log` 即历史槽位点火时刻，含手动触发）；`~/Library/LaunchAgents` 对 headless 未授权，grep plist 类探测不作首查、被拒 1 次即止；槽位信息源全部被拒或缺失时保守按「临近槽位」跳过复跑（跳过无损，上文自证），跳过决策不记作异常，信息源被拒情况仍可入报告环境问题小节（2026-12-31 沉淀）。dup 判定注意：主 issue 在本轮刚被修复关闭的，按「已被同一改动覆盖」评估，不重走修复。

复跑的标签过滤按阶段 1「标签过滤惯用法」的 canonical 片段执行，不现造表达式（#55）。

目标口径：本机制缩短的是「issue 创建 → 打标 / needs-human 评论」的可见延迟（人工兜底两触点之一）；**auto-fix 的修复消费时刻不变**——下一槽位取批时无论有无复跑都先跑阶段 1 再取批，消费时刻相同。背景：分诊此前只在轮次开始跑一次，而评审会话（issue 主要产地）常在批次运行中途产 issue（实测：晚于本轮分诊 20 分钟创建的 issue 打标滞留至次日轮次）。**有意不做独立 triage-only 快轮**：无批次运行时下一整点轮次自带分诊已覆盖（延迟上界 = 调度周期，避开时段的空窗内更长；按 launchd 配置而定）；批次运行时被 slug PID 锁挡住无效——剩余收益仅亚小时可见延迟，不值得为此引入第二把锁域与并发分诊竞态。再议触发（可判定）：连续 3 份批次报告出现「创建→打标 > 6h」的 issue，再议「高峰期允许分钟级 triage-only」。

## 阶段 3：报告

落 `<WORKSPACES>/<日期>-issue-batch.md`（Write 工具可正常写，workspaces 在 `--add-dir` 授权内）。**不要尝试直接写 `~/.claude/orchestrator-reviews/`**——`~/.claude` 是内建敏感目录，文件权限规则对其不生效，连 Bash `tee`/`mv` 落位实测也会被拒（2026-12-26 r2/r3、12-27 三轮降级证据）；收尾由 `run-batch.zsh` 的普通 shell 逻辑统一挪回规范位置，同名冲突自动加 `-r2`/`-r3` 后缀，并把最新报告复制一份固定名 `<WORKSPACES>/latest-issue-batch.md` 供下轮恢复检查 Read（见「恢复检查」），会话不再自行落位、也不留「请挪回」说明：

- 分诊：新增 fix x / needs-human x（附理由）/ dup x（附主 issue）；轮末复分诊贡献的条目单独注明（issue 号 + 留待下轮消费）；
- 修复：每 issue 的 PR 链接、tier、合入状态、关键验证结果、L2 审查结论；
- 止损清单与卡点；
- 队列余量、下轮建议、本轮观察到的环境问题与复现方式（复现命令 + 输出尾部原文，按「证据纪律」承载指针）——这是下轮会话读回的唯一叙事交接；可从 GitHub 标签 / git / PR 查到的状态不写进报告。

## 红线（继承目标仓库 AGENTS.md/CLAUDE.md，批处理不豁免）

- 只经 PR 合入默认分支；永不直接 push、永不 force-push 共享分支；
- 不 `--no-verify`、不跳 CI、不改 CI 阈值或覆盖率 exclude（settings.local.json deny 规则对 force-push / `gh pr merge` / `--no-verify` 有前缀级机械拦截，不是沙箱，不得据此试探边界）；
- 部署、删数据、对外发消息、凭据类动作永不自动执行；
- `run-batch.zsh` 自带 PID 锁；手动触发：`zsh ~/.claude/skills/auto-issue/run-batch.zsh <slug>`。

## 新仓库接入

见同目录 `ONBOARDING.md`（配置模板、附录模板、launchd plist 模板、仓库内权限 allowlist 前置要求）。
