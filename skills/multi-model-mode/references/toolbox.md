# 日常按需工具箱与 Windows 隔离规程（v5.1.0）

> **双入口原则**：能确认当前会话的 Orca 调用身份优先走 Orca 原生 `orchestration`（现跑 `orca skills get orchestration` 读取用法）；在独立 Antigravity IDE 等无 Orca 身份环境，静默走本页 §2 原生 CLI 通道。已彻底归档历史 `mmm-block` 与 `mmm_quota.py`。

```powershell
$MMM_DIR = if ($env:MMM_HOME) { $env:MMM_HOME } else { "$HOME\.gemini\config\skills\multi-model-mode" }
```

---

## 0. 入口探测与通道回退（本会话探测一次复用）

不要单凭环境变量为空漏判 Orca 原生聊天页；首次跨模型派活前执行一次只读探测（严禁借用其他窗口 `--from`）：

```powershell
orca orchestration run-current --environment local --json
```

- **返回 `no_active_sender_terminal`（或 Orca 未运行）** → 用户未限定必须走 Orca 时，判为独立入口静默走 §2 本机原生通道；用户明确限定必须走 Orca 时停下报阻塞；
- **有 Orca 身份（含“无当前 Run”）** → 正常走 Orca `orchestration`；
- **Orca 内目标模型未登录/明确不可用**（如 `orca agent models` 显示 `signed out`）→ 用户未限定必须走 Orca 时，记录原因回退同模型宿主机原生 CLI；用户明确指定必须走 Orca 时停下报阻塞；
- **派工超时或状态不明** → 先核实原请求/进程状态，确认已停后才能换人，禁止重复派第二个写手。

## 1. 联网 / X 一手调研（派 Grok）

需要最新文档、版本变更或 X 一手讨论时，Orca 入口优先通过 `orchestration` 派发 Grok（调研放临时空目录或仅写 `.tmp/research/`，勿在已锁基线项目根改源码）：

```powershell
# Orca 首选（本机 Pi 池 grok-4.7，支持最高 xhigh）
orca orchestration worker-start --environment local --agent pi --model grok-pool/grok-4.7 --effort xhigh --worktree current --spec-file "<调研问题.md>"

# Orca 备选（本机原生 grok 通道，如 grok-4.6）
orca orchestration worker-start --environment local --agent grok --model grok-4.6 --worktree current --spec-file "<调研问题.md>"
```

## 2. 独立入口原生通道（Codex / Pi CLI 与 Antigravity 子代理）

本机 `codex-cli 0.180.0` 实测 `-a never` 必须放在 `exec` 之前，且不可与 `--approve-for-me` 混用 `--sandbox`；末尾 `-` 表示由标准输入传入任务并关闭 stdin。非 Git 目录确认可信隔离后按需追加 `--skip-git-repo-check`。

```powershell
# ① 只读盲审（必加 --ephemeral 防串味；不适用于需看画面的体验审）
codex -a never exec --ephemeral -s read-only -C "<审查目录>" -m gpt-6.3-astra --effort high --json -

# ② 授权后首次代码实现（禁 --ephemeral！记录输出 JSON 中 thread.started 线程 ID）
codex -a never exec -s workspace-write -C "<隔离工作目录>" -m gpt-6.3-astra --effort high --json -

# ③ 原写手续修暖会话（精准续跑，不用 --last 猜测）
codex -a never exec -s workspace-write -C "<同一目录>" --json resume "<线程ID>" -

# ④ Grok 独立只读审查备选（仅承担静态审查，不含隔离实测；pi 无 -C 先切目录；必加 --no-mcp 防越权、--mode json 流式落盘防纯文本 0 字节假死；pwsh 下 --tools 加引号，"" | 关闭 stdin）
Set-Location -LiteralPath "<审查目录>" -ErrorAction Stop; New-Item -ItemType Directory -Force ".tmp\review-grok" | Out-Null
"" | pi --mode json --no-session --no-mcp --model grok-pool/grok-4.7 --thinking high --tools "read,grep,find,ls" -p "审 <指纹/范围>。先用 read 分段核读 <关键文件及调用点>，按需 grep。给出文件行号、触发条件、影响和未验项。" 1> ".tmp\review-grok\run.jsonl" 2> ".tmp\review-grok\stderr.log"
```

- **`pi --mode json` 有效性与防撑爆**：`-p` 只传短指令（列改动文件与关注点），勿塞大段 `git diff` 诱发免读码敷衍；`--mode json` 在模型报错或中止时退出码仍可能为 `0`，**勿凭退出码判通过或凭纯文本 0 字节判挂死**，须核对 `tool_execution_end`（确认已读目标源码，未核读的 `PASS` 记待审）及 `message_end`/`agent_settled` 终态；原始 `.jsonl` 留在 `.tmp/` 仅抽摘要，严禁整文件读入主控上下文。
- **⑤ Antigravity 子代理显式模型与多轮复审边界**：独立入口派子代理审查须显式指定目标模型（如 `Model: "Gemini Carbon (High)"`）并核实实际回执模型与家族，**勿依赖 `"inherit"` 静默继承主控同款模型**；首轮成品审查必开全新独立盲审，二轮起同范围小幅返工时有状态子代理可沿用原审查员增量续验（无状态 `codex --ephemeral` / `pi --no-session` 保持无状态并传中性复验清单 + 候选版间 diff），架构重写或扩围须重开全新盲审。

- **Windows `workspace-write` 沙箱分工与 ACL 避雷**：写手沙箱专注**改码 + 纯离线单测**；涉及 Docker（MySQL 8）、真实外网代理或桌面/Electron GUI 启停打包的真机验证，由主控在宿主机接力实测，失败再 `resume` 返工。建给 Codex 沙箱写入的隔离副本目录须用 `New-Item`/`mkdir`，存在 Windows ACL 继承受阻场景避免 Python `tempfile.mkdtemp()`（其 `0o700` ACL 缺宿主机继承权，会致 `CodexSandboxUsers` 新建文件锁死宿主机读写）。

## 3. 缩略拼图工具（多图浏览 & 视频抽帧桥接）

把多张截图（或从用户 `.mp4` 抽出的关键帧）拼成 `<350 KB` 带编号缩略网格图，防撑爆上下文；超 `max-images`（默认 24 张）时自动**首尾必保 + 均匀采样**并提示，不静默截丢片尾：

```powershell
python -X utf8 "$MMM_DIR\scripts\mmm_thumb.py" "<截图目录或图片路径...>" -o "<输出拼图.jpg>" --cols 3 --cell-width 480
```

## 4. 候选版基线与风险/脏改审计（`mmm_diff_audit.py`）

同时支持 **Git 仓库与无 `.git` 目录**，标准顺序：**开工记基准 SHA → 审前扫候选版净改动与暂存区风险 → 固定候选版 → 保存基线 → 独立审 → 核对基线**（退出码：`0`=机械未命中风险、`1`=命中高危且基线仍会落盘，已授权高危勿用 `&&` 盲串后续命令、`2`=阻断或报错；脚本 `PASS` 不替代高危语义判断与真机实测，范围不明时不把 `checked=0` 当已验）：

```powershell
# 扫描从开工基线到当前候选版与暂存区的完整净改动（覆盖多提交叠加与未提交变更；不传 --since 且工作区干净时仅有限兜底 HEAD~1..HEAD）
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>" --since "<开工SHA>"

# 固定候选版后先扫风险再落盘基线（遇非法 --since/Git 错不会覆盖旧基线），审后核对零脏改
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>" --since "<开工SHA>" --save-baseline "<项目路径>\.tmp\baseline.json"
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>" --check-clean "<项目路径>\.tmp\baseline.json"
# 若因需求变更/重构并经用户同意删改旧测试，追加 --allow-test-deletion-reason "<理由>"（注意：Git 仓扫描会自动扩展至仓库根目录，调用前确认目录范围已获授权）
```

## 5. Windows 审查隔离规程与实战避雷（纠偏即左移）

- **通用隔离步骤（A / B 类，主创停手后执行）**：
  1. **先扫风险再固定候选版**：Git 仓允许先做**本地 `git commit`**（仅交本任务改动；项目 `AGENTS.md` 另禁且用户未覆写除外；常规 `git push` 须对话或项目 rules 明确授权）；非 Git 目录或未追踪素材轻拷贝到 `bak/candidate-<时间>/`（排除 `.git`/`.godot`/`node_modules`/`__pycache__`/`bak`/`.tmp`，默认不用 `robocopy /MIR` 以防误清空目标，确需镜像删除须获明确授权并核对目标）。子 worktree 开工前核对提交/指纹防审错版。
  2. 跑 `--save-baseline` 留指纹；审查者不先读写手 `.tmp/` 自评，产物只写 `.tmp/review-<名>/`，独立随机端口与全新浏览器上下文；默认只停本任务启动的进程，操作或清理其他进程须核实归属并获用户明确授权。
  3. 审完跑 `--check-clean`；若为 `DIRTY` 先核对改动来源（防误回滚用户并行修改），确认审查污染则本轮作废再处理。
- **按类型隔离**：
  - **A 类（游戏 / 3D / 前端创意）**：重 GPU/桌面审查**串行**；Godot 审前隔离 `%APPDATA%\Godot\app_userdata\<项目名>`；Blender 多任务并行或无人值守审查优先用独立 `--background` 防冲突，确需操作实时窗口按用户指示或先确认后执行。
  - **B 类（普通全栈）**：审前查 `.env`——指向非 `localhost` 外部库/服务（或本地端口转发到外部环境）时默认不直接跑集成测试与迁移，改静态审查并明示“未验证”；若项目 rules 明确允许或用户指定，核对目标环境与风险后执行，未获准先问。
  - **C 类（高危改动，含后端与桌面客户端/凭据库）**：默认建全新空目录做物理副本，剔除 `.env*`、密钥与本地凭据/库，仅用一次性本地库/Mock；若真机联调确需使用真实凭据或外部环境（含是否向子代理传递测试凭据），先向用户说明影响范围并获明确同意后执行（默认优先主控宿主机单点跑），详见 [high-risk.md](high-risk.md)。
- **Windows 实战 4 条高频避雷**：
  1. **独立 GUI 启动慎用管道捕获**：Python 拉起可能继承管道导致死锁超时的独立 `.bat` / GUI 窗口时，避免 `capture_output=True`，改用文件重定向或 `DEVNULL`。
  2. **重度渲染优先 GPU + 先试帧**：Blender Cycles 等重渲染优先用显卡（HIP/CUDA）并先出 1 张低采试帧，防 CPU 100% 满载引发重启。
  3. **重启或久候先查状态与空壳文件**：遇重启或无回执先查 `orca orchestration worker-list` / `inbox` 或原任务进程，并检查近期 PNG/资源头字节是否全为 `0x00`。
  4. **Git 钩子预检与拦截诊断**：目标仓首次提交前或遇拦截时，只读核对 `git config --show-origin --show-scope --get-all core.hooksPath` 及实际生效路径；命中旧版 `mmm-guard/hooks` 时提醒迁移并说明影响，未经用户明确同意禁加 `--no-verify`、改钩子配置或移走共享目录。
