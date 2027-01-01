# Multi-Model Mode (`v5.1.0`)

面向 **Orca 与独立 IDE（Antigravity / Codex / Claude / Grok / Pi）双入口** 的极简多模型工程协作判断卡与轻量配套工具。

## 为什么升级到 `v5.1.0`？

在 `v5.0.0`（3 题真机 A/B 对照实测均分 `8.70` vs 纯 Codex `8.25`）基础上，结合两场真实生产任务（桌面客户端账号/代理系统 + 高危 MySQL 资金状态机系统）的完整会话复盘，经 **Gemini Carbon（High）** 与 **Codex `gpt-6.3-astra`（Persistent）** 两轮交叉对齐，完成了针对实战真痛点的精简加固（主卡保持 **26 行**，不增肥）：

- **双入口一等支持（消除 `no_active_sender_terminal` 断链）**：通过一次只读探测 `orca orchestration run-current --environment local --json` 自动判别入口——在 Orca 内优先走原生 `orchestration`（若目标模型在 Orca 未登录且用户未限定通道，可记录原因回退宿主机原生 CLI）；在独立 Antigravity 窗口静默走原生 CLI（`codex -a never exec -s workspace-write` + `resume` 持久化暖会话续修、`codex -a never exec --ephemeral -s read-only` 盲审，以及 `"" | pi --no-session --no-mcp --model grok-pool/grok-4.7 --tools "read,grep,find,ls"` 只读审查备选）。
- **审查转开发 + 高危前置（写前先读 `high-risk.md`）**：从只读审查转入写代码或需求扩围前重判授权、风险、写手与必验用户操作；大改/高危默认交 `gpt-6.3-astra` 写，低风险局部修补允许主控写，但**谁改生产源码谁锁定为写手、绝不兼任复审员**；高危指引前移至主卡第 1 节并内置一行高危执行凭据，C 类隔离覆盖后端与高危桌面客户端。
- **核心用户闭环实证 + 缺审绝不放行**：明确“仅首屏启动”不等于功能正常，完工须提供晚于末次改码的关键用户路径实跑证据；高危双审优先三族，限流时底线允许 2 位彼此异族且均未参与实现的独立盲审（`Carbon + Neon` 同族禁凑双审），缺一份（如 429）一律记“待审/未验证”绝不自审放行。
- **审计脚本真堵漏（`mmm_diff_audit.py`）**：补齐 SQL/事务大小写不敏感与 `beginTransaction`/`BeginTx`、移除已有锁/事务保护提醒、凭据行严格脱敏、重命名/移入 `bak/` 删测防护与非默认 Git diff 前缀兼容；新增 `--since <开工SHA>` 覆盖候选版净改动与暂存区（工作区干净且未传 `--since` 时有限兜底 `HEAD~1..HEAD` 并明示范围）；`--save-baseline` 先扫风险再落盘且排除基线自身。
- **底线升级进全局规则**：保留允许本地 `git commit` 与临时分支（项目更严时从严），严禁未经专项授权 `--no-verify` 或擅改 `core.hooksPath`，且遇拦截须如实汇报尝试/生效/未执行步骤；汇报升级为“先讲用户影响、后果与建议（首句分清本地代码与外部平台限制），黑话附后”。

### `v5.1.0` 实战复测验证（同题三方对照：`v2.9.0` vs 纯 Codex vs `v5.1.0`）

使用当年旧版 `v2.9.0` 曾明显落败于纯 Codex 的 3D 动作战斗原题（《焚渊蛟兽 VS 韩里》9 阶段演播 + 即时实战双模式，相同 `reference/` 关键帧与原话）在全新干净仓库独立重跑 `v5.1.0` 并亲自上机对比验证：

- **逆风自动兜底全绿**：全程同时触发两项外部通道限制（Orca 托管 `codex` 未登录、`Opus 5.5` 触发配额上限），主控按 `v5.1.0` 零报错自动回退宿主机原生 `codex-cli`（`gpt-6.3-astra Persistent` 单主力端到端实现）+ Orca 原生派发 `Carbon（High）` 完成 1080p/60FPS 硬件 GPU 独立盲审与 `mmm_diff_audit.py --since` 基线核验。
- **成品三方对比结论**：
  - **全面反杀旧版 `v2.9.0`**：彻底消除旧版多块硬拆导致的 UI 杂乱、化形穿模、死板剑气贴图、对波原地僵硬与大招黑屏 5 大痛点。
  - **与纯 Codex 旗鼓相当且交付/视听更胜**：两版均 0 控制台/WebGL 报错；`v5.1.0` 明显胜在 **8 轨真实 MP3 原创战乐与音效**（纯 Codex 为 0 音频文件）、湿石地面实时倒影、动态防穿模包络、以及 **18 MB 单文件离线双击即玩**（纯 Codex 目录重达 1 GB+ 且需本地服务）；纯 Codex 则在多出 1 个低冷却 `0.54s` 普攻连斩与更繁复的法阵书法雕纹上仍有特色。

---

## 目录结构

```text
multi-model-mode/
├── rules/
│   └── machine-safety.md                 # 常驻安全底线（11 行）
├── skills/multi-model-mode/
│   ├── SKILL.md                          # v5.1.0 极简协作判断卡（≤30 行）
│   ├── agents/openai.yaml                # allow_implicit_invocation: false（防污染 worker）
│   ├── references/
│   │   ├── toolbox.md                    # 双入口探测/原生 CLI/拼图/审计/Windows 避雷规程
│   │   └── high-risk.md                  # 高危隔离与放行核心原则（写前按需加载）
│   ├── templates/
│   │   ├── dispatch-preamble.md          # 派给主力写手的基础约定
│   │   └── TASK-BRIEF.template.md        # ≤15 行任务锚点模板
│   └── scripts/
│       ├── mmm_thumb.py                  # 截图缩略拼图工具（首尾必保 + 均匀采样，防 504）
│       ├── mmm_diff_audit.py             # 1 秒只读全量风险与脏改基线审计工具
│       └── tests/
│           └── test_mmm_v4_slim.py       # 标准库离线行为回归测试
├── sync.ps1                              # Windows 安装 / 干净拉回 / 隐私扫描 / 测试
├── sync.sh                               # macOS / Linux 同步与测试脚本
└── bak/                                  # 历史 v3 / v4 归档（零直接删除）
```

---

## 快速开始

### Windows (PowerShell)

```powershell
# 1. 安装到本地 Antigravity 配置目录（自动备份旧配置至 ~/Backups/，默认不向 ~/.agents/skills 污染 Codex）
.\sync.ps1 install

# 2. 运行离线回归测试
.\sync.ps1 test

# 3. 本机微调后干净拉回本仓库并执行隐私扫描（备份旧仓目录后全量替换，防已归档旧文件复活）
.\sync.ps1 pull-local
```

### 常用工具速查

完整速查见 [references/toolbox.md](skills/multi-model-mode/references/toolbox.md)，高危隔离原则见 [references/high-risk.md](skills/multi-model-mode/references/high-risk.md)。
