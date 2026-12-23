# 任务说明：<块名>（BRIEF）

> 协调者填写，存到 `<coordDir>/blocks/<块>/BRIEF.md`；派工时自动记录 sha256 到事件日志。修改本说明属于方向变化，须经用户批准。

## 基本信息
- 块名：`<块>`        分支：`<分支>`        工作树：`<路径>`
- 任务类别：`<后端修复 / 测试 / 前端 / 文档 / 删除>`
- 风险等级：`normal` / `high`（涉及权限隐私边界、删除数据/字段/测试、或改动锁/事务/幂等并发语义一律标为 `high`）
- 写入与测试作者归属：`<如 claude-sonnet-5-5 写测、gpt-6.2-sol 或 gemini-4-neon 实现；risk=high 默认 Claude 写测 + Gemini Neon 实现以保留 GPT+Grok 双审资格>`（正式块无论 `normal`/`high` 均禁止静默兜底：走 **Orca 原生 worker** 写活时，`freeze-tests` 须传 `--test-writer-model <模型>`，`commit` 须传 `--writer-model <模型>`，强烈建议同时附 `--orca-dispatch <dispatch_id>` 反查 Orca 核验工作树与真实 agent/model；协调者亲手编写须互斥传 `--coordinator-direct`；极高敏需进程级不可抵赖溯源时直接走 `mmm-block run --role test-writer/writer`）
- 异家把关审查：`<必须与写入模型及测试模型均不同家族！本机 pi 仅留 Grok 时，GPT 盲审/仲裁自动在脱敏只读快照上跑原生 codex --sandbox read-only（codex_ro_sandbox，审查陌生不可信三方仓优先派 pi 下的 grok-4.7）；配了 pi GPT 渠道与 Grok 全只读角色走 pi + pi_ro_guard.ts（isolation_verified=true）；risk=high 严禁 --self-review，默认须 2 份不同家族独立只读盲审（GPT-6.3-Astra + Grok 4.7；Grok 受审计熔断开启且无 GPT 写测史时允许 gpt-6.2-sol --review-lens adversarial-security 替补）>`
- 轮数与熔断上限：**进度感知熔断（5 轮软提醒不打断 / 12 轮有效修复安全硬顶）**（单块裸提交 10 次软提醒 / 18 次硬顶；连续 2 次 `gate` 失败或连续 2 个 SHA 在同一问题点停滞 `FAIL` → 自动路由独立可用仲裁者；连续 4 个 SHA 缺陷数不收敛或回潮 → 硬停机向用户汇报；正常收敛修复不误杀；用户明确批准后最多一次性 `--override-round-cap --reason` 续杯 `+4` 轮）
- 时长与看门狗上限：**总时长 30 分钟**        无实质进展：**10 分钟**        纯思考零工具空转：**test-writer 6m / writer 8m / reviewer 10m**（额度耗尽 `4`、认证失败 `7`、网络抖动 `8`、`test-writer` 零写入拦截 `10` 及审查瞬态失败均不计入修复轮数）

## 目标
<用一两句大白话说清楚要解决什么问题>

## 完成标准（可执行，带期望数字）
- 先跑红证据：`mmm-block.cmd red-check <块> -- <测试命令>` 确认未实现前新增测试按预期失败，再 `mmm-block.cmd freeze-tests <块> --test-writer-model <模型> [--orca-dispatch <id>]` 冻结（块内补测须先 `amend-tests` 再 `red-check --verify-red-on <旧SHA>` 后重新带作者参数 `freeze-tests`）
- 命令：`<验证命令>` → 期望：`<原始输出关键行>`
- 门槛：`mmm-block.cmd gate <块> <SHA> --full` 通过（测试 0 失败、不删测试、不偷塞未冻结测试、不私加 skip/xfail、构建与类型检查通过）

## 接口约定（前后端并行时先定死，改它算方向变化）
<接口、字段、返回值>

## 允许修改的文件（同时写进 `blocks/<块>/allowed.txt`，一行一个路径或 glob）
- `<路径或 glob>`

## 禁止事项
- **通用本机铁律**：不对家目录 `~` / `$HOME` 整体执行 `Get-ChildItem -Recurse`、`find`、`rg`、`du`；不碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 和 iCloud 目录；不直接跑 `Remove-Item`、`rm`、`del` 命令删除已有文件（替换或删除文件一律先移入备份目录 `bak/` 或 `~/Backups/`）。
- **分支与提交铁律**：不在工作树里直接 `git commit`、`git push`、改远端或动 `main`/`integration`（提交统一由协调者执行 `mmm-block.cmd commit`）。
- **沙箱与网络**：不自行安装系统依赖、不改代理配置；缺依赖写进报告由协调者处理。
- **项目专属禁区**（以 `<coordDir>/project.json` 为准）：不改动 `forbidden_files`、不触碰 `protected_path_regex` 所列私有目录、不杀或连接 `protected_ports` / `protected_pids` 守护进程。

## 报告与审查口径要求（写到 `<输出文件>`）
- 实现/测试报告：每个数字后面附复现命令和原始输出关键行；标明「实测」还是「推断」；列出修改文件及未完成项。
- 盲审报告：末尾必须明确给出独立行 `VERDICT: PASS` 或 `VERDICT: FAIL`，并显式区分 **`BLOCKING`**（阻塞项）与 **`ADVISORY`**（非阻塞建议）。脚本判有效 `FAIL` 的硬性最低要求为至少 1 处精确 `文件:行号` 及 >=20 折叠字符的实质缺陷说明；为便于快速定责与提升审计等级（`strong`），建议每条 `BLOCKING` 补齐三要素（① **精确 `文件:行号`**、② **违反的契约/不变量**、③ **具体运行期/安全后果**），禁止以风格/命名偏好阻塞交付；R2+ 复审仅核验上一轮 `BLOCKING` 项及增量 diff 回归，新增 `BLOCKING` 须附**生产可达证据**，理论/假设性建议一律归 `ADVISORY`。
