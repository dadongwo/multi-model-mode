---
name: multi-model-mode
description: 用户的默认多模型工程工作模式（v2.2，含原生 Swarm 联合编排规范）。处理开发、调试、架构设计、技术调研、代码审查或启用 @[plugin:swarm] 并行协作时，由当前主模型担任统筹，按账号额度（Gemini > GPT > Grok > Claude）与模型专长调度多模型分工协作，严格执行「写审异家、测试先红后绿、前置只读隔离、统一轮次熔断、脚本把关」。简单问答或单点小改直接完成。
---

# 多模型协作模式（Multi-Model Mode v2.2 · Windows / macOS 跨平台版）

核心原则：**先对齐再开工、不做过度设计、按额度与专长派活、写测试/写代码/审代码跨家隔离、先写测试真跑红并冻结再写代码跑绿、Windows 只读盲审前置守卫、统一 5 轮/连挂 2 次仲裁/累计 3 次 FAIL 熔断、用 `mmm-block`（Windows 下 `mmm-block.cmd`）脚本做硬性把关**。

> 策略单一事实源：`config/models-policy.json`（四家路由优先级、角色默认思考档位、双轨看门狗超时、轮次熔断与动态仲裁候选）。

---

## 一、什么时候启用多模型，什么时候直接干

1. **先对齐再开工**：需求边界、接口约定或验收口径存在歧义时，动手前先向用户确认清楚，对齐后再建块派工。
2. **不做过度设计**：只解决当前明确要求的问题，不搞投机性抽象、不预设未来用不到的配置层或脚手架。
3. **直接完成（不拉多模型）**：普通问答、解释概念、单文件几行配置或文案微调，当前主模型直接改完验证即可。
4. **启用多模型协作**：新功能开发、跨文件重构、权限/隐私/删除/并发高风险变更、前后端联动、棘手 Bug 排查。

---

## 二、四家模型分工、额度让位与 Windows 推荐组合（优先级：Gemini > GPT > Grok > Claude）

| 厂商与额度梯队 | 主力型号 | 负责干什么 | 第二 / 第三顺位替补（始终保持测写异家、写审异家） |
|---|---|---|---|
| **1. Gemini 家**（额度最充裕，`agy`） | `gemini-4-neon`（当前主模型）<br>`gemini-4-carbon` / `gemini-4-argon` | **Neon（总管统筹）**：拆解任务、列测试清单、复核测试断言、**主力写前端/常规实现**、日常 `normal` 块亲审（`--self-review`）。<br>**Carbon / Argon**：Neon 繁忙或分流时的同家替补。 | 前端实现替补：`gpt-6.1-terra` → `claude-sonnet-5-5` |
| **2. Codex / GPT 家**（额度充裕，`pi` `codex-pool`） | `gpt-6.2-astra`<br>`gpt-6.2-sol`<br>`gpt-6.1-terra` | **Astra**：非 GPT 代码的**高风险安全/隐私/删除/并发终审**（Windows 下带 `pi_ro_guard.ts` 强只读隔离）与动态仲裁首选替补。<br>**Sol**：**主力写后端代码**、日常跨家审查。<br>**Terra**：**主力写前端功能与界面代码**、写文档与盘点。 | 后端实现替补：`gemini-4-neon` → `claude-sonnet-5-5`<br>日常审查替补：`grok-4.7` → `gemini-4-neon` |
| **3. Grok 家**（额度中等，`pi` `grok-pool`） | `grok-4.7`<br>`grok-4.6` | **写测试与只读盲审**：按总管列的测试点**写测试（`--role test-writer`，默认 `--thinking medium` 防空转）**、只读异家审查（带 `pi_ro_guard.ts` 强隔离）、代码库盘点、日志筛查。 | 写测试替补：`gpt-6.2-sol`（此时实现改派 `gemini-4-neon` 或 `claude-sonnet-5-5`） |
| **4. Claude 家**（好钢用在刀刃上，`agy`） | `claude-sonnet-5-5`<br>`claude-opus-5-5` | **Sonnet 5.5**：**前端视觉美感与设计原型对齐把关**、细腻交互精修。<br>**Opus 5.5**：**争议拍板仲裁首选**（若周额为 0% 自动切至动态独立仲裁池，不卡死）。 | 动态仲裁顺位：`claude-opus-5-5` → `gpt-6.2-astra` → `gemini-4-neon` → `grok-4.7`（自动排除写手/测试手/争议审查者及 `MMM_UNAVAILABLE_FAMILIES`） |

### Windows 平台 `risk=high` 黄金分工（强隔离双审）
- Windows 下 `agy.exe` 的 `--mode plan` 仅在提示词层约束，无工具/内核级禁写隔离，因此脚本默认**拒绝** Windows `agy` 充当严格只读 `reviewer`，且 `risk=high` **严禁使用 `--self-review`**。
- **Windows 高风险块推荐组合**：`grok-4.7` 写测试跑红冻结 → `gemini-4-neon` 写实现（或协调者直提交自动绑定 `gemini` 写入身份）→ `pi` 下 **`gpt-6.2-astra` + `grok-4.7`（或跨家非写手）双只读强隔离盲审**（需保证写手、测试手、审查者三方不冲突；若 Grok 已写测试，可由 `gpt-6.2-sol` 写测试 → `gemini-4-neon` 写实现 → `gpt-6.2-astra`? 不可，GPT 已写测！正确组合是：单测由 `grok-4.7` 写、实现由 `gemini-4-neon` 写、审查由 `gpt-6.2-astra`；若需严格异家双审且 Claude 有额度，第二审在 macOS 沙箱或用 `claude-opus-5-5`；Windows 无 Claude 额度时由 `gpt-6.2-astra` 负责核心安全终审并结合 `project.json` 按需显式审计配置）。

### 额度让位阈值与结构化错误码
- **< 30%（Claude 保护线）**：暂停非必要视觉精修，额度留给 `claude-opus-5-5` 仲裁。若 Claude 额度为 0%，设置 `MMM_UNAVAILABLE_FAMILIES=claude`，`status` 与 `run` 会自动跳过 Claude 推荐独立可用仲裁者（若无独立家族则停下请用户拍板）。
- **< 20%（常规让位线）**：自动切至第二顺位替补；若 `risk: normal` 被迫同家写测与实现，须显式传 `--allow-same-family-test --reason "<原因>"`。
- **结构化退出码（严禁把 0 退出码无额度当 PASS）**：
  - `4` = 额度耗尽/限流（`no_credits` / `rate_limit`，**不计入修复轮数**，立即换替补或向用户汇报）
  - `5` = 总时长超时（默认 `30 分钟`）
  - `6` = 进展停滞（`no_progress`，默认 `10 分钟`）或纯思考零工具空转（`thinking_runaway`，默认 `test-writer 6m` / `writer 8m` / `reviewer 10m`）
  - `8` = 网络抖动/断连（`network`，可重试，**不计入修复轮数**）
  - `9` = 隔离边界违规（`boundary_violation`，如 `pi_ro_guard.ts` 金丝雀缺失或越界路径访问）

> 实时额度查询与完整命令见 `references/commands.md`。

---

## 三、核心铁律（`mmm-block` v2.2 脚本与前置只读守卫强制执行）

1. **Windows 真实只读隔离（不造假、不降级偷放行）**
   - **`pi` 只读角色（`reviewer` / `grok-reviewer` / `arbitrator`）**：强制从受信任绝对路径加载 `scripts/pi_ro_guard.ts`（`--offline --no-approve --no-extensions -e <abs>/pi_ro_guard.ts --tools read,grep,find,ls`），工作目录指向剥离全部符号链接/重解析点与禁区路径的**临时只读快照**，启动时校验 `MMM_RO_GUARD_ACTIVE nonce=<随机串> sha256=<哈希>` 金丝雀，退出后复核工具调用记录，全过才记 `isolation_verified=true`。
   - **Windows `agy`**：默认禁止作为严格只读 `reviewer`（除非项目在 `project.json` 显式配置 `"allow_win_agy_audited_review": true`，且仍标记 `isolation_verified=false` / `isolation_level="audited_non_sandboxed"`，不可满足 `risk=high` 强隔离双审）。
   - Git 钩子（`mmm-hook` / `reference-transaction`）校验 `.coord-token`，并在 `amend-tests` 窗口打开期间硬拦截提交与分支更新。
2. **测写异家、写审异家、协调者直提交归属与高风险禁亲审**
   - 协调者直接修改工作树并 `mmm-block commit` 时，脚本自动标记 `writer_mode="coordinator_direct"` 并绑定 `coordinator_model`（默认 `gemini-4-neon`）为 `writer_model`，后续无法再由 Gemini 自己 `--self-review` 自写自审。
   - **高风险块（`--risk high`）**：严禁豁免测写异家，**严禁 `--self-review`**（无论登记还是 `merge/finish/set done` 消费侧均硬拒绝），必须有 2 份不同家族的独立子进程 `isolation_verified=true` 盲审通过记录（含至少 1 位安全终审模型）。
3. **测试先红后绿、堵死新增测试漏网、支持受控块内修订（`amend-tests`）**
   - `red-check` 覆盖全栈测试失败正则（Python / Vitest / Jest / Go / Rust / Maven / Gradle，亦可在 `project.json` 配 `red_check_regex`）。
   - `commit` 与 `gate` 核对自块 `base_sha` 以来**全部**新增/修改的 `test_globs` 文件，任何未冻结的新测试文件一律拦截（堵死绕过冻结漏洞）。
   - 块内确需补充/修正测试时，严禁直接删 `frozen-tests.json`：走 `amend-tests <块> --reason "..."` 打开修订窗口（期间禁止 `writer/commit/review-pass/merge/finish/done`）→ 修改测试 → `red-check <块> --verify-red-on <旧SHA> -- <命令>`（在隔离快照上跑红，零污染工作树）→ `freeze-tests <块>`（旧映射归档到 `bak/frozen-tests.vN.json`，保持扁平 `frozen-tests.json` 兼容钩子，更新 `frozen-meta.json` 摘要使旧版盲审自动失效）。放弃修订可运行 `amend-tests <块> --abort`。
4. **严格盲审凭据 + 反吹毛求疵三要素 + R2+ 增量聚焦审查**
   - `review-pass` 与消费侧同时强校验 `run_id` 配对、`final_status=="ok"`、`reason=="normal"`、`review_verdict=="PASS"`、`isolation_verified==true` 及 `frozen_digest` 一致。
   - **阻塞性 `VERDICT: FAIL` 三要素**：审查判 `FAIL` 时每条阻塞项必须写明 ① **精确 `文件:行号`**、② **违反的契约/不变量**、③ **具体运行期/安全后果**。缺失三要素的纯风格挑刺/空泛否定会被脚本标为 `review_verdict="INVALID"`（不放行 PASS，也不触发盲目返工，要求澄清或重审）。
   - **R2+ 增量复审规范**：第 2 轮起审查提示词只注入「上一轮 `FAIL` 阻塞项清单 + 脱敏后的 `prev_sha..head_sha` 增量 diff」，明确要求只核验阻塞项是否修复及本次改动是否引入回归，严禁无限发散扩需求或改命名。
5. **统一轮次熔断与防无限返工闸门（覆盖 `writer` 与协调者直提交）**
   - **有效修复上限 5 轮**：完成第 5 轮提交后仍可正常 `gate / review-pass / finish` 收尾，但禁止发起第 6 轮写入或提交；单块裸提交满 **5 次告警**、满 **8 次硬熔断**。
   - **连挂 2 次交独立仲裁**：同一块连续 **2 次 `gate` 失败** 或 **连续 2 个不同修复 SHA 被审查判 `FAIL`**（注意：`gate` 通过不会清空审查 `FAIL` 计数，手工 `note finding=opus-arbitrated` 也无法解锁！），必须跑通一次有效 `arbitrator`（正文含 `ARBITRATION:` 或 `仲裁结论：`）才能继续修复。
   - **累计 3 个不同修复 SHA 判 `FAIL`**：硬停机并立刻向用户汇报拆块或拍板。
   - **一次性续杯**：经用户明确批准后，可在 `run` / `commit` 加 `--override-round-cap --reason "<批准说明>"` 扩展 `+2` 轮（单块最多使用 1 次，严禁无限续杯）。

---

## 四、标准工作流（对应 `mmm-block.cmd` 命令）

1. **随时看全貌（`status`）**：开工、断点续传或排查卡点前先跑 `mmm-block.cmd status [块名]`，一眼看清锁持有者、轮次预算、冻结/修订状态、门禁与盲审缺口、可用独立仲裁者及下一步可执行命令。
2. **首次接入与持锁建块（`init` / `lock` + `new`）**：`init` 一键配目录/钩子/基线；`lock <协调者>` 持锁；`new <块> --branch <分支> --base integration [--risk normal|high]` 建独立工作树（自动记录不可变 `base_sha`）。
3. **测试先红后冻结（`test-writer` + `red-check` + `freeze-tests` / `no-tdd`）**：Grok 4.7（默认 `medium`）写测 → `red-check` 验证真跑红 → `freeze-tests` 锁定（块内补测走 `amend-tests` + `red-check --verify-red-on <旧SHA>` + `freeze-tests`）。
4. **实现与提交（`writer` + `commit`）**：后端派 `gpt-6.2-sol`，前端派 `gemini-4-neon` 或 `gpt-6.1-terra`；统一走 `commit` 提交（受 5/8 轮次熔断与冻结测试全量检查约束）。
5. **门禁 + 强隔离异家盲审 + 一键收尾（`gate` + `reviewer` + `review-pass` + `finish`）**：先 `gate --full` → 派强隔离 `reviewer`（输出 `VERDICT: PASS` 或三要素 `VERDICT: FAIL`）→ `review-pass` 核验登记 → `finish [--ff-main]` 原子合入与失败自动回滚。

---

## 五、与原生 `Swarm` 插件联合协作模式（Swarm × Multi-Model-Mode）

启用 `@[plugin:swarm]` 并行协作时，必须联合本 Skill 的四家异家分工与隔离铁律，严禁单一模型自写自审：

1. **统一用 `mmm-block.cmd exec` 替代裸跑 `pi.cmd`**
   - 在 Swarm 桥接 worker 或受限（禁建分支/禁自动提交）仓库中，不再手拼容易漏参数的裸 `pi.cmd`，统一调用：
     ```powershell
     & "$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd" exec `
       --role reviewer --model gpt-6.2-astra --cwd <目录> `
       --prompt-file <提示词> --out <输出报告> --audit-log <审计日志>
     ```
   - `exec` 无需锁、无需 `coordDir`、不建分支，自动附带 `pi_ro_guard.ts` 前置只读守卫、双轨防思考空转看门狗与结构化退出码（`4`/`5`/`6`/`8`/`9`），且严禁冒充常规块的 `review-pass` 凭据。
2. **职责互补与仓库适配**
   - **总管（`coordinator` · `gemini-4-neon`）**：先对齐方案、查四家实时额度、按零文件碰撞拆块、拉起 Swarm 看板与 `monitor`。
   - **常规仓库**：Swarm 模块负责人直接驱动 `mmm-block.cmd new / run / red-check / freeze-tests / commit / gate / review-pass / finish`，用 worktree 实现物理隔离。
   - **受限仓库（禁止私自建分支/自动提交）**：主工作区严格按零重叠文件分片 + `mmm-block.cmd exec` 多模型直调（Grok 写测跑红 → GPT/Gemini 分片跑绿 → `exec --role reviewer` 强只读隔离盲审 + `@verifier` 全量门禁复核）。

---

## 六、本机通用安全禁令（加项目级 `project.json`）

1. **禁止扫家目录**：严禁对 `~` / `$HOME` 整体执行递归扫描（`Get-ChildItem -Recurse`、`find`、`rg`、`du`）；严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 及 iCloud 目录。
2. **禁止直接删除**：严禁直接对已有文件执行 `Remove-Item`、`rm`、`del`、`rmdir /s`；删除或替换任何文件前，必须先移动到备份目录（如 `bak/` 或 `~/Backups/`）。
3. **禁止私自 `git push`、改远端、装系统级软件或改系统代理**。
4. **项目专属配置**：各项目的 `forbidden_files`、`gate_commands`、`extra_gates`、`protected_path_regex`、`red_check_regex`、`coordinator_model`、`allow_win_agy_audited_review` 均写在 `<coordDir>/project.json` 中，由 `mmm-block` 自动读取执行。
5. **沟通说大白话**：向用户汇报时一律用大白话讲清楚「做了什么、结果怎样、下一步干嘛」，不堆砌内部黑话。
