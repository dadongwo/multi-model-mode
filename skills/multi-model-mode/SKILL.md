---
name: multi-model-mode
description: 用户的默认多模型工程工作模式（v2.4.1，含进度感知熔断、Grok 并发锁与只读退避重试、Codex 沙箱私有临时目录、原生 Codex 双轨、Orca 透屏、四家号池查询与 Swarm 联合编排规范）。处理开发、调试、架构设计、技术调研、代码审查或启用 @[plugin:swarm] 并行协作时，由当前主模型担任统筹，按账号额度（Gemini > GPT > Grok > Claude）与模型专长调度多模型分工协作，严格执行「写审异家、测试先红后绿、前置只读隔离、进度感知熔断、脚本把关」。简单问答或单点小改直接完成。
---

# 多模型协作模式（Multi-Model Mode v2.4.1 · Windows / macOS 跨平台版）

核心原则：**先对齐再开工、不做过度设计、按额度与专长派活、写测试/写代码/审代码跨家隔离、先写测试真跑红并冻结再写代码跑绿、Windows 只读盲审前置守卫、进度感知熔断（5 轮软提醒 / 同点停滞 2 轮交仲裁 / 不收敛 4 轮硬停 / 12 轮安全硬顶）、用 `mmm-block`（Windows 下 `mmm-block.cmd`）脚本做硬性把关**。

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
| **2. Codex / GPT 家**（额度充裕，Cockpit Tools 本地网关 `http://localhost:60031/v1`；写用原生 `codex.exe`，严审留 `pi`） | `gpt-6.2-astra`<br>`gpt-6.2-sol`<br>`gpt-6.1-terra` | **Astra**：非 GPT 代码的**高风险安全/隐私/删除/并发终审**（始终走 `pi + pi_ro_guard.ts` 强只读隔离）与动态仲裁首选替补。<br>**Sol**：**主力写后端代码**（默认走原生 `codex.exe` 写手 + 非 `%TEMP%` 临时隔离 `CODEX_HOME` + Windows `unelevated` 沙箱 + `stdin` 传提示词，自动复用 `~/.codex/auth.json` 的 `agt_codex_*` 密钥，亦可通过 `MMM_GPT_WRITER_RUNNER=pi` 一键回切）、日常跨家审查。<br>**Terra**：**主力写前端功能与界面代码**、写文档与盘点。 | 后端实现替补：`gemini-4-neon` → `claude-sonnet-5-5`<br>日常审查替补：`grok-4.7` → `gemini-4-neon` |
| **3. Grok 家**（额度中等，`pi` `grok-pool` 走 `sub2api`） | `grok-4.7`<br>`grok-4.6` | **写测试与只读盲审**：按总管列的测试点**写测试（`--role test-writer`，默认 `--thinking medium` 防空转）**、只读异家审查（带 `pi_ro_guard.ts` 强隔离）、代码库盘点、日志筛查。（注：日常交互 `pi` 另挂有 `grok_web_search` 与 4 个 `grok_x_*` 搜索扩展，走 `mmm-block` 时因 `--no-extensions` 自动隔离。） | 写测试替补：`gpt-6.2-sol`（此时实现改派 `gemini-4-neon` 或 `claude-sonnet-5-5`） |
| **4. Claude 家**（好钢用在刀刃上，`agy`） | `claude-sonnet-5-5`<br>`claude-opus-5-5` | **Sonnet 5.5**：**前端视觉美感与设计原型对齐把关**、细腻交互精修，以及 Windows 高风险块需腾出 GPT/Grok 做强隔离双审时的独立写测试/实现角色。<br>**Opus 5.5**：**争议拍板仲裁首选**（若周额为 0% 自动切至动态独立仲裁池，不卡死）。 | 动态仲裁顺位：`claude-opus-5-5` → `gpt-6.2-astra` → `gemini-4-neon` → `grok-4.7`（自动排除写手/测试手/争议审查者及 `MMM_UNAVAILABLE_FAMILIES`） |

### Windows 平台 `risk=high` 黄金分工（强隔离双审）
- Windows 下 `agy.exe` 的 `--mode plan` 仅在提示词层约束，无工具/内核级禁写隔离，因此脚本默认**拒绝** Windows `agy` 充当严格只读 `reviewer`，且 `risk=high` **严禁使用 `--self-review`**。
- **Windows 高风险块唯一合规的全强隔离双审组合**：`claude-sonnet-5-5` 写测试跑红冻结 → `gemini-4-neon` 写实现（或二者互换，均不占用 GPT/Grok 家族）→ `pi + pi_ro_guard.ts` 下 **`gpt-6.2-astra`（安全终审）+ `grok-4.7` 双异家强隔离只读盲审**（严格满足写手、测试手、两位审查者来自 4 个互不冲突的家族且双审均为 `isolation_verified=true`）。
- **不可凑齐四家时的硬红线**：若 Claude 不可用或无法在 Windows 下凑齐「写手 + 测试手 + 2 位独立强隔离审查家族（含安全终审）」，**严禁将 `risk=high` 降级为单审或 `--self-review`**，必须立即停下向用户汇报（改由 macOS Seatbelt 沙箱补第二审、拆分高风险边界，或由用户明确决策）。

### 额度让位阈值与结构化错误码
- **一键查全四家额度与号池**：开工前运行 `mmm-block.cmd quota`（无需锁与 `coordDir`，支持 `--json` / `--no-agy`），一次看清 Gemini 4 & Claude 5.5（`agy /usage`）、Codex/GPT Cockpit 号池 5h/周剩余% 以及 Grok `sub2api` 管理员号池（通过用户级环境变量 `MMM_SUB2API_ADMIN_KEY` 鉴权，脚本派工子进程会自动剔除该管理员密钥防泄漏）。
- **< 30%（Claude 保护线，协调者开工前手动查 `mmm-block.cmd quota` / `/usage` 执行）**：暂停非必要视觉精修，额度留给 `claude-opus-5-5` 仲裁或 Windows 高风险块写测试。若 Claude 额度为 0%，设置 `MMM_UNAVAILABLE_FAMILIES=claude`（**由脚本硬执行**），`status` 与 `run` 会自动跳过 Claude 推荐独立可用仲裁者（若无独立家族则停下请用户拍板）。
- **< 20%（常规让位线，协调者开工前手动查 `mmm-block.cmd quota` / `/usage` 执行）**：自动切至第二顺位替补；若 `risk: normal` 被迫同家写测与实现，须显式传 `--allow-same-family-test --reason "<原因>"`。
- **结构化退出码（严禁把 0 退出码无额度当 PASS）**：
  - `4` = 额度耗尽/限流（`no_credits` / `rate_limit`，**不计入修复轮数**，立即换替补或向用户汇报）
  - `5` = 总时长超时（默认 `30 分钟`）
  - `6` = 进展停滞（`no_progress`，默认 `10 分钟`）或纯思考零工具空转（`thinking_runaway`，默认 `test-writer 6m` / `writer 8m` / `reviewer 10m`）
  - `7` = 认证/密钥缺失或失效（`auth`：`missing_api_key` / `invalid_api_key`，请核对 `~/.codex/auth.json` 中的 `agt_codex_*` 或 `MMM_CODEX_API_KEY`，**不计入修复轮数**）
  - `8` = 网络抖动/断连（含 TLS `close_notify` / `Upstream stream disconnected`）、上游 502/503/504 瞬态故障或并发限流（`network`：`connection` / `upstream_transient` / `concurrency_limit`；只读角色内置最多 2 次带抖动自动退避重试且每次重建只读快照与 canary，Grok 通道另带跨进程并发=1 槽位锁防撞车；连续 >=2 次自动打印冷却与候补建议并附带 Grok/GPT 号池实时诊断，**不计入修复轮数**；写手/测试手绝不自动重放）
  - `9` = 隔离边界违规（`boundary_violation`，如 `pi_ro_guard.ts` 金丝雀缺失或越界路径访问）
  - `10` = `run --role test-writer` 零写入假成功拦截（`no_worktree_change` / `test_writer_zero_writes`，**不计入修复轮数**；确需纯只读分析可显式加 `--allow-no-write`；无 Git 工作树的 `exec` 不含退出码 `10`）

> 实时额度查询与完整命令见 `references/commands.md`。

---

## 三、核心铁律（`mmm-block` v2.4.1 脚本与前置只读守卫强制执行）

1. **Windows 真实只读隔离（不造假、不降级偷放行）**
   - **`pi` 只读角色（`reviewer` / `grok-reviewer` / `arbitrator`）**：强制从受信任绝对路径加载 `scripts/pi_ro_guard.ts`（`--offline --no-approve --no-extensions -e <abs>/pi_ro_guard.ts --tools read,grep,find,ls`），工作目录指向剥离全部符号链接/重解析点与禁区路径的**临时只读快照**，启动时校验 `MMM_RO_GUARD_ACTIVE nonce=<随机串> sha256=<哈希>` 金丝雀，退出后复核工具调用记录，全过才记 `isolation_verified=true`。
   - **Windows `agy`**：默认禁止作为严格只读 `reviewer`（除非项目在 `project.json` 显式配置 `"allow_win_agy_audited_review": true`，且仍标记 `isolation_verified=false` / `isolation_level="audited_non_sandboxed"`，不可满足 `risk=high` 强隔离双审）。
   - Git 钩子（`mmm-hook` / `reference-transaction`）校验 `.coord-token`，并在 `amend-tests` 窗口打开期间硬拦截提交与分支更新。
2. **测写异家、写审异家、协调者直提交归属与高风险禁亲审**
   - 协调者直接修改工作树并 `mmm-block commit` 时，脚本自动标记 `writer_mode="coordinator_direct"` 并绑定 `coordinator_model`（默认 `gemini-4-neon`）为 `writer_model`，后续无法再由 Gemini 自己 `--self-review` 自写自审。
   - **高风险块（`--risk high`）**：严禁豁免测写异家，**严禁 `--self-review`**（无论登记还是 `merge/finish/set done` 消费侧均硬拒绝），必须有 2 份不同家族的独立子进程 `isolation_verified=true` 盲审通过记录（含至少 1 位安全终审模型）。
3. **测试先红后绿、边界自动防呆、堵死新增测试漏网、支持受控块内修订（`amend-tests`）**
   - `test-writer` 派工自动在提示词顶部注入边界前言（显式列出 `allowed.txt ∩ test_globs` 交集，禁止写生产代码、禁止在工作树建 `work/OUT.md` 等报告文件），事后仍硬校验并自动回滚越界文件；若未改动任何文件（零写入空转）且未传 `--allow-no-write`，脚本直接以退出码 `10`（`no_worktree_change`）拦截而不静默放行 `rc=0`。
   - 原生 `codex` 写手/测试手在工作树内自动分配私有 `.mmm-tmp/<run_tag>/` 临时目录并写入 `.git/info/exclude`（同步注入 `TMP`/`TEMP`/`TMPDIR`/`PYTEST_DEBUG_TEMPROOT`/`PYTHONDONTWRITEBYTECODE=1` 与 `PYTEST_ADDOPTS="-p no:cacheprovider --basetemp=..."`），彻底解决 Windows 沙箱下 `pytest` 临时目录 ACL 报错，退出后自动清理零残留。
   - `red-check` 覆盖全栈测试失败正则（Python / Vitest / Jest / Node `node --test` TAP 与 spec / Go / Rust / Maven / Gradle，亦可在 `project.json` 配 `red_check_regex`）。
   - `commit` 与 `gate` 核对自块 `base_sha` 以来**全部**新增/修改的 `test_globs` 文件，任何未冻结的新测试文件一律拦截（堵死绕过冻结漏洞）。
   - 块内确需补充/修正测试时，严禁直接删 `frozen-tests.json`：走 `amend-tests <块> --reason "..."` 打开修订窗口（期间禁止 `writer/commit/review-pass/merge/finish/done`）→ 修改测试 → `red-check <块> --verify-red-on <旧SHA> -- <命令>`（在隔离快照上跑红，零污染工作树）→ `freeze-tests <块>`（旧映射归档到 `bak/frozen-tests.vN.json`，保持扁平 `frozen-tests.json` 兼容钩子，更新 `frozen-meta.json` 摘要使旧版盲审自动失效）。放弃修订可运行 `amend-tests <块> --abort`。
4. **严格盲审凭据 + 结构化 `FAIL` 判定 + 同 SHA 防重掷骰子洗白 + R1/R2 上下文自动注入**
   - `review-pass` 与消费侧同时强校验 `run_id` 配对、`final_status=="ok"`、`reason=="normal"`、`review_verdict=="PASS"`、`isolation_verified==true` 及 `frozen_digest` 一致。
   - **只读沙箱边界自动防呆**：所有只读角色派工（`run` 与 `exec`）自动在提示词顶部注入标准只读沙箱边界提醒（`run` 的脱敏快照还会附带顶层文件清单），从源头防止模型 `ls ..` 误触发越界；`project.json` 默认严格零容忍（可选配置 `"allow_soft_ls_probe": true` 仅对非高风险 `pi` 审查员放宽至最多 2 次已被 `pi_ro_guard.ts` 预拦截的纯祖先相对路径 `ls ..`）。
   - **结构化 `VERDICT: FAIL` 裁决（取消死板词表误杀）**：独立行 `VERDICT: FAIL`（自动剥离 Markdown 代码块引用防劫持）只需包含至少 1 处具体 `文件:行号`（兼容 `a.py:12` / `a.py：12` / `a.py:L12` / `a.py#L12` / `` `a.md` 第 12 行 `` / `a.py (line 12)`）及 >=20 折叠字符的实质缺陷说明即判有效 `FAIL`（并计入连续/累计 FAIL 熔断预算）；原「契约/不变量 + 运行期后果」提示模板仍保留在审查提示词中，并在审计日志记录 `review_evidence_grade`（`strong`/`structural`/`weak`）。缺少 `文件:行号` 或空话否定仍判 `INVALID`（`fail_missing_file_line` / `fail_body_too_short`）。
   - **同 SHA 防重掷骰子洗白**：凡同一 `head_sha` 出现过原始 `VERDICT: FAIL`（`raw_review_verdict=="FAIL"`，含旧日志 `review_verdict=="FAIL"`），`review-pass` 与 `merge`/`finish`/`done`（含合并提交第二父提交）均硬拒绝原地重跑刷 `PASS`——必须修改代码提交新 SHA，或先对同一 SHA 完成一次有效、独立家族、通过隔离验证的 `arbitrator` 仲裁解锁（注：当前仲裁解锁校验 `ARBITRATION:` 标记、家族独立性与只读隔离，不语义解析仲裁立场）。
   - **R1 基线导航 & R2+ 增量聚焦审查**：R1 首审自动注入脱敏的 `base_sha..head_sha` 变更文件清单、基线 diff（触碰受保护路径时自动整段脱敏省略不中止审查）与宿主门禁摘要，并明确要求区分 **`BLOCKING`**（生产可达缺陷/安全/不变量违规，须一次性列全）与 **`ADVISORY`**（非阻塞建议）；R2+ 自动注入校验过 `out_sha256`（防同名 `--out` 覆盖污染）的同家族上轮 `FAIL` 报告与增量 diff，规定新增 `BLOCKING` 缺陷必须提供**生产可达调用路径与代码证据**，理论/假设或未触及的旧代码建议一律归 `ADVISORY`（非阻塞）。审查派工建议省略 `--out` 或使用带轮次/run_id 的独立文件名。
5. **进度感知熔断、孤儿回收与防死循环闸门（覆盖 `writer` 与协调者直提交，不误杀正常收敛修复）**
   - **三层渐进式熔断（看「有没有在收敛」，不搞小死数频繁打断）**：
     1. **软提醒不打断**：有效修复满 **5 轮**（或裸提交满 **10 次**）时，仅在 `stderr` 打印 `[软提醒]` 进度提示，只要仍在持续收敛就**自动继续推进**，绝不强行停机打扰用户。
     2. **真卡死才交独立仲裁（同点停滞 2 轮 / 连续 2 次 `gate` 失败）**：脚本自动持久化每次审查 `FAIL` 的 `review_file_line_refs` 缺陷指纹（支持章节标题与 `- **BLOCKING**` / `**ADVISORY [LOW]**` 等行内单条作用域切分，避免建议项泄漏进阻塞统计）并按 SHA 聚合多审查员裁决（同一 SHA 任一审查 `FAIL` 不受另一审查 `PASS` 覆盖）；仅当连续 **2 个修复 SHA 在同一 `文件:行号` 或同一文件未缩减缺陷数停滞**，或连续 **2 次 `gate` 失败** 时，才锁定并要求跑通一次有效独立隔离 `arbitrator`（支持 Plain 与 Markdown 包裹及白名单修饰词如 `**ARBITRATION RULING: APPROVE_DIRECTION**`、`ARBITRATION DECISION:`、`ARBITRATION VERDICT:`、`ARBITRATION RESULT:`、`仲裁结论/裁决/结果：...`，拒绝模板占位符 `|` / `<...>`、空结论与代码块内伪造标记；手工 `note` 无法解锁）。若问题持续向不同模块收敛递减（如 `3 -> 2 -> 1`），**不会**触发机械式仲裁！
     3. **不收敛连败 4 轮硬停 & 高安全硬顶**：若连续 **4 个修复 SHA** 缺陷数未缩减或反复回潮至历史已见 `文件:行号`（`non_converging_streak >= 4`），或触及高安全防失控硬顶（**12 轮有效修复** / **18 次裸提交**），立即硬停向用户汇报拆块或拍板。
   - **瞬态故障零扣轮 & 精确轮次归属**：因 `quota`、`auth`、`network`（含 `concurrency_limit`）、`interrupted`、`orphaned` 失败的 `writer` **与 `reviewer`** 退出均**不计入有效修复轮数**；合并后的集成 `gate` 与纯 `base_sha` 基线 `gate` 不虚增修复轮数；`status` 检测到已合并但仍为 `in_progress` 的块会主动提醒执行 `finish` 收尾（不自动改状态）。
   - **孤儿 `spawn` 预防与回收**：`run`/`exec` 异常中断时 `finally` 自动补写 `exit` 并收口 Orca 看板；历史被强杀遗留的死亡孤儿 `spawn` 会在 `status` 中只读提示，可执行 `mmm-block status --reap-orphans [块名]` 幂等回收。
   - **一次性续杯**：经用户明确批准后，可在 `run` / `commit` 加 `--override-round-cap --reason "<批准说明>"` 扩展 `+4` 轮（有效修复 `12 -> 16`、裸提交 `18 -> 22`、不收敛上限 `4 -> 8`；单块最多使用 1 次，严禁无限续杯）。

---

## 四、标准工作流（对应 `mmm-block.cmd` 命令）

1. **随时看全貌（`status`）**：开工、断点续传或排查卡点前先跑 `mmm-block.cmd status [块名]`，一眼看清锁持有者、轮次预算、冻结/修订状态、门禁与盲审缺口、可用独立仲裁者及下一步可执行命令。
2. **首次接入与持锁建块（`init` / `lock` + `new`）**：`init` 一键配目录/钩子/基线；`lock <协调者>` 持锁；`new <块> --branch <分支> --base integration [--risk normal|high]` 建独立工作树（自动记录不可变 `base_sha`）。
3. **测试先红后冻结（`test-writer` + `red-check` + `freeze-tests` / `no-tdd`）**：Grok 4.7（默认 `medium`）写测 → `red-check` 验证真跑红 → `freeze-tests` 锁定（块内补测走 `amend-tests` + `red-check --verify-red-on <旧SHA>` + `freeze-tests`）。
4. **实现与提交（`writer` + `commit`）**：后端派 `gpt-6.2-sol`，前端派 `gemini-4-neon` 或 `gpt-6.1-terra`；统一走 `commit` 提交（受进度感知熔断：5 轮软提醒 / 同点停滞 2 轮交仲裁 / 不收敛 4 轮硬停 / 12 轮与 18 次安全硬顶，及冻结测试全量检查约束）。
5. **门禁 + 强隔离异家盲审 + 一键收尾（`gate` + `reviewer` + `review-pass` + `finish`）**：先 `gate --full` → 派强隔离 `reviewer`（输出 `VERDICT: PASS` 或结构化 `VERDICT: FAIL`，硬性要求至少 1 处精确 `文件:行号` 与 >=20 折叠字符实质缺陷说明，并推荐补齐契约/不变量与运行期后果三要素）→ `review-pass` 核验登记 → `finish [--ff-main]` 原子合入与失败自动回滚。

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
   - `exec` 无需锁、无需 `coordDir`、不建分支，只读角色在全平台统一强制使用 `pi + pi_ro_guard.ts` 前置只读守卫（拒绝无前置守卫的 `agy`；白名单仅放行 `--cwd` 与独立单次 prompt 子目录；硬拒以 `$HOME` 或其祖先目录作只读 `--cwd`；覆写已有 `--out` 前加锁校验并自动备份至普通目录 `<out_dir>/bak/`；不建 Git 快照亦不附加 macOS Seatbelt）、双轨防思考空转看门狗与结构化退出码（`4`/`5`/`6`/`7`/`8`/`9`），且严禁冒充常规块的 `review-pass` 凭据。
2. **职责互补与仓库适配**
   - **总管（`coordinator` · `gemini-4-neon`）**：先对齐方案、查四家实时额度、按零文件碰撞拆块、拉起 Swarm 看板与 `monitor`。
   - **常规仓库**：Swarm 模块负责人直接驱动 `mmm-block.cmd new / run / red-check / freeze-tests / commit / gate / review-pass / finish`，用 worktree 实现物理隔离。
   - **受限仓库（禁止私自建分支/自动提交）**：主工作区严格按零重叠文件分片 + `mmm-block.cmd exec` 多模型直调（Grok 写测跑红 → GPT/Gemini 分片跑绿 → `exec --role reviewer` 强只读隔离盲审 + `@verifier` 全量门禁复核）。

---

## 六、Orca 可视化指挥大厅协同（Orca × Multi-Model-Mode 双通道模式）

本机安装了 Orca 桌面端（ADE）时，采用 **「Orca 当可视化指挥大厅，`mmm-block` 当底层铁律引擎」** 的双通道模式，消除后台派工黑盒且不牺牲任何安全隔离与 TDD 铁律：

1. **通道 1（默认主力 · 正式开发/高风险变更）：`mmm-block` + Orca 实时透屏看板**
   - `mmm-block run` 与 `mmm-block exec` 支持 `--orca-ui` / `--no-orca-ui` 与环境变量 `MMM_ORCA_UI=auto|on|off`（默认 `auto`：本机检测到 Orca 运行中自动开启，测试/CI 或未开 Orca 自动静默跳过）。
   - **安全与单窗格机制**：引擎在拉起 runner **之前**同步写入首条 `start` 事件；运行期的过程事件经有界非阻塞队列由后台线程写入，两者都不占用看门狗循环。写入的只有脱敏、剥离 ANSI/控制字符后的白名单事件，落在私有目录 `%LOCALAPPDATA%\mmm-live-ui`。不读原始日志/stderr/out；拒绝与 cwd、工作树、输出目录以及已匹配的 Orca worktree 重叠的 UI 目录；拒绝 symlink/junction。链接检查是单机同用户场景下的尽力防护，**不防御同一用户的进程并发替换目录**。自定义 `MMM_ORCA_UI_DIR` 时，须由用户保证它不在任何工作树内。对 Orca 已注册的 Worktree 及其子目录复用同一个 `MMM Live` 窗格；规范观测目录建立失败时本次不建窗，宁可不显示也不重复开窗。最终裁决只在引擎写完正式 `exit` 之后发布，且保证是该 run 的最后一条事件（未注册的临时目录不会投屏到无关项目窗格）。
   - **完全 fail-open**：Orca 未启动、超时、报错或关闭窗格绝不影响 `mmm-block` 退出码、只读沙箱隔离或审计凭据；`finish` 时单向尽力同步 `completed` 状态提示。
   - 若想让 `mmm-block new` 建的外部 Worktree 显示在 Orca 侧边栏，可对目标仓库执行一次：`orca repo set --repo <仓库> --external-worktree-visibility show`。
2. **通道 2（探索调研/多模型赛马/中途交互引导）：Orca 原生 Worker**
   - 不需要走 TDD 冻结或正式盲审的开放调研、多方案赛马对比或需人工中途插嘴纠偏的任务，可直接用 `orca orchestration worker-start --agent codex` / `--agent grok` / `--agent pi --model grok-pool/grok-4.7 --effort high` / `--agent antigravity` 在 Orca 里开原生结构化 Chat Worker。
   - **安全红线**：Orca 原生 Worker 与 `mmm-block exec` 均**严禁**冒充 `mmm-block` 正式块审（`review-pass`）或高风险双盲审凭据；不建议把 Astra/Sol/Grok 拆成多个常驻 Bot 拉群（易记忆污染且缺失只读隔离与硬门禁），如需远程通知/审批入口最多仅保留 1 个总管 Bot。

---

## 七、本机通用安全禁令（加项目级 `project.json`）

1. **禁止扫家目录**：严禁对 `~` / `$HOME` 整体执行递归扫描（`Get-ChildItem -Recurse`、`find`、`rg`、`du`）；严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 及 iCloud 目录。
2. **禁止直接删除**：严禁直接对已有文件执行 `Remove-Item`、`rm`、`del`、`rmdir /s`；删除或替换任何文件前，必须先移动到备份目录（如 `bak/` 或 `~/Backups/`）。
3. **禁止私自 `git push`、改远端、装系统级软件或改系统代理**。
4. **项目专属配置**：各项目的 `forbidden_files`、`gate_commands`、`extra_gates`、`protected_path_regex`、`red_check_regex`、`coordinator_model`、`allow_win_agy_audited_review` 均写在 `<coordDir>/project.json` 中，由 `mmm-block` 自动读取执行。
5. **沟通说大白话**：向用户汇报时一律用大白话讲清楚「做了什么、结果怎样、下一步干嘛」，不堆砌内部黑话。
