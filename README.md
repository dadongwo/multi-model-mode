# Multi-Model Mode (`v5.0.0`)

面向 **Orca + 多模型（Gemini / Codex / Claude / Grok）** 的极简工程协作判断卡与轻量配套工具。

## 为什么升级到 `v5.0.0`？

经 3 题高难度真机 A/B 对照实测（Blender 爱丁堡 3D / Three.js 天空鲸群 / Godot 4.8 暗黑 ARPG，`Orca + multi-model-mode` 综合均分 `8.70` vs 纯 Codex `gpt-6.3-astra Persistent` `8.25`），确认极简判断卡 + 放权单主力 + 异模型真机盲审路线稳定正收益，同时完成最终大扫除与实战加固：

- **100% 统一走 Orca 原生 `orchestration`**：跨模型派活、Grok 联网/X 调研（`--agent pi --model grok-pool/grok-4.7` 或 `--agent grok`）、事件唤醒、中断纠偏与暖会话续跑全面复用 Orca 原生能力；历史过渡期 5,600+ 行 `mmm-block` 与 `mmm_quota.py` 底座已整套安全归档至 `bak/v4-archive/`。
- **审查节流与自动降级**：明确低风险自足任务选 **0 审**；重体验首轮盲审优先 **Opus 5.5（High）**，触限或二轮差量复验立即跳过不重试，优先回退 **Carbon（High）**，均受限时再派独立会话 **Neon（XHigh）**（并明确 `Carbon + Neon` 同属 Gemini 不可凑异族双审）。
- **客观闭环审查红线**：不写死语言或具体品类，要求审查官像真实用户从头完整用/玩一遍，只拦截实机可复现的硬缺陷、违背明确要求或破坏完整闭环的大问题，绝不拿个人审美口味打回。
- **纠偏即左移（Shift Left）**：将 Windows 实战踩过的 3 类高频暗坑（测 `.bat`/GUI 禁 `capture_output=True` 防管道死锁、Blender 优先 GPU + 先试帧、重启后查 `worker-list`/`inbox` 与全零文件）沉淀进 `references/toolbox.md`；修复 `mmm_thumb.py` 超 24 张截图截丢片尾帧的 Bug（改为首尾必保 + 均匀采样）。
- **保留防误触保护阀**：保留 6 行 `agents/openai.yaml`（`allow_implicit_invocation: false`），确保纯 Codex 任务不会被隐式自动加载污染。

---

## 目录结构

```text
multi-model-mode/
├── rules/
│   └── machine-safety.md                 # 常驻安全底线（~10 行）
├── skills/multi-model-mode/
│   ├── SKILL.md                          # v5.0.0 极简协作判断卡（≤30 行）
│   ├── agents/openai.yaml                # allow_implicit_invocation: false（防污染 worker）
│   ├── references/
│   │   ├── toolbox.md                    # Grok/静态审/拼图/审计/Windows 避雷规程
│   │   └── high-risk.md                  # 高危隔离核心原则（触碰红线按需加载）
│   ├── templates/
│   │   ├── dispatch-preamble.md          # 派给 Codex 主创的基础约定
│   │   └── TASK-BRIEF.template.md        # ≤15 行任务锚点模板
│   └── scripts/
│       ├── mmm_thumb.py                  # 截图缩略拼图工具（首尾必保 + 均匀采样，防 504）
│       ├── mmm_diff_audit.py             # 1 秒只读风险与脏改基线审计工具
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
