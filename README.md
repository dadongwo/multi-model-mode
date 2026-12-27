# Multi-Model Mode (`v2.9.0`)

跨平台（Windows / macOS / Linux）多模型工程协作框架与把关脚本，采用 **「Orca 按需并行写活 + 产品体验验收 + `mmm-block` 硬验货」** 的 **Orca-First 单入口协同**（以 **Orca Antigravity Chat `agy acp`** 为默认主控驾驶舱，三档路由 `Fast Lane` / `Armored Normal` / `Armored High`），配合 `agy 1.6.3+`、原生 Codex CLI (`codex 0.179.0`)、Pi (`pi 1.11.0`)、Grok CLI (`grok 1.0.116`) 与 Orca (`1.4.319+`) 使用，强制落实：

- **Orca 按需并行、产品体验闭环与共享避坑黑板（v2.9.0）**：支持无重叠多块/冻接口前后端按需并行派发多个 Orca worker（不写死并发量，用户可见层单一主创防散架，单卡 GPU 与 `finish` 串行；`cmd_new` 自动将块级基线快照 `base-baseline.json`/`base-baseline-ids.txt` 哈希写入审计 `new` 事件，块内 `gate` 验签比对防误报且防篡改）；网站/游戏/视频类任务强制开工前锁 5 秒看懂与参考场次表、中途验小样、`finish` 前走无剧透独立体验验收（与代码盲审解耦）；跨工人环境坑同步 `<coordDir>/ENV-NOTES.md`（`status` 自动提示）；`mmm_live_view.py` 默认 `--idle-exit 180` 自动退出防进程残留；`events.jsonl` 补齐 `O_NOFOLLOW`/尾部 LF 校验/`fsync` 与共享读锁、`.state` 追加补齐 `O_NOFOLLOW` + `fsync`、`gates/*.json`/`red-check.json`/`no-tdd.json` 全走原子写并内置精确偏移 NUL 断电损坏 fail-closed 诊断；Windows 快照跳过易与 `unelevated` 沙箱冲突的 DOS `S_IREAD` 属性并准确归类 ACL 拒读（码 `2` 零扣轮），同时精确核验 Orca dispatch 身份、工作树冲突与 `effective`/`requested` 模型来源。

- **四家最新模型分级与原生 Codex 混合双轨**：Gemini 4 分级（`gemini-4-neon` 均衡总管主力 + `gemini-4-carbon` 深度替补 + `gemini-helium` 极速轻量首选 / `gemini-4-hydrogen` 旧版极速替补，专供 Swarm `monitor` 盯盘、薄桥接、快速检索与常规轻量执行，二者均显式排除出 `high_risk_reviewers`；移除已下线 `gemini-4-argon`）；GPT 引入新旗舰 `gpt-6.3-astra` 担纲高风险安全盲审与核心架构实现，`gpt-6.2-sol` 走原生 `codex` 写日常后端；Claude 5.5（`claude-sonnet-5-5` / `claude-opus-5-5`）额度充裕时积极担纲 TDD 写测、视觉精修与三家交叉辩论仲裁；Grok 4.7 卸下日常杂活，专职联网/X 实时调研与高风险独立第二审。
- **专职 Grok 只读联网/X 调研通道（`mmm-block exec --role researcher`）**：仅开放于独立无 Git 事务的 `exec`（`run` 与 `review-pass` 硬拒），仅限 Grok 模型，强制校验 `~/.pi/agent/extensions` 及 `grok-search.ts`/`grok-x-search.ts`（含伴随 `.mjs`/`.json`）均为非符号链接/非联接点普通文件后，在 `pi_ro_guard.ts`（`search=1` 金丝雀校验）只读沙箱下放行 5 个 Grok 搜索工具且严禁偷带路径参数；所有 **Pi** 离线代码盲审强制 `MMM_RO_ALLOW_SEARCH=0` 与 `search=0` 双重封死（`isolation_verified=true`）。
- **`mmm-block` 统一四家额度查询与原生 Codex OAuth 支持（v2.8.0）**：单条只读命令并发汇总 Gemini 4 & Claude 5.5（原生 `agy usage --json`，显式识别 `disabled` 5h 窗口，单调总截止 `45s`）、Codex/GPT（原生模式优先读取 Orca 托管官方 OAuth 账号列表 `orca_native_oauth` / `codex_native_oauth`，代理模式诚实识别 `external_proxy` / `API_KEY` / `remote_lan`）、Grok `sub2api` 管理员号池（自动抑制过期账期百分比与陈旧重置日、超过 24h 告警并同步展示限流/过载/暂停解封时间）。
- **原生 Codex OAuth 零复制直连 + 可信网关单快照凭据绑定（v2.8.0）**：当 `pi` 仅留 Grok 且本机使用 Orca 原生 Codex OAuth 时，GPT 写手与只读盲审/仲裁自动直走原生 `codex.exe`（直指原 `CODEX_HOME` + `-c` 传参，绝不复制 `auth.json` 防一次性 refresh token 互踢；盲审在脱敏只读快照上跑 `--sandbox read-only` 记 `codex_ro_sandbox`）；网关/代理模式仍按 `MMM_CODEX_BASE_URL` → `~/.codex/config.toml` → 默认值解析并执行单快照凭据-目标绑定与版本核验（`gpt-6.3-astra` 要求稳定版 `codex >= 0.177.0`，受信任 npm 原生二进制自动回落）。
- **结构化仲裁语义、高风险禁豁免与统一退出码审计（v2.7.0）**：`ARBITRATION: OVERTURN`（拒示例标题、示例正文与单行冲突 token）为唯一同 SHA `FAIL` 解锁裁决，要求全日志唯一 `spawn`/`exit`、`input_sha==head_sha`、`frozen_digest` 一致及与 `spawn.dispute_run_ids` 匹配的非空覆盖集，`UPHOLD/REWORK/APPROVE` 仅允新 SHA 修复，`REJECT/STOP/BLOCK/ESCALATE` 永久硬停且不可 `--override-round-cap`；`merge`/`finish`/`done` 强制校检 `gate_arbitration_latched` 与停滞锁（直接 `set done` 亦加独占锁）；`integration` 为保留名禁止建块，`risk=high` 硬禁止 `no-tdd` 且强制本块独占 `--full` 门禁（校验 `block` 与 `gate_scope`）；`select_arbitrator()` 按隔离能力在 Windows 与无 Seatbelt Linux 下自动排除无沙箱 `agy`（`claude`/`gemini`）；`run` 与 `exec` 所有退出路径经统一构建器落盘 `rc == cli_rc`、`proc_rc` 与 `will_retry`。
- **测写异家、写审异家、高风险四家强隔离双审（含 Grok 熔断自愈例外）**：防止同家自写自审；高风险块严禁 `--self-review`，Windows 下默认要求四家全强隔离双审组合（如 `gpt-6.3-astra` + `grok-4.7`），仅当本仓受审计 `events.jsonl` 确认 Grok 连续失败触发熔断且块内无 GPT 写测史时，允许启用 `gpt-6.2-sol --review-lens adversarial-security` 替补第二审（否则凑不齐即硬停汇报，绝不降级单审）。
- **先红后绿 + 冻结闭环 + 零写入防空转 + 受控块内补测**：先写测试真实跑红并冻结 SHA256；`test-writer` 零写入假成功拦截（退出码 `10`）；支持 `amend-tests` + `red-check --verify-red-on <旧SHA>` 在隔离快照上合规补测并作废旧审查票。
- **Windows 双轨只读隔离与 `exec` 安全发布**：① **Pi 前置守卫轨**（Grok 全只读角色及配置了 Pi GPT 渠道的机器）：强制挂 [pi_ro_guard.ts](skills/multi-model-mode/scripts/pi_ro_guard.ts) 前置路径/符号链接/NTFS 联接点拦截 + 脱敏只读快照 + 随机 `nonce` / `search=0|1` 金丝雀（`isolation_verified=true`，缺失即退码 `9`）；② **原生 Codex 只读沙箱轨**（本机 `pi` 仅留 Grok 且启用原生 Codex OAuth 时的 GPT `reviewer`/`arbitrator`）：在脱敏只读快照上跑 `codex exec --sandbox read-only`（记 `isolation_level="codex_ro_sandbox"`，Windows 无 Seatbelt 下如实记 `isolation_verified=false`，无前置路径守卫，审查陌生不可信第三方仓库优先派走 Pi 前置守卫的 `grok-4.7`）。`mmm-block exec` 全平台拒绝无守卫 `agy`，覆写 `--out` 前先绑定目录再加目录级发布锁并自动备份至 `bak/`（POSIX `dir_fd` 原子重命名 / Windows 非可删内核目录句柄防改名替换）。
- **严格盲审凭据 + 同 SHA 防洗白 + R1/R2 阻塞/建议分级注入**：结构化 `VERDICT: FAIL` 自动持久化 `review_file_line_refs` 缺陷指纹（支持无后缀脚本路径如 `scripts/mmm-block:6603` 并剥离 URL 误匹配）；同 SHA 出现过 `FAIL` 禁止原地重跑刷 `PASS`；R1 自动注入基线清单、脱敏 diff 与 `BLOCKING` / `ADVISORY` 分级要求，R2+ 注入核验过哈希的同家族上轮报告，要求新增 `BLOCKING` 必须具备生产可达证据、理论假设归 `ADVISORY`。
- **Orca 1.4 实时透屏、非对称未读提醒与智能能力路由**：开着 Orca 桌面端时自动将脱敏后的白名单过程事件投屏到 `MMM Live` 单窗格；正式块出现已核验盲审 `FAIL` 或越界违规时，零额外子进程附带 `--unread` 未读红点提醒（支持 `MMM_ORCA_ATTENTION=off` 静音，绝不自动发 `--read` 或擅自开关 IDE 标签页/仓库配置）；内置 Orca 1.4 能力路由矩阵（浏览器批注、端口巡检、后台桌面操控、历史会话检索、按需 Diff/行号跳转），完全 fail-open。
- **进度感知熔断与结构化退出码**：取消低阈值小死数打断，改为看「是否仍在收敛」——有效修复 **5 轮软提醒**不打断、**12 轮安全硬顶**（裸提交 **10 软提醒 / 18 硬顶**）；仅当连续 **2 个 SHA 同点停滞** 或连续 **2 次 `gate` 失败** 才交独立仲裁（兼容 Markdown 包裹 `ARBITRATION:` 标记）；连续 **4 个 SHA 不收敛或回潮** 触发硬停机；`writer` 与 `reviewer` 瞬态错误（`4`/`7`/`8`）均零扣轮，连续 `>=2` 次瞬态失败自动附带号池实时诊断；一次性 `--override-round-cap` 扩展 `+4` 轮（单块限 1 次）。

---

## 目录结构

```text
multi-model-mode/
├── skills/
│   └── multi-model-mode/           # Antigravity Skill 本体（安装到 ~/.gemini/config/skills/multi-model-mode）
│       ├── SKILL.md                # 核心协作协议（v2.9.0 · Orca-First 精简版，<=75 行）
│       ├── agents/openai.yaml      # 元数据声明
│       ├── config/models-policy.json # 四家路由、Codex 网关、默认思考档、看门狗与进度感知熔断策略
│       ├── references/commands.md  # Windows PowerShell & Bash 完整命令参考
│       ├── scripts/
│       │   ├── mmm-block           # 主控把关脚本（Python 3）
│       │   ├── mmm-block.cmd       # Windows 包装入口
│       │   ├── mmm_v2.py           # 核心模块（策略、流解析、Codex 网关、快照、看门狗、进度感知预算、仲裁）
│       │   ├── mmm_quota.py        # 统一四家额度与号池只读查询及冷却诊断模块（agy + Cockpit + sub2api）
│       │   ├── mmm_orca.py         # Orca Live-UI 实时透屏桥接模块（fail-open）
│       │   ├── mmm_live_view.py    # Orca 终端透屏渲染器
│       │   ├── mmm_retire.py       # 测试退役 / XPASS 核验模块
│       │   ├── pi_ro_guard.ts      # Pi 前置只读路径 / 联接点 / 工具守卫扩展
│       │   ├── hooks/              # Git 守卫钩子（mmm-hook / reference-transaction）
│       │   └── tests/              # 496 条标准库离线回归测试（13 个测试套件）
│       │       ├── test_mmm_block.py
│       │       ├── test_mmm_orca_and_exec.py
│       │       ├── test_mmm_p0p1_upgrade.py
│       │       ├── test_mmm_codex_cockpit.py
│       │       ├── test_mmm_polish_cleanup.py
│       │       ├── test_mmm_quota.py
│       │       ├── test_mmm_v24_budget.py
│       │       ├── test_mmm_v241_hotfix.py
│       │       ├── test_mmm_v25_models_and_researcher.py
│       │       ├── test_mmm_v26_orca_attention.py
│       │       ├── test_mmm_v27_hardening.py
│       │       ├── test_mmm_v28_upgrade.py
│       │       └── test_mmm_native_codex_oauth.py
│       └── templates/              # BRIEF / HANDOFF / project.json 模板
├── rules/
│   └── machine-safety.md           # 全局常驻安全禁令与任务分流规则（安装到 ~/.gemini/config/rules/machine-safety.md）
├── sync.ps1                        # Windows 一键安装 / 反向拉回更新 / 隐私扫描 / 全量回归测试
└── sync.sh                         # macOS / Linux 同步与全量测试脚本
```

---

## 快速开始与日常维护

### Windows (PowerShell)

```powershell
# 1. 安装到本机 Antigravity 目录（自动先备份旧版到 ~/Backups/，同步创建 ~/.agents/skills/multi-model-mode 目录联接避免漂移，并安装 Git 守卫钩子）
.\sync.ps1 install

# 2. 运行全量 496 条标准库离线回归测试（自动隔离临时 MMM_ORCA_UI_DIR 与 MMM_TEST_MODE=1，零污染本机 Orca watches）
.\sync.ps1 test

# 3. 本机调优 Skill 或规则后，反向拉回本仓库准备提交（自动做隐私/密钥扫描）
.\sync.ps1 pull-local
git status && git diff
```

### macOS / Linux (Bash)

```bash
chmod +x sync.sh
./sync.sh install
./sync.sh test
./sync.sh pull-local
```

### 日常开工常用命令

```powershell
$MMM = "$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"

# 1. 一键查四家实时额度与号池明细（无需锁与 coordDir）
& $MMM quota
& $MMM quota --no-agy   # 仅查 Codex + Grok 号池（秒出）
& $MMM quota --json     # JSON 结构化输出

# 2. 首次接入项目仓库
$env:MMM_COORD_OWNER = "main-coord"
& $MMM init --coord-dir "$HOME\coord\<项目名>" --gate-cmd "python -m pytest -q"

# 3. 随时查看块状态、轮次预算与下一步建议命令
& $MMM status
```

详细命令说明见 [references/commands.md](skills/multi-model-mode/references/commands.md)，完整协作协议见 [SKILL.md](skills/multi-model-mode/SKILL.md)。

---

## 依赖环境

- **Python 3.10+**（纯标准库，无需安装 `pytest` 或第三方依赖）
- **Git 2.30+**
- **Node.js 22+**（运行 `pi_ro_guard.ts` 与相关测试）
- 可选运行器：
  - `agy`（Gemini / Claude）
  - `codex`（自动支持 **Orca 原生 Codex OAuth** 与 Cockpit Tools 本地网关双模式）
  - `pi`（本机推荐专管 Grok `grok-pool`；如另配 GPT 渠道亦支持 GPT 强隔离只读审查，支持 `MMM_PI_GPT_PROVIDER` / `MMM_PI_GROK_PROVIDER` 自定义 provider）
  - Orca Desktop（推荐主入口：内置 Antigravity Chat、原生多账号管理、Worktree 编排、浏览器 Design Mode 与 `MMM Live` 实时透屏）

> **跨 CLI 规则边界提示**：`rules/machine-safety.md` 包含协调者总管调度规则，仅安装给主控入口（`~/.gemini/config/rules/`），**不要整份复制到 `~/.codex/AGENTS.md` 或 Pi/Grok 全局规则中**，以免子智能体误触发总管套娃；若平时会在 Orca 里直接开 Codex 对话或用 `/orchestration` 派 Codex 干活，仅建议在 `~/.codex/AGENTS.md` 写入精简的 3～4 行纯安全底线（禁扫家目录隐私目录、禁直接删文件须先备份、禁私自 push/改远端/装软件改代理）。

---

## 更新日志

### v2.8.0 (2026-12-22)
- **Grok 上游熔断自愈与高风险 GPT-first 替补双审（WS1）**：新增策略配置 `families.grok.circuit_breaker`（连续 `2` 次非重试块级 Grok `network`/`quota` 失败开启 `300s` 冷却，任意 Grok `ok/normal` 立即复位）；仅当 `spawn` 时刻从受审计 `events.jsonl` 重建有效熔断开启证据、且块写手/测试手均无 `gpt` 家族时，允许高风险块以 `gpt-6.3-astra` + `gpt-6.2-sol --review-lens adversarial-security` 组成「不同模型 + 对抗安全视角」强隔离双审（准入证据落盘至 `spawn`/`exit`/`review-passes.json`，冷却过期后不作废已准入票据；`grok-circuit.json` 仅为提示缓存且严禁通过 `--out`/`--audit-log`/`mmm-block log` 篡改）。
- **`config.toml` 单快照 `experimental_bearer_token` 凭据绑定、`external_proxy` 探针与直提交作者归属（WS2）**：`resolve_codex_api_key()` 新增第 4 顺位从 `~/.codex/config.toml` 当前选中 provider 读取 `experimental_bearer_token`，并经 `resolve_codex_dispatch_credentials()` 单快照原子完成解析与绑定（防 TOCTOU，且 `codex_config_toml` 凭据无论是否 loopback 均严格校检 `canonical_destination` 匹配）；`mmm_quota.py` 在无本地 Cockpit 采样且命中非默认本地代理端口时诚实报告 `gateway_mode="external_proxy"`；`mmm-block commit`（含 `--retire-list`）新增 `--writer-model` 与 `MMM_COORD_MODEL` 归属优先级及 `git add` 前测写异家硬拦截（`--allow-same-family-test` 仅限 `risk=normal`）。
- **Orca 非对称未读提醒扩容（WS3）**：`_needs_attention()` 与 `OrcaLiveSession.finish()` 在既有盲审 `FAIL` 与越界码 `9` 基础上，新增对正式块 `reason=="quota"` 与独立隔离仲裁硬停（`REJECT`/`STOP`/`BLOCK`/`ESCALATE`）的零额外子进程 `--unread` 提醒（继续严守不发 `--read` 与歧义工作树保护）。
- **Orca-First 精简协议与规则瘦身（WS4）**：以 Orca Antigravity Chat 为唯一主控驾驶舱，将 `SKILL.md` 控制在 `<=135` 行、`rules/machine-safety.md` 控制在 `<=22` 行（当前 14 行），确立 `Fast Lane` / `Armored Normal` / `Armored High` 三档路由、上下文压缩后先跑 `status` 习惯，以及 Fast Lane 高频 Orca 实战套路（孤岛 `--worktree new-child` 多模型赛马、`--keep-open` + `--interrupt` 纠偏、浏览器 Design Mode + `tab annotations` 定向改 UI、常规审修 1～3 轮请人拍板、Handoff 移交 + Checkpoints 回退与废弃 worktree 清理）；同步更新 `references/commands.md` 与 `agents/openai.yaml`。
- **原生 Codex OAuth 零复制直连、只读盲审与 Orca 账号额度视图**：支持脱离 Cockpit 代理直接复用 Orca 原生 Codex OAuth（直指原 `CODEX_HOME` + `-c` 传参，绝不复制 `auth.json` 避免一次性 refresh token 互踢；日志自动脱敏 JWT/refresh_token）；当本机 `pi` 仅留 Grok 时，GPT `reviewer`/`arbitrator` 自动在脱敏只读快照上跑原生 `codex exec --sandbox read-only`（如实记录 `isolation_level="codex_ro_sandbox"` 并被 `review-pass` 与高风险双审/仲裁核验接受）；`mmm_quota.py` 新增 `orca_native_oauth` / `codex_native_oauth` 原生账号展示；修复 Windows 旧版 Desktop 符号联接路径下的 npm 原生 `codex.exe` 自动回落。
- **「Orca 管写活，`mmm-block` 管验货」分工与全档位防漏传归属加固**：写活层（探索、赛马、先红写测、业务实现）统一优先派 **Orca 原生 worker**（`--environment local --agent antigravity --model claude-sonnet-5-5` / `--agent codex`）进 `mmm-block new` 建好的 worktree 干活（实时对话可见、支持 `--interrupt` 中途纠偏、吃满 Orca 5 Codex + 3 Antigravity 多账号自动切号）；验货层（`red-check`、`freeze-tests --test-writer-model|--coordinator-direct`、`commit --writer-model|--coordinator-direct`、`gate`、脱敏只读快照盲审 `reviewer`/仲裁、`review-pass`、`finish`）与 Grok 调研一律死守 `mmm-block`，无论 `risk=normal` 或 `risk=high`，无合格 `mmm-block run` 写测/写码记录时一律禁止静默兜底与 `note` 绕过，并新增 `--orca-dispatch <dispatch_id>` 自动调 Orca CLI 反查核验工作树与真实 agent/model（杜绝误标与跨块重放）；`sync.ps1` / `sync.sh` 安装时自动将 `~/.agents/skills/multi-model-mode` 联接至 `~/.gemini/config/skills/multi-model-mode` 杜绝双目录漂移；新增 `test_mmm_v28_upgrade.py`（30 条）与 `test_mmm_native_codex_oauth.py`（34 条），全量 **496 条**标准库离线回归测试全绿（在安装目录直接跑亦自动跳过仅源仓库存在的文档/同步脚本用例实现零失败）。

### v2.7.0 (2026-12-18)
- **Gemini 极速轻量档升级（`gemini-helium`，`agy 1.6.0`）**：`models-policy.json` 与 `mmm_v2.DEFAULT_POLICY` 将 `gemini-helium` 提升为 `families.gemini.fast` 与 `routing.swarm_monitor` 第一顺位（`gemini-4-hydrogen` 保留为旧版极速替补，二者均显式排除出 `high_risk_reviewers`），`model_family()` 同步支持 `helium` 缩写与 `gemini-helium-xhigh` 等 effort 后缀规范化。
- **Codex / GPT Pi 网关动态解析、凭据-目标绑定与原生版本核验**：支持按 `MMM_CODEX_BASE_URL` → `~/.codex/config.toml` 当前 `model_provider` → 策略默认值解析（含 Python 3.10 单/双引号安全 TOML 回退）；严验 URL/Host 合法性（拒 userinfo/query/fragment/`0.0.0.0`/link-local/IPv6-mapped/zone-ID/公网明文 HTTP，错误消息不回显原始 URL）并在原生 `codex` 与 GPT `pi` 两条路径全量执行先验绑定（缺失/非法/未信任目标一律 `auth/untrusted_codex_gateway` 退码 `7`）；`unpriv_runner_env()` 剥离 `OPENAI_BASE_URL`/`OPENAI_API_KEY`/`MMM_CODEX_API_KEY`；`MMM_CODEX_BIN` 强制原生可执行文件校验，`gpt-6.3-astra` 严格校检锚定稳定版 `codex >= 0.177.0`（支持受信任且排除仓库目录树的 npm 原生二进制安全回落，不执行 `.cmd`、不扫 Desktop alpha 目录）。
- **`mmm_quota.py` 三通道并发与真值修复**：切至原生 `agy usage --json`（超时强制终止进程树）并正确渲染 `disabled` 5h 窗口（不再误报 `100%`/`?%`），三通道 `ThreadPoolExecutor` 共享单一 `45s` 单调截止时间（含 HTTP 响应截止读保护）；Codex 号池诚实区分 `API_KEY` 模式库存/用量/未采样百分比/未探测认证及 `untrusted`/`invalid` 网关模式；Grok 号池抑制过期账期百分比与过去重置日、超过 24h 告警，保留独立 `weekly_exhausted` 布尔标记并在 `min(max(blockers))` 中避免短时限流掩盖周额耗尽。
- **结构化仲裁、门禁归属与高风险禁豁免加固**：引入 `parse_arbitration_decision()`（拒示例标题/示例正文与单行冲突 token）与 `SCHEMA_VERSION=3`，仅 `OVERTURN` 可解锁显式覆盖的同 SHA `FAIL`（全日志唯一 `spawn`/`exit`、`input_sha==head_sha`、`frozen_digest` 及 `spawn.dispute_run_ids` 匹配，空覆盖集不解锁任何记录），`REJECT`/`STOP`/`BLOCK`/`ESCALATE` 永久硬停不可 `--override-round-cap`；`INVALID` 原始 FAIL 统一计入累计 FAIL、同点停滞、不收敛连败与争议审查者；`_check_not_over_budget_for_merge()` 补齐 `gate_arbitration_latched` 与停滞锁；`integration` 为保留名禁止建块，`gate_problem()` 同时校验 `block` 与 `gate_scope` 且 `risk=high` 强制 `--full`；`risk=high` 硬禁 `no-tdd`，`has_frozen_tests()` 强校验规范路径、64 位十六进制 SHA256 与 `red-check.json` 一致性（`amend-tests --abort` 恢复原 `red-check.json`）；`set done` 与 `merge` 均加独占协调锁；`select_arbitrator()` 按隔离能力在 Windows 与无 Seatbelt Linux 下排除无沙箱 `agy`；`cmd_run`/`cmd_exec` 全部退出路径经统一构建器落盘 `rc == cli_rc`、`proc_rc` 与 `will_retry`（含 `test_writer_violation` 统一退码 `9`）。
- **Orca 卫生隔离与 Dual-Cockpit 双驾驶舱规范**：`sync.ps1` / `sync.sh` 测试自动隔离 `MMM_ORCA_UI_DIR` 与 `MMM_TEST_MODE=1`，隐私扫描双端对齐且仅输出脱敏 `文件:行号`；`mmm_orca.py` 跨平台严验 `ORCA_CLI_COMMAND`（拒脚本后缀与 POSIX 非可执行文件）、无条件以 `MMM_TEST_MODE` 守卫 `emit_orphan_abort()`、支持 `auto` 模式惰性建 watch 目录与 `diagnostic_summary()`；更新 Dual-Cockpit 协作文档与跨平台回归测试（`test_mmm_v27_hardening.py`）。

### v2.6.0 (2026-12-13)
- **Orca 1.4 非对称异常未读提醒（零额外子进程、零侵入）**：
  - `mmm_orca.py` 新增 `_needs_attention()`：仅在正式块（`source=="block_run"`）出现**已核验隔离盲审 `FAIL`** 或 **越界/写违规（`boundary_violation` / `reviewer_write_violation`）** 时，于 `OrcaLiveSession.finish()` 既有精确匹配 `worktree set` 调用上附带 `--unread`（`MMM_ORCA_ATTENTION=off|0|false|no` 可静音；`OrcaLiveSession.finish()` 不发 `--read` 也不改工作区列状态，`mmm-block finish` 收尾保持仅单调设置 `completed`）。
  - `mmm_orca.match_worktree()` 新增歧义重复精确路径防护：多条不同 selector 指向同一归一化路径时返回 `("none", None)`，绝不误改错误工作树。
  - `mmm-block` 理顺早期 `boundary_violation` 与 `reviewer_write_violation` 退出顺序：强制先落盘正式 `event("exit")` 审计事件，再调用 `orca_sess.finish(...)` 发出终端 `done` 与 `--unread` 信号，并统一 `reviewer_write_violation` 进程退码为 `9`（与审计 `rc=9` 及 `done.cli_rc=9` 完全一致）。
- **Orca 1.4 智能能力路由矩阵与原生命令速查（`SKILL.md` & `references/commands.md`）**：
  - 明确三层边界（Antigravity `/swarm` 统筹、`mmm-block` 正式审计把关、Orca 观察与可视化工具），新增浏览器批注（`orca tab annotations`）、工作树端口巡检（`orca ports`）、后台桌面操控（`orca computer`）、按需安卓模拟器（`orca emulator`）、限定项目路径历史检索（`orca search`）及安全按需 Diff/行号导航（`orca file open-changed` / `orca file open <path> --line <n>`）路由与红线。
  - 新增 `scripts/tests/test_mmm_v26_orca_attention.py` 41 条专项离线回归测试（含 `run_id` 绑定审计顺序、行为级 `reviewer_write_violation` 退码一致性与负向命令面断言；全量 382 条标准库离线回归测试全绿）。

### v2.5.0 (2026-12-12)
- **四家最新模型矩阵全面升级（`models-policy.json` & `mmm_v2.DEFAULT_POLICY` 强一致）**：
  - **Gemini 4**：`gemini-4-neon` 保持均衡总管主力，新增极速轻量档 `gemini-4-hydrogen`（`families.gemini.fast` 与 `routing.swarm_monitor` 首选，显式排除出 `high_risk_reviewers`，`model_family()` 同步支持 `hydrogen`），移除已下线的 `gemini-4-argon`。
  - **GPT / Codex**：接入新旗舰 **`gpt-6.3-astra`** 作为 `families.gpt.flagship`、`security_reviewer` 与 `windows_high_risk_isolated_reviewers` 首选，并加入 `high_risk_reviewers` 与 `arbitrator_priority`；`gpt-6.2-sol` 保持日常后端主力。
  - **Claude 5.5 & Grok 4.7 分工重构**：`routing.test_writer` 改为优先 `claude-sonnet-5-5` / `gpt-6.2-sol` / `gemini-4-neon`，不再让 Grok 承担日常写测杂活；强化 Claude 5.5 额度充裕时的三家交叉辩论、写测与仲裁职责；Grok 4.7 聚焦专职实时联网/X 调研（`routing.researcher`）与 Windows `risk=high` 四家强隔离第二审。
- **新增严格只读 `mmm-block exec --role researcher`（仅限 `exec` + Grok 模型）**：
  - `mmm-block run` 显式拒绝 `researcher`，彻底杜绝联网调研结果冒充正式块 `review-pass` 凭据。
  - `exec --role researcher` 在获取 Grok 并发槽位锁后、启动进程前，通过防替换目录句柄（Windows）/ `O_NOFOLLOW | O_NONBLOCK` 描述符（POSIX）校验并直接读取 `~/.pi/agent/extensions` 下的 `grok-search.ts` / `grok-x-search.ts`（含伴随 `.mjs`/`.json`），复制到独立于 `--out` 与 `--cwd`（基于 `samefile` 双向防大小写别名重叠）的用户私有只读暂存目录（`~/.pi/agent/.mmm-exec-ext-stage/run-*`，Windows 原子赋予受保护本人专属 DACL `D:P` 并在句柄上复核所有权与 ACE 且持防删句柄至退出、POSIX 强制本人所有 `0700`，仅清理本次实际创建的目录）供 `pi` 加载；仍保持 `--no-extensions` 仅显式加载 `pi_ro_guard.ts` 与两份暂存扩展，去除 `--offline`，并通过 `--tools` 精准放行 4 个本地只读工具与 5 个 Grok 搜索工具。
  - `pi_ro_guard.ts` 启动金丝雀新增 `search=0|1` 并对 `roots=` 做 URL 编码防路径空格伪造（`MMM_RO_ALLOW_SEARCH` 由 `unpriv_runner_env` 先剥离再由脚本硬写 `0` 或 `1`）；`mmm_v2.py` 的 `check_guard_canary` 强制全量扫描 stderr 要求唯一且无冲突的匹配金丝雀行（离线模式严拒缺失 `search=0` 与多行矛盾），`audit_readonly_tool_calls` 与 `StreamWatchdogState` 无条件校验全部 `tool_execution_end` 配对、工具名一致性、重复 ID 与守卫拦截事件；`mmm_orca.py` 白名单识别 5 个 Grok 搜索工具名且零查询词泄漏。
- **Antigravity `v2.40` / 原生 `/swarm` / Orca `1.4+` 协同规范更新**：
  - 规范原生 `/swarm` 搭配 `swarm_pane` 维护 `plan.json` Overview、轻量 `monitor` 选用 `gemini-4-hydrogen`、单会话 1 行派工回执，以及 Antigravity `Fork in New Git Worktree`、Auto 外部 Worktree 编辑权限与 Orca `orca search` 全文会话检索的互补用法。
  - 新增 `scripts/tests/test_mmm_v25_models_and_researcher.py` 34 条专项离线回归测试（全量 341 条标准库离线回归测试全绿）。

### v2.4.1 (2026-12-05)
- **行内/列表 `BLOCKING` / `ADVISORY` 精准作用域切分**：升级 `_split_review_sections()`，改为先剥行首引用/列表/加粗再认标签，严格区分章节标题与单条行内项（`- **ADVISORY** ...`、`ADVISORY [LOW]`、`BLOCKING — [HIGH]`、`ADVISORY（核验结论）`、`ADVISORY / 其余核验`），一条行内建议只管本条及缩进续行、绝不吞掉后续阻塞项；纯 `ADVISORY` 的 `FAIL` 报告仍硬判 `INVALID`，普通英文句首 `Blocking ...` 与 `## ADVISORY` 下描述性子标题（如 `### Blocking calls in the parser`）均不误切回阻塞。
- **仲裁正则白名单与模板防呆**：`ARBITRATION_RE` 新增白名单修饰词（`RULING` / `DECISION` / `VERDICT` / `RESULT` 及中文 `仲裁裁决` / `仲裁结果`），修复 `**ARBITRATION RULING: APPROVE_DIRECTION**` 误拒；同时拦截照抄提示词模板的 `|` / `<...>` / `{{...}}` 占位符、无实质裁决（如 `pending`/`待定`）与非白名单词（如 `ARBITRATION note:`）。
- **瞬态错误补全、去正文污染与越界子类型修正**：补齐 TLS 断流（`Upstream stream disconnected` / `peer closed connection` / `TLS close_notify` / `ECONNABORTED` / `EPIPE` / `EAI_AGAIN`）与并发撞车（`gateway_concurrency_limit` / `Concurrency limit exceeded` → `network/concurrency_limit`，退出码 `8` 不扣轮且不误报额度耗尽）；`pi`/`agy`/`codex` 解析器与非零退出分类均仅扫描结构化错误字段与 `stderr`/非 JSON 诊断行，绝不扫描模型回复正文或 JSON 事件体；越界工具调用与缺失金丝雀在 `run`/`exec` 中均优先于网络/额度错误并覆写清晰子类型（`tool_disallowed` / `path_escape` / `guard_canary_missing`），不再残留 `provider_error`。
- **修复 `effective_rounds` 轮次归属虚增**：`gate` 事件写入权威 `gate_scope`（`block` / `integration` / `baseline`），`compute_block_budget()` 排除合入后的集成 `gate` 与纯 `base_sha` 基线 `gate` 对修复轮次的贡献，同时对合入后重开块内修改（`post_merge_block_activity`）继续正常计轮，并保持合入后 `gate` 失败阻断、未提交块内验证与 `coordinator_direct` 防刷计数不变。
- **`test-writer` 边界前言自动注入 & Windows Codex 沙箱私有临时目录**：`test-writer` 派工自动前置注入 `allowed.txt ∩ test_globs` 交集说明及严禁改生产代码/严禁建 `work/OUT.md` 提醒，事后按逐文件内容哈希复核（可捕获对既有脏生产文件的增量修改及 `.mmm-tmp/` 旁路残留）；原生 `codex` 写手/测试手在工作树内以防符号链接/重解析点独占方式分配私有 `.mmm-tmp/<run_tag>/`（仅在 Git 仓库内安全写入 `.git/info/exclude`，剔除冲突 `PYTEST_ADDOPTS --basetemp`，注入 `TEMP`/`TMP`/`TMPDIR`/`PYTEST_DEBUG_TEMPROOT`/`PYTHONDONTWRITEBYTECODE=1` 与 Windows Python 3.13 ACL 继承 `sitecustomize.py` 兼容垫片），彻底消除 Windows Codex `unelevated` 沙箱 `pytest` 临时目录 ACL 报错，退出后防重解析点安全清理零残留。
- **Grok 跨进程并发=1 槽位锁 + `run`/`exec` 只读角色有限退避重试**：新增本机跨进程 OS 文件锁（`families.grok.max_concurrency=1`，校验非符号链接与普通文件句柄，支持 `MMM_GROK_LOCK_DIR` / `MMM_GROK_SLOT_WAIT_SEC`）消除并行触发 `gateway_concurrency_limit`；`run` 与 `exec` 只读角色（`reviewer` / `grok-reviewer` / `arbitrator`）命中瞬态网络/503/并发错误时均在单一总时限内自动带抖动退避重试最多 2 次（每次排队后重新校验块状态与工作树/HEAD，重建只读快照与新 `guard_nonce`，记录 `retry_of`/`retry_attempt`，仅最终选中结果原子发布 `--out` 且异常必补写 `exit`；前序已连续 2 次逻辑派工网络失败时跳过自动重试并直接给冷却与号池诊断；写手/测试手严禁自动重试）。
- **额度视图耗尽标注 & 严格只读 `status` 未收尾提醒**：`mmm_quota.py` 仅当同一权威快照源同时给出「周剩余为 0 且重置时间仍在未来」时将 Grok 账号标注为 `exhausted`（中文显示「额度耗尽」并从 `available_count` 扣除，跨快照/过期/缺值绝不误标）；普通 `mmm-block status` 严格只读（遇挂起恢复屏障仅提示不升级写锁回滚），仅当当前 `HEAD` 确已合入主线/`integration` 但仍为 `in_progress` 时输出醒目 `finish` 收尾提示（不自动改状态）。新增 `scripts/tests/test_mmm_v241_hotfix.py` 59 条回归测试（全量 307 条标准库离线回归测试全绿）。

### v2.4.0 (2026-12-03)
- **进度感知防死循环熔断（取代小死数频繁打断）**：将 `models-policy.json` 与 `mmm_v2.DEFAULT_POLICY` 升级为三层渐进式熔断——有效修复 **5 轮软提醒**（仅 stderr 提示，收敛中自动续跑不打扰用户）、**12 轮安全硬顶**（裸提交 **10 软提醒 / 18 硬顶**）；仅当连续 **2 个修复 SHA 在同一 `文件:行号` 或同一文件未缩减缺陷停滞** 或连续 **2 次 `gate` 失败** 时触发独立仲裁，正常收敛修复（如缺陷数 `3 -> 2 -> 1`）不误杀；连续 **4 个 SHA 不收敛或回潮** 触发硬停机；一次性 `--override-round-cap` 扩展 `+4` 轮（单块仍严格限用 1 次）。
- **审查缺陷指纹持久化与多审按 SHA 聚合修复**：`mmm-block run` 审查退出事件持久化 `review_file_line_refs`；`compute_block_budget()` 改为按 SHA 聚合所有有效审查结果（同一 SHA 上另一审查员 `PASS` 绝不覆盖同 SHA `FAIL`，彻底消除事件到达顺序敏感 Bug），且 `reviewer` 瞬态失败（`network`/`quota`/`auth`/`interrupted`/`orphaned`）不再虚耗有效修复轮数。
- **修复 `ARBITRATION:` Markdown 包裹误拒 Bug**：`has_valid_arbitration_report()` 先剥离 fenced code blocks，再兼容 `**ARBITRATION: APPROVE**`、`> **ARBITRATION: REJECT**`、`## ARBITRATION: ...`、`` `ARBITRATION: ...` ``、`仲裁结论：...` 等真实模型输出格式，同时严拒空结论与代码块内伪造标记。
- **强化 R1/R2+ 盲审口径防审查范围漂移**：R1 提示词明确要求显式拆分 `BLOCKING` 与 `ADVISORY` 并一次性列全阻塞项；R2+ 增量审查要求新增 `BLOCKING` 必须附带**生产可达调用路径与代码证据**，理论/假设性意见或未改动旧代码建议一律归 `ADVISORY`（非阻塞）。
- **瞬态失败号池诊断增强**：新增 `mmm_quota.format_pool_cooldown_hint()`，连续 `>=2` 次 `quota`/`network` 瞬态退出时 fail-open 附加 Grok（可用数与最早解封本地时间）或 GPT 号池概览（测试/离线模式自动静默跳过）；非回环 `sub2api` 管理员请求强制要求 HTTPS（回环 HTTP 显式绕过环境代理防凭据泄露）；新增 `scripts/tests/test_mmm_v24_budget.py` 37 条回归测试（全量 248 条标准库离线回归测试全绿）。

### v2.3.0 (2026-12-03)
- **原生 Codex CLI + Cockpit Tools 混合双轨**：GPT `writer` / `test-writer` 默认切换至原生 `codex`（隔离非 `%TEMP%` `CODEX_HOME`、`supports_websockets = false`、Windows `unelevated` 沙箱、`stdin` 传提示词，自动复用 `~/.codex/auth.json`），GPT 只读审查/仲裁硬锁在 `pi + pi_ro_guard.ts`；新增认证退出码 `7` 与 `MMM_GPT_WRITER_RUNNER=pi` 回切开关（60 条专项测试）。
- **统一四家额度与号池查询（`mmm-block quota`）**：新增 `scripts/mmm_quota.py`，单命令汇总 Gemini/Claude (`agy /usage`)、Codex Cockpit 本地号池、Grok `sub2api` 管理员号池；`MMM_SUB2API_ADMIN_KEY` 与 `SUB2API_ADMIN_KEY` 在所有派工子进程强制剥离并禁用注册表回读，禁止带凭据跨站重定向，`mmm_v2.py` 与 `mmm_orca.py` 同步加入 `adm_sc_*` 自动脱敏（26 条专项测试）。
- **Orca 实时透屏双通道协同**：新增 `scripts/mmm_orca.py` 与 `scripts/mmm_live_view.py`，`run` / `exec` 支持 `--orca-ui` / `--no-orca-ui` 与 `MMM_ORCA_UI=auto|on|off`，fail-open 单窗格脱敏投屏（21 条专项测试）。
- **P0/P1 盲审与执行器深度加固**：结构化 `VERDICT: FAIL` 裁决（支持无后缀脚本路径如 `scripts/mmm-block:6603` 并剥离 URL 误匹配）、同 SHA 防洗白、R1/R2 增量上下文注入、孤儿 `spawn` 回收（`status --reap-orphans`）、`test-writer` 零写入拦截（退出码 `10`）、`HIGH_RISK_REVIEWERS` 单一事实源读取 `models-policy.json`、修复 `node_bin: null` POSIX `PATH` 隐患；`exec` 全面收紧只读白名单（独立单次 prompt 子目录、硬拒 `$HOME` 及祖先目录、全平台拒无守卫 `agy`、目录级发布锁与 POSIX `dir_fd` / Windows 防替换句柄安全备份 `--out`）（77 条专项测试）。
- **文档、模板与全局规则全面对齐**：修正 Windows `risk=high` 四家强隔离双审组合说明，移除失效的 `sub2api-codex` 引用，补齐 `HANDOFF` / `TASK-BRIEF` / `project.example.json` / `openai.yaml` / `machine-safety.md` / `sync.ps1` / `sync.sh` 全量测试发现与隐私扫描。

### v2.2.0 (2026-11-24)
- 新增 `scripts/pi_ro_guard.ts` 前置只读路径/符号链接/NTFS 联接点/设备路径守卫 + `nonce`/SHA256 启动金丝雀校验。
- 新增 `scripts/mmm_v2.py` 与 `config/models-policy.json`，统一四家策略、结构化错误分类（`4`/`5`/`6`/`8`/`9`）、双轨防纯思考空转看门狗与动态独立仲裁路由。
- 新增 `mmm-block status [块]`、`mmm-block amend-tests`、`red-check --verify-red-on <旧SHA>`、`commit --override-round-cap`、`mmm-block exec`。
- 封堵新增未冻结测试绕过漏洞、协调者直提交自审漏洞、高风险票据消费侧伪造与并发写竞争。
- 新增 27 条跨家族端到端回归测试（`scripts/tests/test_mmm_block.py`）。
