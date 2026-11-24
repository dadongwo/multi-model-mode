# Multi-Model Mode (`v2.2.0`)

跨平台（Windows / macOS / Linux）多模型工程协作框架与把关脚本，配合 Antigravity (`agy`)、Pi (`pi`) 及原生 Swarm 看板使用，强制落实：

- **测写异家、写审异家、高风险双审**：按模型家族（Gemini / GPT / Grok / Claude）硬隔离，防止同家自写自审；高风险块严禁 `--self-review`。
- **先红后绿 + 冻结闭环 + 受控块内补测**：先写测试真实跑红并冻结 SHA256；堵死“另建未冻结测试文件”漏洞；支持 `amend-tests` + `red-check --verify-red-on <旧SHA>` 在隔离快照上合规补测并作废旧审查票。
- **Windows 真实前置只读隔离**：`pi` 只读角色强制挂 [pi_ro_guard.ts](skills/multi-model-mode/scripts/pi_ro_guard.ts) 前置路径/符号链接/NTFS 联接点拦截 + 异步防死锁只读快照 + 随机 `nonce` / SHA256 启动金丝雀（缺失即退码 `9`）；Windows 下无沙箱 `agy` 默认移出严格只读审查池。
- **统一轮次熔断（彻底杜绝无限返工）**：覆盖 `writer` 派工、协调者直提交与裸 `git commit`——有效修复上限 5 轮、裸提交 5 次告警 / 8 次硬顶；连续 2 个不同 SHA 判 `FAIL` 锁死强制走独立可用仲裁；累计 3 次 `FAIL` 硬停机汇报；支持审批后一次性 `--override-round-cap --reason` 续杯 `+2` 轮。
- **结构化错误码与双轨看门狗**：区分额度耗尽/限流（`4`）、总超时（`5`）、无进展/纯思考零工具空转（`6`）、断网抖动（`8`）、隔离越界（`9`），杜绝额度用光返回 `0` 被误判为 PASS。
- **Swarm 桥接与受限仓库执行器**：提供无需锁、不建分支的 `mmm-block exec`，自带只读守卫、看门狗和错误码分类，并严禁冒充常规块盲审票据。
- **单源策略配置与全景体检**：[models-policy.json](skills/multi-model-mode/config/models-policy.json) 统一管理四家路由与动态仲裁候选；`mmm-block status [块名]` 一眼查看锁、预算、缺口与下一步命令。

---

## 目录结构

```text
multi-model-mode/
├── skills/
│   └── multi-model-mode/           # Antigravity Skill 本体（安装到 ~/.gemini/config/skills/multi-model-mode）
│       ├── SKILL.md                # 核心协作协议（v2.2）
│       ├── agents/openai.yaml      # 元数据声明
│       ├── config/models-policy.json # 四家路由、默认思考档、看门狗与熔断策略
│       ├── references/commands.md  # Windows PowerShell & Bash 完整命令参考
│       ├── scripts/
│       │   ├── mmm-block           # 主控把关脚本（Python 3）
│       │   ├── mmm-block.cmd       # Windows 包装入口
│       │   ├── mmm_v2.py           # v2.2 核心模块（流解析、快照、看门狗、预算、仲裁）
│       │   ├── mmm_retire.py       # 测试退役/XPASS 核验模块
│       │   ├── pi_ro_guard.ts      # Pi 前置只读路径/联接点/工具守卫扩展
│       │   ├── hooks/              # Git 守卫钩子（mmm-hook / reference-transaction）
│       │   └── tests/test_mmm_block.py # 27 条标准库端到端回归测试
│       └── templates/              # BRIEF / HANDOFF / project.json 模板
├── rules/
│   └── machine-safety.md           # 全局常驻安全禁令与任务分流规则（安装到 ~/.gemini/config/rules/machine-safety.md）
├── sync.ps1                        # Windows 一键安装 / 从本机拉回更新 / 跑回归测试脚本
└── sync.sh                         # macOS / Linux 同步与测试脚本
```

---

## 快速开始与日常维护

### Windows (PowerShell)

```powershell
# 1. 安装到本机 Antigravity 目录（自动先备份旧版到 ~/Backups/，并同步安装 Git 守卫钩子）
.\sync.ps1 install

# 2. 运行全量 27 条标准库回归测试（仅需 Python 3.10+ 与 Node.js 22+）
.\sync.ps1 test

# 3. 本机调优 Skill 或规则后，反向拉回本仓库准备提交（自动做隐私词扫描）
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

### 在项目仓库中接入

```powershell
$MMM = "$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"
$env:MMM_COORD_OWNER = "main-coord"

# 首次接入仓库
& $MMM init --coord-dir "$HOME\coord\<项目名>" --gate-cmd "python -m pytest -q"

# 随时查看全貌与下一步建议命令
& $MMM status
```

详细命令说明见 [references/commands.md](skills/multi-model-mode/references/commands.md)，完整协作协议见 [SKILL.md](skills/multi-model-mode/SKILL.md)。

---

## 依赖环境

- **Python 3.10+**（纯标准库，无需安装 `pytest` 或第三方依赖）
- **Git 2.30+**
- **Node.js 22+**（运行 `pi_ro_guard.ts` 与相关测试）
- 可选运行器：`agy`（Gemini / Claude）、`pi`（GPT / Grok，支持通过 `MMM_PI_GPT_PROVIDER` / `MMM_PI_GROK_PROVIDER` 自定义 provider）

---

## 更新日志

### v2.2.0 (2026-11-24)
- 新增 `scripts/pi_ro_guard.ts` 前置只读路径/符号链接/NTFS 联接点/设备路径守卫 + `nonce`/SHA256 启动金丝雀校验。
- 新增 `scripts/mmm_v2.py` 与 `config/models-policy.json`，统一四家策略、结构化错误分类（`4`/`5`/`6`/`8`/`9`）、双轨防纯思考空转看门狗与动态独立仲裁路由。
- 新增 `mmm-block status [块]`、`mmm-block amend-tests`、`red-check --verify-red-on <旧SHA>`、`commit --override-round-cap`、`mmm-block exec`。
- 封堵新增未冻结测试绕过漏洞、协调者直提交自审漏洞、高风险票据消费侧伪造与并发写竞争。
- 新增 27 条跨家族端到端回归测试（`scripts/tests/test_mmm_block.py`）。
