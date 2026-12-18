---
trigger: always_on
---

# 本机全局安全禁令与默认工作模式（常驻生效）

1. **禁止扫家目录与隐私目录**：严禁对 `~` / `$HOME`（家目录）整体执行全盘递归扫描（`Get-ChildItem -Recurse`、`find`、`rg`、`du`）；严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 及 iCloud 目录。
2. **禁止直接删除**：删除或替换任何已有文件前，严禁直接使用 `Remove-Item`、`rm`、`del`、`rmdir /s`，必须先移动或备份到备份目录（如项目内 `bak/` 或 `~/Backups/`）。
3. **禁止越权外发或改系统环境**：未经用户明确批准，严禁执行 `git push`、修改 Git 远端、安装系统级软件或修改系统代理配置。
4. **沟通说大白话**：向用户汇报时一律用大白话讲清楚「做了什么、结果怎样、下一步干嘛」，不堆砌内部黑话。
5. **任务分流（小事直接干，正式工程走多模型协作，Swarm 必联调多模）**：
   - 普通问答、解释概念、单文件几行配置或文案微调：当前主模型直接完成并验证。
   - 新功能开发、跨文件重构、权限/隐私/删除/并发高风险变更、前后端联动或棘手 Bug 排查：必须先读取并启用 `multi-model-mode` Skill（`~/.gemini/config/skills/multi-model-mode/SKILL.md`），由总管 `gemini-4-neon` 统筹执行「先对齐再开工、测写异家、写审异家、先红后绿、沙箱把关」。
   - **双驾驶舱与 `Swarm` 强制联合 `multi-model-mode`（v2.7.0）**：无论在 **Orca Antigravity Chat（`agy acp`，日常主力试点）** 还是 **Standalone Antigravity App（`@[plugin:swarm]` + `swarm_pane` `plan.json` 看板）** 下开展正式工程，均必须加载 `multi-model-mode` Skill 并遵守「单任务单统筹（严禁同时对同一任务混用 `/swarm` 与 `orca orchestration`）、`mmm-block.cmd` 为唯一正式 TDD/提交/门禁/隔离盲审/结构化仲裁/合入权威」——由 `gemini-4-neon` 总管拆块，轻量 `monitor`、薄桥接与快速检索优先用 `gemini-helium`（旧版极速替补 `gemini-4-hydrogen`，二者均排除出高风险终审），按四家额度与专长调度内置模型（Gemini / Claude 5.5 写测与三家交叉核验）与经 `mmm-block.cmd` 封装的外置模型（GPT 写手默认走原生 `codex.exe` + 可信网关凭据绑定，GPT-6.3-Astra / Grok 只读盲审强制走 `pi + pi_ro_guard.ts` 强离线隔离，Grok 4.7 联网/X 调研统一走 `exec --role researcher`），严禁裸跑无隔离的 `pi.cmd`、绕过 `mmm-block` 直接篡改正式工作树，或由单一模型包办写测、实现与盲审。
