# 任务说明：<块名>（BRIEF）

> 协调者填写，存到 `<coordDir>/blocks/<块>/BRIEF.md`；变更目标、接口或验收标准属于方向变化，须经用户批准。注：`mmm-block run` 自动记录的是派工 `--prompt-file` 的 sha256，请务必把关键完成标准与体验红线同步写进派工提示词。

## 基本信息
- 块名：`<块>`        分支：`<分支>`        工作树：`<路径>`
- 任务类别：`<后端修复 / 测试 / 前端 / 网站 / 游戏 / 视频 / 文档 / 删除>`
- 风险等级：`normal` / `high`（涉及权限隐私边界、删除数据/字段/测试、或改动锁/事务/幂等并发语义一律标为 `high`）
- 写入与测试作者归属：`<如 claude-sonnet-5-5 写测、gpt-6.2-sol 或 gemini-4-neon 实现；risk=high 默认 Claude 写测 + Gemini Neon 实现以保留 GPT+Grok 双审资格>`（正式块无论 `normal`/`high` 均禁止静默兜底：走 **Orca 原生 worker** 写活时，`freeze-tests`/`commit` 须传 `--orca-dispatch <dispatch_id>`（可单独反查 Orca 真实生效模型，也可与 `--test-writer-model`/`--writer-model` 联用交叉核验；Orca 缺 `model` 时须同传）或显式传模型参数；协调者亲手编写须互斥传 `--coordinator-direct`；极高敏需进程级不可抵赖溯源时直接走 `mmm-block run --role test-writer/writer`）
- 异家把关审查：`<必须与写入模型及测试模型均不同家族！Normal 走 Codex 实现时默认派 grok-4.7 离线盲审；High 默认 Claude 写测 + Neon 实现 -> GPT-6.3-Astra + Grok 4.7 双审（Grok 受审计熔断且无 GPT 写测史时允许 gpt-6.2-sol --review-lens adversarial-security 替补）。本机 pi 仅留 Grok 时 GPT 盲审走脱敏快照原生 codex --sandbox read-only（Windows 若遇 ACL 拒读报码 2 零扣轮，切 Grok 或 pi GPT 渠道，禁降级 workspace-write）>`
- 环境避坑同步：开工前若 `<coordDir>/ENV-NOTES.md` 存在则先读；执行中踩到本机驱动/依赖/沙箱坑立即回报主控写入并同步在跑 worker。
- 轮数与熔断上限：**进度感知熔断（5 轮软提醒不打断 / 12 轮有效修复安全硬顶）**（单块裸提交 10 次软提醒 / 18 次硬顶；连续 2 次 `gate` 失败或连续 2 个 SHA 在同一问题点停滞 `FAIL` → 自动路由独立可用仲裁者；连续 4 个 SHA 缺陷数不收敛或回潮 → 硬停机向用户汇报；用户明确批准后最多一次性 `--override-round-cap --reason` 续杯 `+4` 轮）
- 时长与看门狗上限：**总时长 30 分钟**        无实质进展：**10 分钟**        纯思考零工具空转：**test-writer 6m / writer 8m / reviewer 10m**（版本/ACL 配置错 `2`、额度耗尽 `4`、认证失败 `7`、网络抖动 `8`、`test-writer` 零写入拦截 `10` 及审查瞬态失败均不计入修复轮数）

## 目标
<用一两句大白话说清楚要解决什么问题>

## 产品方向与体验验收（仅网站/游戏/视频/可视交互填写，普通后端可删）
- **目标用户与 5 秒看懂**：谁会用？打开页面/画面 5 秒内能不能一眼看懂这是干嘛的、下一步点什么？
- **开放创意选题比选**（开放题目必填）：先拟 2 个**有用且一眼懂**的候选方向（禁止默认钻进暗色博物馆/档案馆模板），经异家挑刺后选定其一（重大分歧或长视频/大网站暂停 10 秒请用户拍板）。
- **参考物必留段落/场次**（复刻/视频/游戏必填）：列出必须保留的核心镜头、时长或玩法细节，未经明确批准不得擅自删减或砍时长。
- **中途关键样品**：大规模写码/渲染前先验样品（网站=真浏览器首屏+一条核心操作；游戏=可玩核心循环；视频=分镜场次表+代表镜头预渲染）。
- **无剧透独立体验验收（`finish` 前必过，与代码盲审分开）**：由未参与制作的模型在不看作者说明的情况下实机打开真实页面/游玩/看成片 MP4，用大白话回答「这是干什么的、哪里让人困惑、对照参考缺了什么」，不过关不得 `finish`。

## 完成标准（可执行，带期望数字）
- 先跑红证据：`mmm-block.cmd red-check <块> -- <测试命令>` 确认未实现前新增测试按预期失败，再 `mmm-block.cmd freeze-tests <块> --test-writer-model <模型> [--orca-dispatch <id>]` 冻结（块内补测须先 `amend-tests` 再 `red-check --verify-red-on <旧SHA>` 后重新带作者参数 `freeze-tests`）
- 命令：`<验证命令>` → 期望：`<原始输出关键行>`
- 门槛：`mmm-block.cmd gate <块> <SHA> --full` 通过（测试 0 失败、不删测试、不偷塞未冻结测试、不私加 skip/xfail、构建与类型检查通过；并行多块时块内 gate 自动对照本块建块基线，合入后 gate 对照最新 `integration` 基线）

## 接口约定（按需并行时先定死，改它算方向变化；用户可见层保持单一主创）
<接口、字段、返回值>

## 允许修改的文件（同时写进 `blocks/<块>/allowed.txt`，一行一个路径或 glob）
- `<路径或 glob>`

## 禁止事项
- **通用本机铁律**：不对家目录 `~` / `$HOME` 整体执行 `Get-ChildItem -Recurse`、`find`、`rg`、`du`；不碰 `~/Desktop`、`~/Documents`、`~/OneDrive` 和 iCloud 目录；不直接跑 `Remove-Item`、`rm`、`del` 命令删除已有文件（替换或删除文件一律先移入备份目录 `bak/` 或 `~/Backups/`）。
- **分支与提交铁律**：不在工作树里直接 `git commit`、`git push`、改远端或动 `main`/`integration`（提交统一由协调者执行 `mmm-block.cmd commit`）。
- **沙箱与网络**：不自行安装系统依赖、不改代理配置；缺依赖或本机环境坑写进报告并回报主控记入 `<coordDir>/ENV-NOTES.md`。
- **项目专属禁区**（以 `<coordDir>/project.json` 为准）：不改动 `forbidden_files`、不触碰 `protected_path_regex` 所列私有目录、不杀或连接 `protected_ports` / `protected_pids` 守护进程。

## 报告与审查口径要求（写到 `<输出文件>`）
- 实现/测试报告：每个数字后面附复现命令和原始输出关键行；标明「实测」还是「推断」；列出修改文件及未完成项。
- 盲审报告：末尾必须明确给出独立行 `VERDICT: PASS` 或 `VERDICT: FAIL`，并显式区分 **`BLOCKING`**（阻塞项）与 **`ADVISORY`**（非阻塞建议）。脚本判有效 `FAIL` 的硬性最低要求为至少 1 处精确 `文件:行号` 及 >=20 折叠字符的实质缺陷说明；为便于快速定责与提升审计等级（`strong`），建议每条 `BLOCKING` 补齐三要素（① **精确 `文件:行号`**、② **违反的契约/不变量**、③ **具体运行期/安全后果**），禁止以风格/命名偏好阻塞交付；R2+ 复审仅核验上一轮 `BLOCKING` 项及增量 diff 回归，新增 `BLOCKING` 须附**生产可达证据**，理论/假设性建议一律归 `ADVISORY`（视觉/产品体验问题走独立体验验收，不强塞进代码盲审裁决器）。
