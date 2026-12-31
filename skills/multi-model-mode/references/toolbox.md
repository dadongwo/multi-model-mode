# 日常按需工具箱与 Windows 隔离规程（v5.0.0）

> 跨模型派活、联网调研、并发工作区、中断纠偏与暖会话续跑**全部使用 Orca 原生命令**（现跑 `orca skills get orchestration` 读取准确用法），已彻底归档历史 `mmm-block` 与 `mmm_quota.py`。

```powershell
$MMM_DIR = if ($env:MMM_HOME) { $env:MMM_HOME } else { "$HOME\.gemini\config\skills\multi-model-mode" }
```

---

## 1. 联网 / X 一手调研（Orca 原生派 Grok）

需要最新文档、版本变更或 X 一手讨论时，直接通过 Orca 原生 `orchestration` 派发 Grok（调研请放临时空目录或仅写 `.tmp/research/`，勿在已锁基线的项目根改源码）：

```powershell
# 首选（本机 Pi 池 grok-4.7，支持最高 xhigh）
orca orchestration worker-start --environment local --agent pi --model grok-pool/grok-4.7 --effort xhigh --worktree current --spec-file "<调研问题.md>"

# 备选（本机原生 grok 通道，如 grok-4.6）
orca orchestration worker-start --environment local --agent grok --model grok-4.6 --worktree current --spec-file "<调研问题.md>"
```

## 2. 轻量静态代码审查（原生只读沙箱）

纯代码逻辑需要静态挑刺时，直接用原生 Codex 只读沙箱（不适用于需要真机运行/看画面的体验审查）：

```powershell
codex exec --ephemeral --skip-git-repo-check --sandbox read-only -C "<项目路径>" -m gpt-6.3-astra --effort high -o "<审查报告.md>" -
```

## 3. 缩略拼图工具（多图浏览 & 视频抽帧桥接）

把多张截图（或从用户 `.mp4` 抽出的关键帧）拼成 `<350 KB` 带编号缩略网格图，防撑爆上下文；超 `max-images`（默认 24 张）时自动**首尾必保 + 均匀采样**并提示，不静默截丢片尾：

```powershell
python -X utf8 "$MMM_DIR\scripts\mmm_thumb.py" "<截图目录或图片路径...>" -o "<输出拼图.jpg>" --cols 3 --cell-width 480
```

## 4. 候选版基线与 1 秒风险/脏改审计（`mmm_diff_audit.py`）

同时支持 **Git 仓库与无 `.git` 普通目录**；记录源码与敏感文件（`.env*`、`*.sqlite*` 等）SHA256 指纹：

```powershell
# 扫描改动与高危模式（Git 仓查 diff + 删测/跳测；非 Git 目录查高危路径/模式）
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>"

# 独立审查前后核对源码与敏感文件零误改（先留指纹到 .tmp/，审后校验）
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>" --save-baseline "<项目路径>\.tmp\baseline.json"
python -X utf8 "$MMM_DIR\scripts\mmm_diff_audit.py" --cwd "<项目路径>" --check-clean "<项目路径>\.tmp\baseline.json"
```

## 5. Windows 审查隔离规程与实战避雷（纠偏即左移）

- **通用隔离步骤（A / B 类，主创停手后执行）**：
  1. **留候选版快照并核对指纹**：Git 仓允许先做一次**本地 `git commit`**（严禁 `git push`）；非 Git 目录或未追踪素材轻拷贝到 `bak/candidate-<时间>/`（排除 `.git`/`.godot`/`node_modules`/`__pycache__`/`bak`/`.tmp`，**严禁用 `robocopy /MIR`**）。若在子 worktree 审查，开工先核对提交/基线指纹，防止审错版本。
  2. 跑 `--save-baseline` 留指纹；审查者不先读写手 `.tmp/` 自评，产物一律写 `.tmp/review-<名>/`，使用独立随机端口与全新浏览器上下文，**严禁通杀非自己启动的进程**。
  3. 审完跑 `--check-clean`；若为 `DIRTY` 则本轮审查作废并核对回滚。
- **按类型隔离**：
  - **A 类（游戏 / 3D / 前端创意）**：重 GPU 或占桌面审查一律**串行**；Godot 审前备份或隔离 `%APPDATA%\Godot\app_userdata\<项目名>`；Blender 只跑独立 `--background`，禁碰桌面共享实时窗口。
  - **B 类（普通全栈）**：审前检查 `.env`——指向非 `localhost` 外部库/服务时禁止跑集成测试与迁移，改静态审查并在报告中明示“未验证”。
  - **C 类（高危后端）**：建全新空目录做物理副本，物理剔除 `.env*`、密钥与本地库，仅用一次性本地库/Mock 并先获用户授权，详见 [high-risk.md](high-risk.md)。
- **Windows 实战 3 条高频避雷**：
  1. **测 `.bat` / GUI 启动禁抓管道**：Python 调用 `cmd /c run.bat` 等拉起独立 GUI 窗口时，**严禁使用 `capture_output=True`**（GUI 子进程继承 stdout/stderr 管道会导致脚本无限死锁超时），改用文件重定向或 `DEVNULL`。
  2. **重度渲染优先 GPU + 先试帧**：Blender Cycles 等重渲染优先启用本机显卡（HIP/CUDA）并先出 1 张低采试帧，避免长时间多核 CPU 100% 满载引发整机重启。
  3. **重启或久候先查状态与空壳文件**：遇机器/服务端重启或长时间无回执，先跑 `orca orchestration worker-list` / `inbox` 核实是否已交卷（防漏唤醒），并检查近期落盘 PNG/资源头字节是否全为 `0x00`（未刷盘坏文件）。
