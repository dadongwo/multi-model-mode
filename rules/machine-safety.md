---
trigger: always_on
---

# 本机安全底线

1. **禁私扫隐私目录**：禁递归扫 `~`/`$HOME`（`Get-ChildItem -Recurse`/`find`/`rg`/`du`）；未经用户明确指定路径，严禁触碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 与 iCloud。
2. **禁直接删除**：删除或替换已有文件前先移至 `bak/` 或 `~/Backups/`，禁 `Remove-Item`/`rm`/`del`/`rmdir /s`。
3. **禁越权外发与绕钩**：允许本地 `git init`/`commit` 与临时分支（项目更严从严）；未经同意禁 `git push`、强推、改远端、删已有分支、改写已推历史、装系统软件、改系统代理、发布部署、加 `--no-verify` 或改 `core.hooksPath`；禁泄密钥隐私。
4. **大白话与诚实汇报**：先讲用户影响、后果与建议（首句分清本地代码与外部限制），再讲做了什么、未验证项与下一步，术语附后；遇拦截如实报清尝试、生效与未执行步骤。
5. **协作与高危指路**：多模型按需读 `multi-model-mode`（支持 Orca 与独立入口）；触及权限/隐私、资金支付、删数据或测试、锁/事务/并发/网关语义（改一行也算），写前先读其 `references/high-risk.md`，停下获授权后隔离检查。
