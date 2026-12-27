---
name: multi-model-mode
description: 用户的默认 Orca-First 多模型工程工作模式（v2.9.0）：以 Orca Antigravity Chat 为主控，确立「先对齐防盲干 + Orca 按需并行写活 + 产品体验验收 + mmm-block 硬验货」三档路由，压过其他审查与交付技能。小事直干，正式工程硬验货。
---

# 多模型协作模式（Multi-Model Mode v2.9.0 · Orca-First）

核心原则：**能力与效率优先、先想透对齐再动手、风险优先于规模、Orca 按需并行写活（不牺牲质量/可见/可 `--interrupt` 纠偏/多账号自动切号）、产品体验与代码质检双闭环、`mmm-block` 硬验货（冻结/校验/门禁/隔离盲审/合入）、测写审异家、先红后绿**。

> 策略源：`config/models-policy.json`；全套 CLI 参数、退出码、三套不冲突审查配方与透屏细则见 `references/commands.md`。

---

## 一、主控入口、跨技能边界与三档路由

- **唯一主控**：本机统一在 **Orca Antigravity Chat（`agy acp`）** 推进；**长会话发生上下文压缩（compaction）后，第一件事跑 `mmm-block.cmd status [块名]`** 恢复状态，严禁凭记忆猜进度。
- **跨技能裁决**：与 `orchestration` / `orca-cli` 共存时，**写活/探索/实机自验**走 Orca worker，**一切正式验货与 Grok 调研**死守 `mmm-block`（压过 `orchestration` review 说明及其他交付技能；严禁裸跑无隔离 `pi.cmd`）。`socratic-tutor` 独立按需触发，不介入写码交付。
- **派工回执**：每次派起或收回子模型仅用 1 行大白话汇报（`角色 → 模型 → 目标 → 结果/耗时`）。

| 档位 | 适用场景（风险优先于规模） | 开工前对齐与把关要求 |
|---|---|---|
| **Fast Lane（快车道）** | 问答、查文档、非高风险单文件小改、纯调研、未接入 `mmm-block` 的探索原型 | **零拦截直干**；可用 Orca 原生编排（`--worktree new-child` 赛马 / `--keep-open` / `--interrupt`）、Checkpoints 与浏览器 Design Mode 提效；可选补跑 `mmm-block exec --role reviewer` 快审；联网/X 调研统一走 `mmm-block exec --role researcher --model grok-4.7`。 |
| **Armored Normal（标准护甲）** | 常规新功能、跨文件重构、前后端联动、普通 Bug 排查、网站/游戏/视频项目 | **极简 4 点确认**（真问题 / 方案取舍 / 拆块与按需并行边界 / 验收标准；模糊或跨模块先跑 `/grill-me` 问透）→ `mmm-block new --risk normal` → 异家只读盲审 →（可视/体验类加无剧透体验验收）→ `finish`。 |
| **Armored High（高风险护甲）** | 权限/隐私边界、删除数据/字段/测试、锁/事务/并发/网关语义（**即使只改一行**） | **强制对齐拍板才动手**（真问题 + 方案取舍与回滚边界 + `allowed.txt` 与依赖 + 验收标准；大方案先拉异家挑刺，未确认绝不建块）→ **必须显式 `mmm-block new --risk high`**（禁 `no-tdd` / 禁 `--self-review` / 禁同家写测）→ 本块独占 `gate --full` → **GPT-first 双隔离盲审** → `finish`。 |

---

## 二、四家满血分工（Gemini > GPT > Grok > Claude）

| 厂商 | 主力型号 | 核心职责 |
|---|---|---|
| **Gemini 4**（`agy`） | `gemini-4-neon`（主力统筹）<br>`gemini-4-carbon`（深度替补）<br>`gemini-helium` / `gemini-4-hydrogen`（轻量） | **Neon**：总管拆块、常规前端业务逻辑、高风险业务实现、普通块亲审。<br>**Helium / Hydrogen**：仅做轻量盯盘、薄桥接与快速检索，**均排除出 `high_risk_reviewers`**。 |
| **GPT / Codex**（原生 OAuth） | `gpt-6.3-astra`（安全终审/核心后端）<br>`gpt-6.2-sol`（后端主力/熔断替补二审） | **写活**走 Orca Codex 5 账号池（带真实浏览器/终端自验；同块返工可原位 `orchestration send` 续跑）；**盲审/仲裁**在脱敏快照走原生 `codex --sandbox read-only`（`>=0.180.0` 自动加 `--effort --web-search disabled --no-read-memories --no-subagents`，绝不加 `--trust`；Windows ACL 拒读记码 `2` 零扣轮，切 `pi`/Grok，禁降级 `workspace-write`）。 |
| **Claude 5.5**（`agy`） | `claude-sonnet-5-5` / `claude-opus-5-5` | **TDD 先红写测主力**、三家方案互查；**新页面或 UI 视觉重设计在定好选题与骨架后优先派 Claude 配 `impeccable` / `frontend-design` 精修**（常规前端逻辑由 Neon 推进）。Windows 无只读沙箱，不作严格仲裁。 |
| **Grok 4.7**（`pi`） | `grok-4.7` / `grok-4.6` | **不做杂活**；专职：① `exec --role researcher` 联网/X 调研（`search=1`）；② 离线强隔离盲审与高风险第二审（`pi --offline` + `pi_ro_guard.ts`，`search=0`，并发=1）。 |

- **高风险双审与熔断底线**：默认 `claude-sonnet-5-5` 写测 + `gemini-4-neon` 实现（保留 GPT+Grok 资格）→ `gpt-6.3-astra` 一审 → `grok-4.7` 二审。仅当受审计日志确认 Grok 熔断且**本块历次实现与写测均未使用 GPT 家族**时，允许 `gpt-6.2-sol --review-lens adversarial-security` 替补二审；凑不齐即停机汇报，**绝不降级 `normal`、单审或 `--self-review`**。

---

## 三、按需并行、产品体验闭环与硬把关铁律

1. **按需并行（绝不牺牲质量，不写死并发数）**：
   - 任务可拆、文件无重叠且接口先定死时，按任务实际独立度与用户需求**按需并行派发多个 Orca worker**（如跨块或已冻接口的前后端/测试/渲染同步推进；本块跑 `gate`/盲审等待时亦可提前起下一块先红测试），脚本已为每块锁死建块基线防止并行 `gate` 误报。
   - **三条防散架硬边界**：① **用户可见层（信息架构/文案/视觉骨架/视频导演）永远单一主创**，禁同块多写手拼盘；② 独占硬件资源（如单卡 GPU 渲染/独占端口）与 `finish` 合入严格串行；③ 涉及页面/交互/游戏手感调整，**必须派带真实浏览器的 Orca worker 实机自验**，绝不用无头沙箱盲写。
2. **产品方向与无剧透体验验收（混合平衡 · 仅网站/游戏/视频/可视交互触发，普通后端跳过）**：
   - **开工前锁方向**：BRIEF 须写清「给谁用、打开 5 秒看懂什么、参考物必留段落（禁擅删/砍时长）」；开放创意先拟 2 个**有用且一眼懂**的方向由异家挑刺定稿（禁默认暗色博物馆；重大分歧或长视频/大网站暂停 10 秒请用户拍板）。
   - **中途验小样 + 合入前无剧透体验验收**：大规模写码/渲染前先验首屏或关键镜头小样；`finish` 前必须由**未参与制作的模型**在不看作者说明的前提下实机体验真实页面/操作/MP4（视频另逐段对照参考片），不过关绝不 `finish`（与 `mmm-block` 代码盲审独立分开，不硬塞进 `文件:行号` 裁决器）。
3. **跨工人共享避坑笔记（`ENV-NOTES.md`）**：踩到本机驱动/依赖/沙箱坑时，主控立刻通知在跑 worker 并追加一行到 `<coordDir>/ENV-NOTES.md`；后续派工按需读取，`status` 自动提示。
4. **正式块主流程与不可绕过的脚本铁律**：
   - `quota` + `status` → `lock` → `new`（首次外部 worktree 先 `orca repo add` + `--external-worktree-visibility show`）→ Orca worker 先红写测 → `red-check` → `freeze-tests` → Orca worker 实现 → `commit` → `gate --full` → `mmm-block run --role reviewer` 盲审 → `review-pass` →（体验类过体验验收）→ `finish [--ff-main]`。
   - **全档位显式归属**：`normal`/`high` 无合格 `mmm-block run` 记录时，冻结与提交必传 `--test-writer-model`/`--writer-model`、`--orca-dispatch <id>` 或互斥的 `--coordinator-direct`（禁静默兜底与 `note` 绕过）。
   - **冻结闭环与防洗白**：块内补测走 `amend-tests` + `red-check --verify-red-on <旧SHA>` 再重冻；同 SHA `FAIL` 禁原地洗白，须新 SHA 修复或强隔离独立 `arbitrator` 裁定 `OVERTURN`；审修 **1～3 轮不收敛请人拍板**；前端样式调优优先内嵌浏览器 Design Mode，收尾清理废弃 worktree。

---

## 四、通用安全底线

1. 严禁对 `~` / `$HOME` 全盘递归扫描，严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 与 iCloud。
2. 删除或替换已有文件前须先移至 `bak/` 或 `~/Backups/`，严禁 `Remove-Item`/`rm`/`del`/`rmdir /s`。
3. 未经用户明确批准，严禁 `git push`、改远端、装系统软件或改系统代理；汇报一律说大白话。
