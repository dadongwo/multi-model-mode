---
name: multi-model-mode
description: 用户的默认 Orca-First 多模型工程工作模式（v2.8.0，以 Orca Antigravity Chat 为唯一主控驾驶舱，确立「Orca 管写活，mmm-block 管验货」分工与三档路由 Fast Lane / Armored Normal / Armored High：探索/赛马/写测/写码优先走 Orca 原生 worker 吃满多账号自动切号与中途纠偏；冻结测试、commit 校验、gate 门禁、隔离盲审、仲裁、finish 与 Grok 调研死守 mmm-block，压过其他交付/编排技能冲突）。简单问答或小改直接完成，正式工程走 mmm-block 硬验货。
---

# 多模型协作模式（Multi-Model Mode v2.8.0 · Orca-First）

核心原则：**先对齐再开工、不做过度设计、Orca 管写活（实时可见 + 中途纠偏 + 多账号自动切号）、`mmm-block` 管验货（冻结 + 校验 + 门禁 + 隔离盲审 + 合入）、三档分级按风险派活、测写异家、写审异家、先红后绿、进度感知熔断**。

> 策略单一事实源：`config/models-policy.json`；全套命令、参数、退出码与配置速查见 `references/commands.md`。

---

## 一、主控入口与三档任务路由（Orca-First）

本机统一以 **Orca Antigravity Chat（`agy acp`）** 作为默认主控驾驶舱（`agy 1.6.2` / `Orca 1.4.319+` / `codex 0.179.0` / `pi 1.11.0`），单任务单统筹；**长会话发生上下文压缩（compaction）后，第一件事运行 `mmm-block.cmd status [块名]`** 恢复锁持有者、块状态、轮次预算与 Grok 熔断状态，严禁凭残缺记忆猜进度。

> **跨技能冲突裁决（最高优先级）**：本机同时安装 `orchestration` / `orca-cli` / `reviewed-delivery` 时，一律按 **「Orca 管写活，mmm-block 管验货」** 执行——**写活**（探索、赛马、写测、实现）优先派 Orca 原生 worker；任何**正式验货**（`freeze-tests` / `commit` / `gate` / 盲审 `reviewer` / `arbitrator` / `review-pass` / `finish`）与 **Grok 联网调研**一律走 `mmm-block`，压过 `orchestration` 技能中的 review 说明与其他通用交付技能。

| 风险档位 | 适用场景 | 执行链路与硬把关要求 |
|---|---|---|
| **Fast Lane（快车道）** | 问答、查文档、单文件小改、纯只读调研、未接入 `mmm-block` 的探索/原型/普通文件夹 | 主模型直干，或用 **Orca 原生 `orchestration` 派活/并行（`--keep-open` + `send --interrupt` 续跑纠偏）、Checkpoints 回退、内嵌浏览器 Design Mode** 提效；可选补跑 `mmm-block.cmd exec --role reviewer --model gpt-6.3-astra` 快速把关；实时联网/X 调研统一走 `mmm-block.cmd exec --role researcher --model grok-4.7`（`search=1` 只读沙箱）。 |
| **Armored Normal（标准护甲）** | 常规新功能、跨文件重构、前后端联动、普通 Bug 排查 | `mmm-block new --risk normal` 建隔离工作树 → **Orca 原生 worker**（或主控）写先红测试 → `red-check` + `freeze-tests --test-writer-model <模型>`（或纯文档 `no-tdd`）→ **Orca 原生 worker**（或主控）实现 → `commit --writer-model <模型>` → `gate` → `mmm-block run --role reviewer` 盲审 → `review-pass` → `finish`。 |
| **Armored High（高风险护甲）** | 权限/隐私边界、删除数据/字段/测试、锁/事务/并发/网关语义 | `mmm-block new --risk high` → 禁 `no-tdd` / 禁 `--self-review` / 禁同家写测 → **Orca 原生 worker** 分家写测与实现 → `freeze-tests --test-writer-model` + `commit --writer-model` → 本块独占 `gate --full` → **GPT-first 双隔离盲审**（`mmm-block run --role reviewer`）→ `finish`。 |

> **单会话回执**：每次派起或收回后台子模型时，仅用 1 行大白话汇报（`角色 → 模型 → 目标 → 结果/耗时`）。

---

## 二、四家模型分工与额度优先级（Gemini > GPT > Grok > Claude）

| 厂商梯队 | 主力型号 | 核心职责与让位顺位 |
|---|---|---|
| **1. Gemini 4**（`agy 1.6.2`） | `gemini-4-neon`（主力统筹）<br>`gemini-4-carbon`（深度替补）<br>`gemini-helium`（极速轻量首选）<br>`gemini-4-hydrogen`（旧版极速替补） | **Neon**：总管拆块、列测试点、主力前端/常规实现、普通块亲审（`--self-review`）。<br>**Helium / Hydrogen**：仅限轻量盯盘、薄桥接与快速检索，**均显式排除出 `high_risk_reviewers`**。 |
| **2. GPT / Codex**（原生 `codex.exe` OAuth/网关；无 `pi` GPT 渠道时盲审亦直走 `codex --sandbox read-only`） | `gpt-6.3-astra`（旗舰安全终审 / 核心后端）<br>`gpt-6.2-sol`（后端主力 / 熔断替补二审）<br>`gpt-6.2-astra` / `gpt-6.1-terra` | **6.3 Astra / 6.2 Sol**：写手与盲审统一复用 **Orca 原生 Codex OAuth**（直用原 `CODEX_HOME` 不复制 `auth.json` 防 refresh token 互踢；盲审在脱敏只读快照上跑 `--sandbox read-only` 记 `codex_ro_sandbox`；如另配 `pi` GPT 渠道则自动走 `pi + pi_ro_guard.ts`）；Grok 熔断 OPEN 时支持 `gpt-6.2-sol --review-lens adversarial-security` 替补二审。 |
| **3. Claude 5.5**（`agy`，< 30% 进保护线） | `claude-sonnet-5-5`<br>`claude-opus-5-5` | **Sonnet 5.5**：日常 TDD 先红写测主力、视觉美感把关、三家方案互查。<br>**Opus 5.5**：macOS Seatbelt 下仲裁第一顺位；Windows 无沙箱 `agy` 自动排除出严格仲裁。 |
| **4. Grok 4.7**（`pi` `grok-pool`） | `grok-4.7` / `grok-4.6` | **不做日常写测杂活**；专职：① `exec --role researcher` 联网/X 只读调研；② 高风险离线第二盲审（`search=0`，并发=1 槽位锁）。 |

### 高风险双审（GPT-first + Grok 熔断自愈，v2.8.0）
1. **标准高风险四家组合**：`claude-sonnet-5-5` 写测试跑红冻结 → `gemini-4-neon` 实现（或二者互换，均不占用 GPT/Grok）→ 先派 **`gpt-6.3-astra`** 强隔离盲审 → 再派 **`grok-4.7`** 离线强隔离第二盲审（`isolation_verified=true`）。
2. **Grok 熔断自愈规则（仅在可审计熔断窗口内生效）**：
   - `mmm-block` 仅对块级配对 `spawn`/`exit` 的非重试 Grok 上游 `network`/`quota` 失败累计计数（连续 `2` 次开启 `300s` 冷却，任意 Grok `ok/normal` 立即复位）；缓存与 `events.jsonl` 双轨核验，`grok-circuit.json` 仅为提示，绝不充当免审凭据。
   - 仅当 `spawn` 时刻从受审计 `events.jsonl` 可重建有效 Grok 熔断开启证据、且块写手/测试手均无 `gpt` 家族时，允许用 **`gpt-6.2-sol --review-lens adversarial-security`** 与 **`gpt-6.3-astra`** 组成「不同模型 + 对抗安全视角」高风险双审（准入证据落盘至 `spawn`/`exit`/`review-passes.json`，冷却过期后不作废已准入票据）。
   - **绝不降级红线**：若既无 Grok 又无法满足独立双强隔离审查（如写手已是 GPT 或 Astra 不可用），严禁降级 `normal`、单审或 `--self-review`，必须暂停并向用户汇报。

---

## 三、核心硬把关铁律（`mmm-block` 脚本强制执行）

1. **只读隔离与调研分流**：
   - Grok 盲审/仲裁（以及配置了 `pi` GPT 渠道时）强制走 `pi --offline --no-extensions -e <abs>/pi_ro_guard.ts`（`MMM_RO_ALLOW_SEARCH=0`，校验 `search=0` 金丝雀与脱敏只读快照）；本机 `pi` 仅留 Grok 且使用原生 Codex OAuth 时，GPT 盲审/仲裁自动在脱敏只读快照上跑原生 `codex exec --sandbox read-only`（`isolation_level="codex_ro_sandbox"`，不复制 `auth.json` 防 OAuth 互踢；审查陌生第三方不可信仓库优先派 `grok-4.7`）。`exec --role researcher` 仅限 Grok（`search=1` 放行 5 个搜索工具，严禁写/shell，永不可充当 `review-pass`）。
2. **测写异家、写审异家与防漏传归属（v2.8.0）**：
   - 无论 `risk=normal` 或 `risk=high`，正式块若无绑工作树的合格 `mmm-block run` 写测/写码记录，**一律禁止静默兜底**：`freeze-tests` 必须显式传 `--test-writer-model <模型>` / `--orca-dispatch <id>` 或互斥的 `--coordinator-direct`（含首冻与 `amend-tests` 修测重冻，禁止由 `note` 或失败派工绕过）；`commit` 必须显式传 `--writer-model <模型>` / `--orca-dispatch <id>` 或互斥的 `--coordinator-direct`（传 `--orca-dispatch <id>` 时脚本自动调 Orca CLI 核验工作树与真实 agent/model；需进程级不可抵赖溯源的极敏感高风险块可直接改走 `mmm-block run`）。所有声明模型须命中策略白名单；测写同家在 `risk=high` 硬拒绝、`risk=normal` 须显式传 `--allow-same-family-test --reason`，并在 `git add` 前校验拦截。
3. **原生 Codex OAuth 与可信网关单快照凭据绑定（v2.8.0）**：
   - 原生 `codex.exe` 自动支持 **Orca 原生官方 OAuth**（`config.toml` 未锁定自定义 provider 且 `~/.codex/auth.json` 为 `auth_mode="chatgpt"` 时，直接指向原 `CODEX_HOME` 并以 `-c` 传参，绝不复制 `auth.json` 避免一次性 refresh token 互踢）及 **Cockpit/代理网关模式**（`MMM_CODEX_API_KEY` → `OPENAI_API_KEY` → `auth.json` → `config.toml` `experimental_bearer_token`，单快照防 TOCTOU 且严格校验 `canonical_destination`）。
   - `mmm-block quota` 原生模式下优先读取 Orca 托管 Codex 账号（`orca_native_oauth` / `codex_native_oauth`），代理模式下诚实报告 `external_proxy`（不伪报 `0/0` 或假错误）。
4. **先红后绿、冻结闭环与受控补测**：
   - `test-writer` 自动注入边界前言、零写入退码 `10`；`commit`/`gate` 校验自 `base_sha` 起全部 `test_globs` 未冻结改动；块内补测必须走 `amend-tests` + `red-check --verify-red-on <旧SHA>` + `freeze-tests`，严禁私删冻结文件。
5. **同 SHA 防洗白、结构化仲裁与进度感知熔断**：
   - 同 SHA 一旦出现 `VERDICT: FAIL`，禁止原地重跑洗白，须提交新 SHA 或经强隔离独立 `arbitrator` 明确裁定 `ARBITRATION: OVERTURN` 解锁；`REJECT`/`STOP`/`BLOCK`/`ESCALATE` 永久硬停且不可 `--override-round-cap`。
   - 审修节奏与熔断：常规审修建议 **1～3 轮不收敛即请人拍板**（避免多模型互怼空烧额度）；脚本硬阈值：**5 轮软提醒 / 同点停滞 2 轮或连挂 2 次 `gate` 交仲裁 / 不收敛 4 轮硬停 / 12 轮有效与 18 次裸提交安全硬顶**；瞬态错误（`2`/`4`/`7`/`8`/`10`）均零扣轮。

---

## 四、标准工程流与 Orca 协同边界

1. **开工体检**：`mmm-block.cmd quota` + `mmm-block.cmd status [块名]`（含 Grok 熔断状态与高风险建议）。
2. **建块与先红冻结（Orca 写测 + `mmm-block` 冻结）**：`lock` → `new <块> --branch <分支> --base integration [--risk normal|high]`（首次对本仓使用外部 worktree 前先确认已跑 `orca repo add` + `--external-worktree-visibility show`）→ 派 **Orca 原生 worker**（`--environment local --worktree path:<wt> --agent antigravity --model claude-sonnet-5-5`）写测试 → `red-check` → `freeze-tests <块> --test-writer-model <模型> [--orca-dispatch <dispatch_id>]`（`normal`/`high` 均必填，协调者亲写互斥传 `--coordinator-direct`；无界面或需进程级溯源时回退 `mmm-block run --role test-writer`）。
3. **实现、验货、盲审、收尾（Orca 写码 + `mmm-block` 验货）**：按风险选写手（`risk=normal` 派 Orca `--agent codex --model gpt-6.2-sol` 或 Neon；`risk=high` 默认用 `gemini-4-neon` 写码以保留 GPT+Grok 双审资格，严禁 GPT 写码后再派 GPT 盲审）→ `commit <块> --writer-model <模型> [--orca-dispatch <dispatch_id>]`（协调者亲写互斥传 `--coordinator-direct`，`normal`/`high` 均禁漏传；强检 `allowed.txt`、冻结测试哈希与测写异家）→ `gate --full` → `mmm-block run --role reviewer`（熔断替补加 `--review-lens adversarial-security`）→ `review-pass` → `finish [--ff-main]`（无界面或需进程级溯源时回退 `mmm-block run --role writer`）。
4. **Orca 实时透屏、非对称未读提醒与高频提效套路（v2.8.0）**：
   - `MMM_ORCA_UI=auto` 在匹配工作树（`exact` 或 `parent`）时惰性创建脱敏 `MMM Live` 观察窗格；仅 `exact` 匹配发送 `--unread`，`parent` 保持纯只读观察（测试模式 `MMM_TEST_MODE=1` 零污染）；
   - 仅当正式块出现 **已核验盲审 `FAIL`**、**越界/写违规（码 `9`）**、**额度耗尽/限流（`reason=="quota"`）** 或 **独立隔离仲裁硬停（`REJECT`/`STOP`/`BLOCK`/`ESCALATE`）** 时，在既有 `worktree set` 上附带 `--unread`（`MMM_ORCA_ATTENTION=off` 可静音，绝不发 `--read`）。
   - **Orca 写活边界与 4 条高频套路（Orca worker 仅负责写活/探索，绝不代替 `commit`/`gate`/`reviewer`/`review-pass`/`finish` 验货，严禁注入只读审查员白名单）**：
     1. **正式块内 Orca worker 写活 + 孤岛 Worktree 赛马**：正式块内用 `--environment local --worktree path:<wt>` 派 `--agent codex` 或 `--agent antigravity --model claude-sonnet-5-5` 写测写码（吃满 5 Codex + 3 Antigravity 自动切号，支持 `--keep-open` 与 `send --interrupt` 中途纠偏）；探索/原型用 `--worktree new-child` 并行赛马、横评 diff 留优删劣；
     2. **浏览器 Design Mode + 圈选批注**：前端调样式/交互优先让用户在 Orca 内嵌浏览器圈选写批注，主会话直接读 `orca tab annotations` 带 DOM 上下文定向改码，减少文字盲猜与误改；
     3. **长对话 Handoff + Checkpoints + 自动切号**：长会话快满或切思路前主动用 Orca **Handoff（移交活动任务）** 开新会话接力（正式块新会话首步跑 `mmm-block.cmd status` 秒接盘），探索改歪直接点 **Checkpoints** 回退；
     4. **定期清理旧 Worktree**：原型赛马挑出胜者或正式块合入收尾后，提醒并协助清理废弃孤岛 worktree，防止 Windows 磁盘膨胀（删前遵循安全禁令先确认无未合入改动）。

---

## 五、本机通用安全禁令

1. **禁止扫家目录与隐私目录**：严禁对 `~` / `$HOME` 全盘递归扫描，严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 及 iCloud。
2. **禁止直接删除**：替换/删除任何已有文件前须先移至 `bak/` 或 `~/Backups/`，严禁 `Remove-Item`/`rm`/`del`/`rmdir /s`。
3. **禁止私自 `git push`、改远端、装系统软件或改系统代理**；汇报一律说大白话（做了什么、结果怎样、下一步干嘛）。
