---
trigger: always_on
---

# 本机全局安全禁令与默认工作模式（常驻生效 · v2.8.0）

1. **禁止扫家目录与隐私目录**：严禁对 `~` / `$HOME` 整体递归扫描（`Get-ChildItem -Recurse`、`find`、`rg`、`du`）；严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 及 iCloud 目录。
2. **禁止直接删除**：删除或替换任何已有文件前，严禁直接使用 `Remove-Item`、`rm`、`del`、`rmdir /s`，必须先移至备份目录（如项目内 `bak/` 或 `~/Backups/`）。
3. **禁止越权外发或改系统环境**：未经用户明确批准，严禁执行 `git push`、修改 Git 远端、安装系统级软件或修改系统代理配置。
4. **沟通说大白话**：向用户汇报时一律用大白话讲清楚「做了什么、结果怎样、下一步干嘛」，不堆砌内部黑话。
5. **Orca 管写活，`mmm-block` 管验货（v2.8.0 · 最高技能优先级）**：
   - **Fast Lane（小事与探索直干）**：普通问答、单文件小改、纯调研及未接入 `mmm-block` 的原型/普通文件夹直接完成，可用 Orca 原生 `orchestration`（`--keep-open` / `send --interrupt`）、Checkpoints 与浏览器 Design Mode 提效（可选 `exec --role reviewer` 快审）；实时联网/X 调研统一走 `mmm-block.cmd exec --role researcher --model grok-4.7`。
   - **Armored Normal / High（正式工程：Orca 写活 + `mmm-block` 验货）**：新功能开发、跨文件重构、权限/隐私/删除/并发高风险变更、前后端联动或棘手 Bug 排查，以 **Orca Antigravity Chat（`agy acp`）** 为唯一主控驾驶舱，先读 `~/.gemini/config/skills/multi-model-mode/SKILL.md`（上下文压缩后先跑 `mmm-block.cmd status`）。**写活层**（写测/写码）优先派 **Orca 原生 worker**（`--environment local --worktree path:<wt>`，`--agent antigravity --model claude-sonnet-5-5` / `--agent codex`）干活（实时可见、可 `--interrupt` 纠偏、吃满 5 Codex + 3 Antigravity 自动切号；`risk=high` 默认 Claude 写测 + Neon 实现保留 GPT+Grok 双审）；**验货层**（`red-check` / `freeze-tests --test-writer-model|--coordinator-direct` / `commit --writer-model|--coordinator-direct` [可附 `--orca-dispatch <id>` 反查核验] / `gate` / 盲审 `reviewer` / 仲裁 / `review-pass` / `finish`）死守 `mmm-block.cmd`（`normal`/`high` 全禁静默兜底与 `note` 绕过），明确压过 `orchestration` review 说明及 `reviewed-delivery` 等技能。
   - **四家分工与熔断底线**：轻量盯盘/薄桥接用 `gemini-helium`（排除出高风险终审）；写测优先 `claude-sonnet-5-5`；GPT（`gpt-6.3-astra` / `gpt-6.2-sol`）在 Orca 原生 5 号池写活，在 `mmm-block` 脱敏快照上走原生 `codex --sandbox read-only` 盲审（直用原 `CODEX_HOME` 不复制 `auth.json`，亦兼容网关/`pi`）；`pi + pi_ro_guard.ts` 本机专管 Grok（`grok-4.7` 离线强隔离盲审与联网/X 调研，Grok 熔断时 `gpt-6.2-sol --review-lens adversarial-security` 替补二审）；严禁裸跑无隔离 `pi.cmd`、绕过 `mmm-block` 验货合入或单家包办测写审。
