# 交接记录：<块名>（HANDOFF）

> 存放在 `<coordDir>/blocks/<块>/HANDOFF.md`。叫停、额度耗尽、跨会话交接或协调者被打断时必须更新。恢复时先核对本文件、`blocks/<块>.state` 和 `events.jsonl` 三者一致后再继续。

- 更新时间：`<YYYY-MM-DD HH:MM TZ>`        更新人：`<协调者模型>`
- 状态：`in_progress` / `cancelled` / `done`（与 `blocks/<块>.state` 第一行一致）
- 暂停原因：额度耗尽（预计恢复 `<时间>`）/ 用户叫停 / 等待决策 / 无
- 分支：`<分支>`        最后提交：`<完整 SHA>`（`<说明>`）        工作区：干净 / 有未提交改动
- 先跑红记录：`red_check` 已通过 / 未执行（日志路径 `<路径>`）
- 门槛：`gates/<SHA>.json` 结论 `pass` / `fail` / `direction`，或「尚未运行」
- 异家审查：`<审查模型、结论、报告路径>`；已失败 `<n>` 个 SHA（进度感知熔断：有效修复 5 轮软提醒 / 12 轮安全硬顶；同点停滞连续 2 个 SHA 交 `status` 推荐的独立可用仲裁者，顺位 `claude-opus-5-5 → gpt-6.3-astra → gpt-6.2-astra → gemini-4-neon → grok-4.7`；连续 4 个 SHA 不收敛硬停机向用户汇报）

## 块元数据（冻结/提交时优先传 `--test-writer-model` / `--writer-model` / `--orca-dispatch` 或 `--coordinator-direct`，补充项用 `mmm-block note <块> ...` 写入）
- `test_writer_model`：`<如 claude-sonnet-5-5>`        `writer_model`：`<如 gpt-6.2-sol / gemini-4-neon；high 默认 Neon 保留 GPT+Grok 双审>`        `reviewer_model`：`<必须与写手及测试手均异家；Windows 优先原生 codex --sandbox read-only / pi 下的 gpt-6.3-astra 与 pi 下的 grok-4.7；macOS 沙箱可含 claude-opus-5-5 / gemini-4-neon>`
- `task_class`：`<后端修复 / 测试 / 前端 / 文档 / 删除>`        `risk`：`normal` / `high`
- `tokens`：`<数量或未知>`        `wall_clock`：`<分钟>`        `attempts`：`<n>`        `gate_failed`：`<挂过的门槛或无>`
- `finding`：`<编号 | confirmed / false-positive | 核对依据>`
- `escape`：`<后续发现的漏网缺陷，追溯到哪次审查>`

## 已完成事项（每条附命令 + 原始输出关键行）
- 

## 下一步行动
1. `<具体动作，由哪个模型执行>`

## 阻塞项
- `<需要谁决定什么，若无写「无」>`
