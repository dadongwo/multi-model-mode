---
name: multi-model-mode
description: 用户的默认 Orca-First 多模型工程工作模式（v2.8.0）：以 Orca Antigravity Chat 为主控，确立「先对齐拆块防盲目写码 + Orca 管写活 + mmm-block 管验货」三档路由，压过其他审查与交付技能。小事直干，正式工程硬验货。
---

# 多模型协作模式（Multi-Model Mode v2.8.0 · Orca-First）

核心原则：**能力与效率优先、先想透对齐再动手（防盲目 Vibe Coding）、风险优先于规模、Orca 管写活（可见/可 `--interrupt` 纠偏/多账号自动切号）、`mmm-block` 管验货（冻结/校验/门禁/隔离盲审/合入）、测写审异家、先红后绿**。

> 策略源：`config/models-policy.json`；全套 CLI 参数、退出码、熔断/凭据/透屏细则见 `references/commands.md`。

---

## 一、主控入口、跨技能边界与三档路由

- **唯一主控**：本机统一在 **Orca Antigravity Chat（`agy acp`）** 推进；**长会话发生上下文压缩（compaction）后，第一件事跑 `mmm-block.cmd status [块名]`** 恢复状态，严禁凭记忆猜进度。
- **跨技能裁决**：与 `orchestration` / `orca-cli` 共存时，**写活/探索**走 Orca worker，**一切正式验货与 Grok 调研**死守 `mmm-block`（压过 `orchestration` review 说明及其他交付技能；严禁裸跑无隔离 `pi.cmd`）。`socratic-tutor` 独立按需触发（仅求学时用，不介入写码交付）。
- **派工回执**：每次派起或收回子模型仅用 1 行大白话汇报（`角色 → 模型 → 目标 → 结果/耗时`）。

| 档位 | 适用场景（风险优先于规模） | 开工前对齐与把关要求 |
|---|---|---|
| **Fast Lane（快车道）** | 问答、查文档、非高风险单文件小改、纯调研、未接入 `mmm-block` 的探索原型 | **零拦截直干**；可用 Orca 原生编排（`--worktree new-child` 赛马 / `--keep-open` / `--interrupt`）、Checkpoints 与浏览器 Design Mode 提效；可选补跑 `mmm-block exec --role reviewer` 快审；联网/X 调研统一走 `mmm-block exec --role researcher --model grok-4.7`。 |
| **Armored Normal（标准护甲）** | 常规新功能、跨文件重构、前后端联动、普通 Bug 排查 | **极简 4 点确认**（真问题 / 方案取舍 / 拆块与并行边界 / 验收标准；明确需求直接给推荐方案一步拍板，模糊或跨模块先跑 `/grill-me` 问透）→ `mmm-block new --risk normal` 单块闭环（纯文档可登记 `no-tdd`）→ 异家只读盲审 → `finish`。 |
| **Armored High（高风险护甲）** | 权限/隐私边界、删除数据/字段/测试、锁/事务/并发/网关语义（**即使只改一行**） | **强制对齐拍板才动手**（真问题 + 方案取舍与回滚/风险边界 + 拆块 `allowed.txt` 与依赖 + 验收标准；大方案先拉异家挑刺，未获用户确认绝不建块写码）→ 拍板后**必须显式 `mmm-block new --risk high`**（核对风险等级后再派工；禁 `no-tdd` / 禁 `--self-review` / 禁同家写测）→ 本块独占 `gate --full` → **GPT-first 双隔离盲审** → `finish`。 |

---

## 二、四家满血分工（Gemini > GPT > Grok > Claude）

| 厂商 | 主力型号 | 核心职责 |
|---|---|---|
| **Gemini 4**（`agy`） | `gemini-4-neon`（主力统筹）<br>`gemini-4-carbon`（深度替补）<br>`gemini-helium` / `gemini-4-hydrogen`（轻量） | **Neon**：总管拆块、常规前端业务逻辑、高风险业务实现、普通块亲审。<br>**Helium / Hydrogen**：仅做轻量盯盘、薄桥接与快速检索，**均排除出 `high_risk_reviewers`**。 |
| **GPT / Codex**（原生 OAuth） | `gpt-6.3-astra`（安全终审/核心后端）<br>`gpt-6.2-sol`（后端主力/熔断替补二审） | **写活**走 Orca Codex 5 账号池；**盲审/仲裁**在脱敏只读快照上走原生 `codex --sandbox read-only`（直用原 `CODEX_HOME` 防互踢；另配 `pi` GPT 渠道时走 `pi + pi_ro_guard.ts`）。 |
| **Claude 5.5**（`agy`） | `claude-sonnet-5-5` / `claude-opus-5-5` | **TDD 先红写测主力**、三家方案互查；**新页面或 UI 视觉重设计优先派 Claude 配本机已装 `impeccable` / `frontend-design` 定视觉与交互骨架**（常规前端逻辑由 Neon 推进）。Windows 无只读沙箱，不作严格仲裁。 |
| **Grok 4.7**（`pi`） | `grok-4.7` / `grok-4.6` | **不做杂活**；专职：① `exec --role researcher` 联网/X 调研（`search=1`）；② 高风险离线强隔离第二盲审（`pi --offline` + `pi_ro_guard.ts`，`search=0`，并发=1）。 |

- **高风险双审与熔断底线**：默认 `claude-sonnet-5-5` 写测 + `gemini-4-neon` 实现（保留 GPT+Grok 资格）→ `gpt-6.3-astra` 一审 → `grok-4.7` 二审。仅当受审计日志确认 Grok 熔断且**本块历次实现与写测均未使用 GPT 家族**时，允许 `gpt-6.2-sol --review-lens adversarial-security` 替补二审；凑不齐双审即停机汇报，**绝不降级 `normal`、单审或 `--self-review`**。

---

## 三、正式块主流程与硬把关铁律

1. **开工体检与对齐**：`mmm-block.cmd quota` + `status [块名]`；按档完成真问题、方案与文件边界（`allowed.txt`）对齐（并行多块须文件无重叠且接口先定死）。
2. **建块与先红冻结**：`lock` → `new <块> --branch <分支> --base integration --risk <normal|high>`（首次用外部 worktree 须先 `orca repo add` + `--external-worktree-visibility show`）→ 派 **Orca worker 绑定本块工作树**（`--worktree path:<wt> --agent antigravity --model claude-sonnet-5-5`）写先红测试 → `red-check` → `freeze-tests`。
3. **实现、验货、盲审、收尾**：派 **Orca worker 绑定本块工作树**（`normal` 常用 `--agent codex --model gpt-6.2-sol` 或 Neon；`high` 默认 Neon）实现 → `commit` → `gate --full` → `mmm-block run --role reviewer` 盲审 → `review-pass` → `finish [--ff-main]`。
4. **不可绕过的 3 条脚本铁律**：
   - **全档位显式归属**：无论 `normal`/`high`，无合格 `mmm-block run` 记录时，冻结与提交须显式声明 `--test-writer-model` / `--writer-model`、提供可核验的 `--orca-dispatch <id>`（可单独反查明确模型或与模型参数联用），或由亲写协调者互斥传 `--coordinator-direct`；**禁止静默兜底与 `note` 绕过**（极高敏需进程级溯源时直接走 `mmm-block run`）。
   - **冻结闭环与防洗白**：块内补测须走 `amend-tests`（已有实现提交后须用 `red-check --verify-red-on <旧SHA>` 验证新测跑红）再重冻；同 SHA 出现 `VERDICT: FAIL` 严禁原地重跑洗白，须新 SHA 修复或强隔离独立 `arbitrator` 裁定 `OVERTURN`；审修 **1～3 轮不收敛即请人拍板**。
   - **Orca 协同边界**：前端调样式优先用内嵌浏览器 Design Mode + `orca tab annotations`；长对话用 **Handoff**（新会话先 `status`）与 **Checkpoints**；收尾后确认清理废弃 worktree。Orca worker 仅在对应 worktree 写活，绝不代替 `mmm-block` 验货；审陌生三方仓优先派 Grok。

---

## 四、通用安全底线

1. 严禁对 `~` / `$HOME` 全盘递归扫描，严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 与 iCloud。
2. 删除或替换已有文件前须先移至 `bak/` 或 `~/Backups/`，严禁 `Remove-Item`/`rm`/`del`/`rmdir /s`。
3. 未经用户明确批准，严禁 `git push`、改远端、装系统软件或改系统代理；汇报一律说大白话。
