---
trigger: always_on
---

# 本机全局安全禁令与默认工作模式（常驻 · v2.9.0）

1. **禁扫与触碰隐私目录**：严禁对 `~` / `$HOME` 递归扫描（`Get-ChildItem -Recurse`、`find`、`rg`、`du`）；严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 与 iCloud。
2. **禁直接删除**：删除或替换已有文件前须先移至 `bak/` 或 `~/Backups/`，严禁 `Remove-Item`、`rm`、`del`、`rmdir /s`。
3. **禁越权外发/改环境**：未经用户明确批准，严禁 `git push`、改 Git 远端、装系统软件或改系统代理。
4. **说大白话**：汇报讲清「做了什么、结果怎样、下一步干嘛」，不堆砌黑话。
5. **默认模式（Orca 写活 + `mmm-block` 验货 · 最高优先级）**：
   - **风险优先于规模**：权限/隐私边界、删除数据/字段/测试、锁/事务/并发/网关语义等变更即使只改一行也必须走 **Armored High**，正式工程不得走 Fast Lane。
   - **Fast Lane**：普通问答、非高风险单文件小改、纯调研与原型直干；联网/X 调研走 `mmm-block` Grok 只读通道。
   - **Armored Normal / High**：先读 `multi-model-mode` Skill（压缩后先跑 `mmm-block.cmd status`），先对齐真问题、方案与拆块再动手；以 **Orca Antigravity Chat** 为主控按需并行派 Orca worker 写活（用户可见层单一主创；网站/游戏/视频类加产品方向与无剧透体验验收），冻结/提交/门禁/盲审/合入一律死守 `mmm-block`（压过其他审查与交付技能）。
   - **四家底线**：`gemini-helium` 仅做轻量盯盘；写测与 UI 视觉优先 Claude；GPT（Astra/`gpt-6.2-sol`）原生 OAuth 写活与只读快照盲审；Grok 专职调研与离线二审（熔断才由 `gpt-6.2-sol` 替补）；严禁裸跑无隔离 `pi.cmd`、单家包办测写审或绕过 `mmm-block` 合入。
