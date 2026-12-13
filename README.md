# Multi-Model Mode (`v2.6.0`)

跨平台（Windows / macOS / Linux）多模型工程协作框架与把关脚本，配合 Antigravity (`agy`)、原生 Codex CLI (`codex`)、Pi (`pi`)、Orca 桌面端及原生 Swarm 看板使用，强制落实：

- **四家最新模型分级与原生 Codex 混合双轨**：Gemini 4 分级（`gemini-4-neon` 均衡总管主力 + `gemini-4-carbon` 深度替补 + `gemini-4-hydrogen` 极速轻量档专供 Swarm `monitor` 与薄桥接、排除出高风险终审；移除已下线 `gemini-4-argon`）；GPT 引入新旗舰 `gpt-6.3-astra` 担纲高风险安全盲审与核心架构实现，`gpt-6.2-sol` 走原生 `codex` 写日常后端；Claude 5.5（`claude-sonnet-5-5` / `claude-opus-5-5`）额度充裕时积极担纲 TDD 写测、视觉精修与三家交叉辩论仲裁；Grok 4.7 卸下日常杂活，专职联网/X 实时调研与高风险独立第二审。
- **专职 Grok 只读联网/X 调研通道（`mmm-block exec --role researcher`）**：仅开放于独立无 Git 事务的 `exec`（`run` 与 `review-pass` 硬拒），仅限 Grok 模型，强制校验 `~/.pi/agent/extensions` 及 `grok-search.ts`/`grok-x-search.ts`（含伴随 `.mjs`/`.json`）均为非符号链接/非联接点普通文件后，在 `pi_ro_guard.ts`（`search=1` 金丝雀校验）只读沙箱下放行 5 个 Grok 搜索工具且严禁偷带路径参数；所有离线代码盲审强制 `MMM_RO_ALLOW_SEARCH=0` 与 `search=0` 双重封死。
- **一键查四家额度与号池（`mmm-block quota`）**：单条只读命令汇总 Gemini 4 & Claude 5.5（`agy /usage`）、Codex/GPT Cockpit 本地采样号池、Grok `sub2api` 管理员号池（`MMM_SUB2API_ADMIN_KEY` 仅存用户级环境变量，所有派工子进程自动剔除该密钥并禁用注册表回读，防跨站重定向与凭据泄漏）。
- **测写异家、写审异家、高风险四家强隔离双审**：防止同家自写自审；高风险块严禁 `--self-review`，Windows 下明确要求四家全强隔离双审组合（凑不齐即硬停汇报，绝不降级单审）。
- **先红后绿 + 冻结闭环 + 零写入防空转 + 受控块内补测**：先写测试真实跑红并冻结 SHA256；`test-writer` 零写入假成功拦截（退出码 `10`）；支持 `amend-tests` + `red-check --verify-red-on <旧SHA>` 在隔离快照上合规补测并作废旧审查票。
- **Windows 真实前置只读隔离与 `exec` 安全发布**：`pi` 只读角色强制挂 [pi_ro_guard.ts](skills/multi-model-mode/scripts/pi_ro_guard.ts) 前置路径/符号链接/NTFS 联接点拦截 + 脱敏只读快照 + 随机 `nonce` / SHA256 启动金丝雀（缺失即退码 `9`）；`mmm-block exec` 全平台拒绝无守卫 `agy`、硬拒 `$HOME` 及其祖先目录、白名单仅放行 `--cwd` 与独立单次 prompt 子目录，覆写 `--out` 前先绑定目录再加目录级发布锁并自动备份至 `bak/`（POSIX `dir_fd` 原子重命名 / Windows 非可删内核目录句柄防改名替换）。
- **严格盲审凭据 + 同 SHA 防洗白 + R1/R2 阻塞/建议分级注入**：结构化 `VERDICT: FAIL` 自动持久化 `review_file_line_refs` 缺陷指纹（支持无后缀脚本路径如 `scripts/mmm-block:6603` 并剥离 URL 误匹配）；同 SHA 出现过 `FAIL` 禁止原地重跑刷 `PASS`；R1 自动注入基线清单、脱敏 diff 与 `BLOCKING` / `ADVISORY` 分级要求，R2+ 注入核验过哈希的同家族上轮报告，要求新增 `BLOCKING` 必须具备生产可达证据、理论假设归 `ADVISORY`。
- **Orca 1.4 实时透屏、非对称未读提醒与智能能力路由**：开着 Orca 桌面端时自动将脱敏后的白名单过程事件投屏到 `MMM Live` 单窗格；正式块出现已核验盲审 `FAIL` 或越界违规时，零额外子进程附带 `--unread` 未读红点提醒（支持 `MMM_ORCA_ATTENTION=off` 静音，绝不自动发 `--read` 或擅自开关 IDE 标签页/仓库配置）；内置 Orca 1.4 能力路由矩阵（浏览器批注、端口巡检、后台桌面操控、历史会话检索、按需 Diff/行号跳转），完全 fail-open。
- **进度感知熔断与结构化退出码**：取消低阈值小死数打断，改为看「是否仍在收敛」——有效修复 **5 轮软提醒**不打断、**12 轮安全硬顶**（裸提交 **10 软提醒 / 18 硬顶**）；仅当连续 **2 个 SHA 同点停滞** 或连续 **2 次 `gate` 失败** 才交独立仲裁（兼容 Markdown 包裹 `ARBITRATION:` 标记）；连续 **4 个 SHA 不收敛或回潮** 触发硬停机；`writer` 与 `reviewer` 瞬态错误（`4`/`7`/`8`）均零扣轮，连续 `>=2` 次瞬态失败自动附带号池实时诊断；一次性 `--override-round-cap` 扩展 `+4` 轮（单块限 1 次）。

---

## 目录结构

```text
multi-model-mode/
├── skills/
│   └── multi-model-mode/           # Antigravity Skill 本体（安装到 ~/.gemini/config/skills/multi-model-mode）
│       ├── SKILL.md                # 核心协作协议（v2.6.0）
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
│       │   └── tests/              # 382 条标准库离线回归测试（10 个测试套件）
│       │       ├── test_mmm_block.py
│       │       ├── test_mmm_orca_and_exec.py
│       │       ├── test_mmm_p0p1_upgrade.py
│       │       ├── test_mmm_codex_cockpit.py
│       │       ├── test_mmm_polish_cleanup.py
│       │       ├── test_mmm_quota.py
│       │       ├── test_mmm_v24_budget.py
│       │       ├── test_mmm_v241_hotfix.py
│       │       ├── test_mmm_v25_models_and_researcher.py
│       │       └── test_mmm_v26_orca_attention.py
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
# 1. 安装到本机 Antigravity 目录（自动先备份旧版到 ~/Backups/，并同步安装 Git 守卫钩子）
.\sync.ps1 install

# 2. 运行全量 382 条标准库离线回归测试（仅需 Python 3.10+ 与 Node.js 22+）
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
  - `codex` + Cockpit Tools 本地网关（GPT 写手，默认自动复用 `~/.codex/auth.json` 中的 `agt_codex_*` 密钥）
  - `pi`（GPT 只读审查 / Grok 写测与盲审，支持 `MMM_PI_GPT_PROVIDER` / `MMM_PI_GROK_PROVIDER` 自定义 provider）
  - Orca Desktop（可选，运行中自动开启实时透屏看板）

---

## 更新日志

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
