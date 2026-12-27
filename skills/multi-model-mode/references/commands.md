# 调用命令、把关脚本与在用模型清单（v2.9.0 · Orca-First · Windows PowerShell & Bash 对照）

## 一、环境变量与各家额度查询（Quota & Readiness Check）

协调者在开工前、或怀疑某个渠道限流时，先设置 `MMM_HOME` 并运行以下命令核对额度与连接状态：

### Windows PowerShell（本机默认）
```powershell
$env:MMM_HOME = if ($env:MMM_HOME) { $env:MMM_HOME } else { "$HOME\.gemini\config\skills\multi-model-mode" }
$MMM = "$env:MMM_HOME\scripts\mmm-block.cmd"

# 1. 一键查看四家额度与号池明细（v2.8.0 三通道并发，默认总超时 45s，无需锁与 coordDir）：
#    同时输出 Gemini/Claude (agy usage --json，正确识别 disabled) + Codex 账号（原生 OAuth 自动读取 Orca 托管列表 orca_native_oauth / codex_native_oauth；代理模式诚实识别 external_proxy）+ Grok sub2api 号池（抑制过期账期、显示暂停/过载截止时间）
& $MMM quota
& $MMM quota --json           # 结构化 JSON 输出（含 gateway_mode: orca_native_oauth / codex_native_oauth / local_cockpit / external_proxy / remote_lan / remote）
& $MMM quota --no-agy         # 仅查 Codex + Grok 号池（秒出）
& $MMM quota --timeout 45     # 显式指定三通道共享单调截止时间（秒）

# 单查 Gemini 4 与 Claude 5.5 精确剩余额度（agy 1.6.2 原生子命令）：
& "$env:LOCALAPPDATA\agy\bin\agy.exe" usage --json

# sub2api Grok 号池管理员密钥（仅存用户级环境变量，绝不写进配置文件；所有派工子进程会自动剔除该变量）：
# [Environment]::SetEnvironmentVariable("MMM_SUB2API_ADMIN_KEY", "<你的sub2api管理员密钥>", "User")

# 2. Codex / GPT 认证解析：支持原生官方 Codex OAuth 与 Cockpit/代理网关双模式（v2.8.0）：
#    原生 OAuth 模式（默认，无需 Cockpit/Pi 重复登录）：当未设 MMM_CODEX_BASE_URL/MMM_CODEX_API_KEY、config.toml 为默认/openai 且 ~/.codex/auth.json 含有效 ChatGPT OAuth 凭据时自动启用；直指原 CODEX_HOME + -c 传参（不复制 auth.json 防一次性 refresh token 互踢）；当 pi 仅留 Grok 时，GPT reviewer/arbitrator 亦自动在脱敏快照上跑原生 codex exec --sandbox read-only（isolation_level="codex_ro_sandbox"）。
#    网关/代理模式：base_url 解析顺序为 MMM_CODEX_BASE_URL -> ~/.codex/config.toml 当前选中 model_provider 的 base_url -> http://localhost:60031/v1；
#    密钥解析顺序：MMM_CODEX_API_KEY -> OPENAI_API_KEY -> ~/.codex/auth.json -> ~/.codex/config.toml 当前选中 provider 的 experimental_bearer_token（单快照读取防 TOCTOU）；
#    凭据绑定：默认仅放行 loopback / RFC1918 私有局域网；公网 HTTPS 须显式设 MMM_ALLOW_REMOTE_CODEX_GATEWAY=1（公网 HTTP 永远拒绝）；
#    来自 config.toml 的 experimental_bearer_token 无论是否 loopback 均严格校检 canonical_destination 一致（防跨端口/跨目标串用），不匹配即退码 7。
# 仅在需要显式覆盖时才设置环境变量：
# $env:MMM_CODEX_API_KEY = "agt_codex_<你的密钥>"
# $env:MMM_CODEX_BASE_URL = "http://localhost:60031/v1"  # 或本机代理/RFC1918 局域网网关地址
# $env:MMM_ALLOW_REMOTE_CODEX_GATEWAY = "1"              # 仅在确需访问公网 HTTPS 网关时显式启用
# $env:MMM_CODEX_BIN = "<原生 codex.exe 绝对路径>"        # 显式指定兼容原生 codex 二进制（优先于自动发现）
# $env:MMM_STRICT_CODEX_VERSION = "1"                    # 未知/无法解析的 codex 版本也直接阻断
# $env:MMM_CODEX_MODEL_MAP = "gpt-6.2-sol=gpt-6.1-sol"   # 若需将逻辑模型名映射到网关其他可用模型 ID
# $env:MMM_GPT_WRITER_RUNNER = "pi"                      # 如需临时退回 pi 跑 GPT 写手
# $env:MMM_COORD_MODEL = "gemini-4-neon"                 # 覆写协调者直提交归属模型（优先级：--writer-model > MMM_COORD_MODEL > project.json > gemini-4-neon）
# $env:MMM_GROK_CIRCUIT_FILE = "<自定义路径>"             # 可选：自定义 Grok 熔断状态缓存文件路径（测试模式默认不写宿主目录；高风险准入仍以 events.jsonl 为准）

# 3. 查看 Grok (`grok-pool`) 渠道状态（本机 pi 仅保留 Grok，GPT 统一在 Orca / 原生 codex 中使用）
pi auth check --provider grok-pool
# 若其他机器为 pi 配置了 GPT 网关渠道，可额外检查：pi auth check --provider codex-pool

# 若某家族本周额度已归零（例如 Claude 为 0%），可声明跳过该家族作为仲裁候选：
# $env:MMM_UNAVAILABLE_FAMILIES = "claude"
```

### Git Bash / macOS / Linux
```bash
export MMM_HOME="${MMM_HOME:-$HOME/.gemini/config/skills/multi-model-mode}"
agy usage --json
pi auth check --provider codex-pool
pi auth check --provider grok-pool
```

> 注：`mmm-block` 会自动读取 `config/models-policy.json` 与 `~/.pi/agent/models.json` 识别本机配置的 `codex-pool` / `grok-pool`（兼容 `sub2api-grok`，亦可通过 `MMM_PI_GPT_PROVIDER` / `MMM_PI_GROK_PROVIDER` 覆盖）。

---

## 二、`mmm-block` 把关脚本全套命令（PowerShell 统一入口）

脚本路径：`"$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"`（所有改动类命令均要求持锁并设置 `$env:MMM_COORD_OWNER = "<协调者名>"`；只读查询命令 `quota` / `status` / `list` / `get` / `show` 与独立执行器 `exec` 无需持锁）。

### 1. 只读全景体检（`status`，开工/续传第一步）
```powershell
$MMM = "$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"
$ORCA = "$env:LOCALAPPDATA\Programs\orca\resources\bin\orca.exe"

# 总览当前锁持有者、所有活跃块与预算概览：
& $MMM status

# 查看单个块的完整状态（轮次/提交/FAIL 预算、冻结与修订窗口、门禁/盲审缺口、孤儿 spawn 与已合并未 finish 提示、可用独立仲裁者与下一步建议命令）：
& $MMM status <block>

# 幂等回收已死亡且缺少 exit 事件的孤儿 spawn（需持锁，绝不触碰存活进程）：
& $MMM status --reap-orphans [block]
```

### 2. 首次接入初始化、持锁、释放与接管
```powershell
$env:MMM_COORD_OWNER = "main-coord"

# [新仓库首次接入专用] 一键配好 mmm.coordDir、project.json、Git 守卫钩子、integration 分支与 baseline.json：
& $MMM init --coord-dir "$HOME\coord\<项目名>" --gate-cmd "python -m pytest -q"

# 日常开工持锁 / 强制接管 / 释放：
& $MMM lock main-coord
& $MMM lock main-coord --force
& $MMM unlock main-coord

# 更新本地全局 Git 守卫钩子（~/.config/mmm-guard/hooks）：
& $MMM install-hooks
```

### 3. 新建块与分支隔离（`new`）
```powershell
# 自动打备份分支、记录不可变 base_sha、建独立 worktree、克隆依赖、初始化 BRIEF.md 与 allowed.txt
# 涉及权限/隐私边界、删除数据/字段/测试、或锁/事务/并发语义变更时，必须加 --risk high
& $MMM new <block> --branch <branch> --base integration --risk normal
```

### 4. 先写测试、真跑红验证、测试冻结、块内修订与 TDD 豁免
```powershell
# [前置必检] 首次对该仓库使用 --worktree "path:<块worktree路径>" 派 Orca worker 前，请先确保已按第 10 节完成：
#   orca repo add --path "<仓库根目录>" --json && orca repo set --repo "path:<仓库根目录>" --external-worktree-visibility show --json
# 否则 Orca 会识别不到 mmm-block new 建出的外部 worktree。

# 1) 写先红测试（推荐：用 Orca 原生 worker 进本块 worktree 编写，实时可见且吃满多账号切号；
#    注意本机 Orca 无独立 claude agent，claude-sonnet-5-5 / claude-opus-5-5 均挂在 antigravity agent 下，走它才吃满 3 个 Antigravity 账号自动切号；无界面场景回退 mmm-block run --role test-writer）：
& $ORCA orchestration worker-start --environment local `
  --spec "按 TEST-TASK.md 编写先红测试（仅改 test_globs 测试文件）" --task-title "<block>-test-writer" `
  --worktree "path:<块worktree路径>" --agent antigravity --model claude-sonnet-5-5 --effort medium --keep-open --json
# [无界面 CLI 兜底写法]：
# & $MMM run <block> --role test-writer --model claude-sonnet-5-5 --prompt-file <coordDir>\blocks\<block>\work\TEST-TASK.md --out <coordDir>\blocks\<block>\work\TEST-OUT.md

# 2) 在隔离副本中验证全部新增/修改的目标测试文件均真实断言跑红，并写入 red-check.json：
& $MMM red-check <block> -- python -m pytest tests/test_xxx.py

# 3) 核对哈希一致后写入扁平 frozen-tests.json 与 frozen-meta.json（无论 normal/high，无 run --role test-writer 记录时均强制显式归属，禁止静默留空：Orca worker 写测可传 --orca-dispatch <dispatch_id> 反查 Orca 核验工作树与真实生效模型（可与 --test-writer-model 联用交叉核验；若 Orca 未返回 model 字段则须同传 --test-writer-model），或显式传 --test-writer-model <模型>；协调者亲写互斥传 --coordinator-direct）：
& $MMM freeze-tests <block> --test-writer-model claude-sonnet-5-5 --orca-dispatch <dispatch_id>

# [块内受控增改测试专用] 审查指出需要补测时，严禁私删冻结文件，走标准修订窗口：
& $MMM amend-tests <block> --reason "补测并发重入边界用例"
#   -> 修改/补充测试后，在旧 SHA 隔离快照上验证新测试真实跑红（零污染当前工作树）：
& $MMM red-check <block> --verify-red-on <old_sha> -- python -m pytest tests/test_xxx.py
#   -> 重新冻结（自动归档旧映射到 bak/frozen-tests.vN.json 并刷新 frozen_digest，旧版审查自动失效；无修测派工记录时 normal/high 同样必传 --test-writer-model / --orca-dispatch 或 --coordinator-direct）：
& $MMM freeze-tests <block> --test-writer-model claude-sonnet-5-5
#   -> 若放弃本次修订：
& $MMM amend-tests <block> --abort

# [仅限 risk=normal 纯文档/纯重构/纯样式块] 显式登记受审计的 TDD 豁免（risk=high 无论是否带 --approved-direction 均硬禁止）：
& $MMM no-tdd <block> --reason "纯文档更新，无代码行为变更"
```

### 5. 隔离派工实现、异家盲审与动态仲裁（`run`）
`mmm-block run` 统一默认：`--minutes 30`、`--idle 10`、纯思考零工具上限按角色读取 `config/models-policy.json`（`test-writer 6m` / `writer 8m` / `reviewer 10m`，可用 `--max-think-min` 覆盖；仅 `mmm-block exec` 支持的 `--role researcher` 默认 `8m`）。

- Windows 下 `pi` 只读角色自动启用 **受信任绝对路径 `pi_ro_guard.ts` 前置路径拦截 + 无符号链接只读快照 `cwd` + `MMM_RO_GUARD_NONCE` 与 SHA256 金丝雀**，并内置最多 2 次瞬态网络/503/并发错误带抖动退避重试（每次重建快照与 canary，写手/测试手绝不自动重试）；Grok 通道另启用本机跨进程并发=1 槽位锁（`MMM_GROK_SLOT_WAIT_SEC` 可覆写等待上限，默认 180s）。
- `test-writer` 自动在提示词顶部注入边界前言（显式列出 `allowed.txt ∩ test_globs` 交集，禁止写生产代码与 `work/OUT.md`）；原生 `codex` 写手/测试手自动在工作树 `.mmm-tmp/<run_tag>/` 分配私有临时目录与 `pytest --basetemp`（写入本地 `.git/info/exclude`，退出自动清理）。
- Windows 下 `agy`（`gemini-*` / `claude-*`）因无只读沙箱，默认**禁止**作为 `--role reviewer`（除非项目显式配置 `allow_win_agy_audited_review: true` 且仅限非高风险审计）。

```powershell
# 派工业务实现（推荐：Orca 原生 worker 进块 worktree 写码，支持 --interrupt 纠偏与 5 Codex + 3 Antigravity 自动切号；
# 注意按风险区分默认作者以严守『写审异家』：
#   - risk=normal：Claude 写测 -> Codex (gpt-6.2-sol) 或 Neon 实现 -> 异家盲审；
#   - risk=high：  Claude 写测 -> Gemini (gemini-4-neon) 实现（不占 GPT/Grok）-> GPT-6.3-Astra + Grok 4.7 四家双审（Grok 熔断时 Astra + Sol 对抗安全双审）。若改由 Codex 写高风险代码，则禁止再派 GPT 盲审！
# 首次对该仓使用 path:<wt> 前同样须已跑过第 10 节 orca repo add + --external-worktree-visibility show；
# 写完后务必走 mmm-block commit --writer-model <模型> [--orca-dispatch <dispatch_id>] 验货提交；无论 normal/high，无 run --role writer 记录时均强制显式声明或反查核验（协调者亲写互斥传 --coordinator-direct），绝不静默兜底）：
# [risk=normal 示例：Orca Codex 写实现 + --orca-dispatch 反查核验；同块审后返工优先用 Orca 1.4.323 原位续跑已结束写手（复用上下文，避免冷启动重读全仓；盲审与无剧透体验验收绝不复用写手）]
& $ORCA orchestration worker-start --environment local `
  --spec "按 TASK.md 实现业务代码并跑通测试，严禁修改冻结测试文件" --task-title "<block>-writer" `
  --worktree "path:<块worktree路径>" --agent codex --model gpt-6.2-sol --effort high --keep-open --json
# [同块写手结束后原位续跑返工（Orca 1.4.323+ 自动恢复原对话并返回 follow_up / reopened）]：
# & $ORCA orchestration send --to "dispatch:<dispatch_id>" --subject "<block>-返工修复" --body "按盲审清单修复 1/2 阻塞项并复跑测试" --json
& $MMM commit <block> --writer-model gpt-6.2-sol --orca-dispatch <dispatch_id> -m "<块名>: 实现业务功能" --author "coordinator <coord@local>"
# [risk=high 示例：Gemini Neon 写实现（保留 GPT+Grok 双盲审资格）]
# & $ORCA orchestration worker-start --environment local --spec "按 TASK.md 实现业务代码" --task-title "<block>-writer" --worktree "path:<块worktree路径>" --agent antigravity --model gemini-4-neon --effort high --keep-open --json
# & $MMM commit <block> --writer-model gemini-4-neon -m "<块名>: 实现高风险功能" --author "coordinator <coord@local>"

# [无界面 CLI 兜底派工 writer]：
& $MMM run <block> `
  --role writer --model gpt-6.2-sol `
  --prompt-file <coordDir>\blocks\<block>\work\TASK.md `
  --out <coordDir>\blocks\<block>\work\OUT.md

# 若非高风险块因限流需同家写测与实现，显式留痕：
& $MMM run <block> `
  --role writer --model gpt-6.2-sol `
  --allow-same-family-test --reason "grok 渠道 429 限流，改由 gpt 完成测试与实现，盲审交异家" `
  --prompt-file <coordDir>\blocks\<block>\work\TASK.md `
  --out <coordDir>\blocks\<block>\work\OUT.md

# 连挂 2 次 gate 或连续 2 个修复 SHA 同点停滞被判 FAIL 时，按 status 推荐的独立可用仲裁者跑仲裁：
# 结构化裁决语义：OVERTURN（唯一可解锁同 SHA FAIL）/ UPHOLD|REWORK|APPROVE（仅允提交新 SHA 修复）/ REJECT|STOP|BLOCK|ESCALATE（永久硬停，不可 override）
& $MMM run <block> `
  --role arbitrator --model gpt-6.3-astra `
  --prompt-file <coordDir>\blocks\<block>\work\ARBITRATE.md `
  --out <coordDir>\blocks\<block>\arbitrate.out.md
```

### 6. 提交、门槛、异家盲审登记与一键收尾
```powershell
# 1) 核对 TDD/豁免、未处于 amend-tests 窗口、进度感知熔断预算、测写异家（无论 normal/high，无 run --role writer 记录时均须显式传 --writer-model / --orca-dispatch 或互斥的 --coordinator-direct，禁止静默兜底）、allowed.txt 及全部 test_globs 冻结哈希后提交：
& $MMM commit <block> --writer-model gpt-6.2-sol --orca-dispatch <dispatch_id> `
  -m "<块名>: <简明说明>" --author "coordinator <coord@local>"

# [协调者亲手编写并直接提交（normal/high 均须显式加 --coordinator-direct 或 --writer-model；若与 test-writer 同家，仅 risk=normal 允许加 --allow-same-family-test --reason）]：
& $MMM commit <block> --coordinator-direct `
  -m "<块名>: 协调者直接实现" --author "coordinator <coord@local>"
& $MMM commit <block> --writer-model claude-sonnet-5-5 `
  -m "<块名>: 协调者按指定模型直接实现" --author "coordinator <coord@local>"

# [用户批准一次性续杯 +4 轮（有效 12->16 / 裸提交 18->22 / 不收敛 4->8），单块最多 1 次]：
& $MMM commit <block> --override-round-cap --reason "用户批准最后 4 轮收尾" `
  -m "<块名>: 修复最后阻塞项" --author "coordinator <coord@local>"

# 2) 在干净 git archive 副本中跑全套门禁（并行多块时，块内 gate 自动对照本块建块快照 base-baseline.json，避免被先合入兄弟块的新增测试误报；finish 合并后 gate 对照最新 integration 基线）：
& $MMM gate <block> <SHA> --full

# 3) 针对已提交的 SHA 派工强只读隔离异家盲审（严禁给只读角色传 --cwd；三套互不冲突配方如下）：
# [配方 A · risk=normal（Claude 写测 -> Codex 实现 -> Grok 4.7 离线强隔离盲审，严禁再用 GPT 自审！）]：
& $MMM run <block> `
  --role reviewer --model grok-4.7 `
  --prompt-file <coordDir>\blocks\<block>\work\REVIEW.md `
  --out <coordDir>\blocks\<block>\step4-review-grok.out.md

# [配方 B · risk=high（Claude 写测 -> Gemini Neon 实现 -> GPT-6.3-Astra 一审 + Grok 4.7 二审）]：
& $MMM run <block> `
  --role reviewer --model gpt-6.3-astra `
  --prompt-file <coordDir>\blocks\<block>\work\REVIEW.md `
  --out <coordDir>\blocks\<block>\step4-review-astra.out.md
& $MMM run <block> `
  --role reviewer --model grok-4.7 `
  --prompt-file <coordDir>\blocks\<block>\work\REVIEW.md `
  --out <coordDir>\blocks\<block>\step4-review-grok.out.md

# [配方 C · risk=high 且受审计 Grok 熔断开启、块内历次写测与实现均无 GPT 家族时的替补二审]：
& $MMM run <block> `
  --role reviewer --model gpt-6.2-sol --review-lens adversarial-security `
  --prompt-file <coordDir>\blocks\<block>\work\REVIEW.md `
  --out <coordDir>\blocks\<block>\step4-review-sol-adv.out.md

# 4) 登记盲审通过凭据（强校验 run_id、final_status==ok、整型 rc==cli_rc==0、review_verdict==PASS、frozen_digest，且满足 Pi 前置守卫 isolation_verified==true 或原生 Codex 只读沙箱 isolation_level=="codex_ro_sandbox" 受信来源）：
# 注：risk=high 严禁 --self-review，必须有 2 份不同家族独立子进程只读盲审（如 gpt-6.3-astra + grok-4.7）；仅当本仓受审计 Grok 熔断开启且无 GPT 写测史时允许 gpt-6.2-sol --review-lens adversarial-security 替补第二审
# [配方 A · Normal 登记 Grok 盲审通过]：
& $MMM review-pass <block> <SHA> `
  --model grok-4.7 `
  --file <coordDir>\blocks\<block>\step4-review-grok.out.md

# [配方 B · High 登记 Astra + Grok 双盲审通过（若为配方 C 熔断替补，第二份改传 --model gpt-6.2-sol 与对应报告）]：
& $MMM review-pass <block> <SHA> `
  --model gpt-6.3-astra `
  --file <coordDir>\blocks\<block>\step4-review-astra.out.md
& $MMM review-pass <block> <SHA> `
  --model grok-4.7 `
  --file <coordDir>\blocks\<block>\step4-review-grok.out.md

# 5) 体验类任务（网站/游戏/视频/可视交互）在 finish 前先由未参与制作的模型做「无剧透独立体验验收」，再一键收尾（前置 gate -> extra_gates -> merge -> 合后 gate -> extra_gates -> baseline-init -> [可选 --ff-main] -> set done；并行多块时 finish 仍严格串行）：
& $MMM finish <block> <SHA> --ff-main
& $MMM ff-main <INT_SHA>
```

### 7. 独立无 Git 事务执行器（`exec` · Swarm 桥接、受限仓库 & Grok 专职联网/X 调研专用）
取代手拼裸 `pi.cmd`，无需锁、无需 `coordDir`、不建分支；全平台拒绝无前置守卫的 `agy`，两条只读隔离路径各司其职：
- **Pi 前置路径守卫路径**（Grok 全角色，以及配置了 `pi` GPT 渠道的机器）：强制 `pi + pi_ro_guard.ts` 前置只读拦截、白名单仅含 `--cwd` 与单次独立 prompt 子目录（硬拒 `$HOME` 及其祖先目录）、校验 `guard_nonce` / `search=0|1` 金丝雀（`isolation_verified=true`），Grok 内置跨进程并发=1 槽位锁与最多 2 次瞬态网络/503/并发退避重试；
- **原生 Codex 只读沙箱路径**（本机 `pi` 仅留 Grok 且启用原生 Codex OAuth 时的 GPT `reviewer`/`arbitrator`）：自动直走原生 `codex exec --sandbox read-only`（`isolation_level="codex_ro_sandbox"`；当探测到 `codex >= 0.180.0` 时自动启用原生 `--effort`、`--web-search disabled`、`--no-read-memories`、`--no-subagents` 防联网与防跨会话记忆剧透，绝不传 `--trust` 或 `--approve-for-me`，旧版 `< 0.180.0` 自动兼容回退 `-c model_reasoning_effort=...`；Windows 无 Seatbelt 下记 `isolation_verified=false`，直用原 `CODEX_HOME` 不复制 `auth.json`，不经 `pi_ro_guard.ts`；审查陌生不可信第三方仓库优先派走 Pi 前置守卫的 `grok-4.7`）。
两条路径统一具备仅原子发布最终非越界 `--out`（覆写前加锁校验并备份至 `<out_dir>/bak/`）、双轨看门狗与 `4`/`5`/`6`/`7`/`8`/`9` 结构化退出码（审计日志写入 `--audit-log`，不碰 `$HOME`；严禁冒充常规块的 `review-pass` 凭据）：
```powershell
# 1) GPT 6.3 Astra 安全/后端盲审（本机原生 Codex OAuth 下自动走 codex exec --sandbox read-only；若配了 pi GPT 渠道则自动走 pi + pi_ro_guard.ts，search=0）：
& $MMM exec --role reviewer --model gpt-6.3-astra `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-review\gpt-prompt.md `
  --out .tmp\xmodel-review\gpt-report.md `
  --audit-log .tmp\xmodel-review\exec-events.jsonl

# 2) Grok 4.7 (grok-pool) 专职只读联网 + X/Twitter 资料调研（仅限 exec！强制 search=1 金丝雀 + 校验非符号链接搜索扩展，禁写禁 shell）：
& $MMM exec --role researcher --model grok-4.7 `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-research\research-prompt.md `
  --out .tmp\xmodel-research\research-report.md `
  --audit-log .tmp\xmodel-research\exec-events.jsonl

# 3) Grok 4.7 (grok-pool) 离线只读第二盲审（search=0，自动剥离全部搜索扩展）：
& $MMM exec --role reviewer --model grok-4.7 `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-review\grok-prompt.md `
  --out .tmp\xmodel-review\grok-report.md `
  --audit-log .tmp\xmodel-review\exec-events.jsonl

# 4) 受限仓库下按零冲突文件分片写测试（优先 Claude Sonnet 5.5 或与写手异家的 GPT/Gemini）：
& $MMM exec --role test-writer --model claude-sonnet-5-5 `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-work\test-prompt.md `
  --out .tmp\xmodel-work\test-out.md `
  --audit-log .tmp\xmodel-work\exec-events.jsonl
```

### 8. 结构化退出码速查（`run` & `exec`，审计日志统一落盘 `rc == cli_rc`、`proc_rc` 与 `will_retry`）
| 退出码 | `reason` | 含义与处理方式 | 是否计入修复轮数 |
|---|---|---|---|
| `0` | `normal` | 正常完成（`final_status == "ok"`） | `writer` 正常计轮 |
| `1` | `provider_error` / `empty_output` | 非配额/非网络运行失败或空输出，看日志排查 | 视角色 |
| `2` | `config_error`（`codex_version_incompatible` / `codex_ro_acl_denied`） | 原生 `codex` 版本过低（如 `gpt-6.3-astra` 要求 `>=0.177.0`），或 Windows 只读沙箱 ACL 拒读快照（绝不降级 `workspace-write`，切 `grok-4.7` 或 `pi` GPT 渠道） | **否** |
| `4` | `quota`（`no_credits` / `rate_limit`） | 额度用尽或 429 限流，立即换替补或向用户汇报 | **否** |
| `5` | `timeout` | 超过 `--minutes` 总时长上限 | 是 |
| `6` | `no_progress` / `thinking_runaway` | 超过 `--idle` 无进展，或纯思考零工具超过 `--max-think-min` | 是 |
| `7` | `auth`（`missing_api_key` / `invalid_api_key` / `untrusted_codex_gateway`） | 密钥缺失/失效，或网关凭据绑定拦截（检查 `~/.codex/config.toml`、`~/.codex/auth.json` 或 `MMM_CODEX_API_KEY`） | **否** |
| `8` | `network`（含 TLS 断流、502/503/504 `upstream_transient`、`concurrency_limit`） | 网络断连、上游瞬态故障或并发限流（只读角色自动带抖动退避重试最多 2 次；Grok 自带跨进程并发=1 槽位锁；前序连续 >=2 次逻辑失败跳过自动重试并附带冷却与号池实时诊断） | **否** |
| `9` | `boundary_violation` | 只读守卫金丝雀缺失、工具越权或路径逃逸 | 视角色（立即核查） |
| `10` | `no_worktree_change`（`test_writer_zero_writes`） | 仅 `run --role test-writer` 零写入假成功拦截（确需纯只读分析可加 `--allow-no-write`；`exec` 无此码） | **否** |

### 9. 暂停、恢复与元数据记录（`stop / resume / note`）
```powershell
& $MMM stop <block> "暂停原因"
& $MMM resume <block> "恢复说明"
& $MMM note <block> writer_model=gpt-6.2-sol risk=high
```

### 10. Orca 1.4 实时透屏、非对称提醒与原生能力速查
```powershell
$ORCA = "$env:LOCALAPPDATA\Programs\orca\resources\bin\orca.exe"

# 1) mmm-block run / exec 显式控制 Orca 实时透屏（默认 MMM_ORCA_UI=auto，开着 Orca 自动启用；mmm_live_view.py 支持 --idle-exit 默认 180 秒，全部任务结束后自动退出防后台进程残留，--idle-exit 0 常驻）：
& $MMM run <block> --role writer --model gpt-6.2-sol --prompt-file ... --orca-ui
& $MMM exec --role reviewer --model gpt-6.3-astra --cwd <目录> --prompt-file ... --out ... --orca-ui
# 临时禁用透屏（或设 $env:MMM_ORCA_UI = "off"；自动化测试请设 $env:MMM_TEST_MODE = "1" 与临时 $env:MMM_ORCA_UI_DIR）：
& $MMM exec --role reviewer --model gpt-6.3-astra --cwd <目录> --prompt-file ... --out ... --no-orca-ui
# 仅关闭异常未读红点提醒但保留实时透屏：
# $env:MMM_ORCA_ATTENTION = "off"
# 跨工人共享避坑记事本：踩到本机驱动/依赖/沙箱坑时，主控立刻通知在跑 worker 并追加一行到 <coordDir>\ENV-NOTES.md（status 检测到非空时自动提示，new 不创建空文件）。
# 断电持久化与故障自诊：events.jsonl / .state 追加强制 fsync，gates/*.json / red-check.json / no-tdd.json 全走原子写；若意外断电留下尾部 NUL 空字节，status 严格 fail-closed 并报字节偏移、NUL 数与 bak/ 备份恢复指引（绝不自动篡改日志）。
# Orca CLI 发现优先级：MMM_ORCA_BIN > 经绝对路径单文件原生可执行校验的 ORCA_CLI_COMMAND > PATH > 默认安装路径（工具链适配 Orca 1.4.323+、agy 1.6.4+、pi 1.12.0+、codex 0.180.0+、grok 1.0.116）

# 2) 首次接入仓库（先核对真实路径，经用户确认后再注册或开启外部工作树可见性）：
& $ORCA repo list --json
& $ORCA repo add --path "<已确认仓库根目录>" --json
& $ORCA repo set --repo "path:<已确认仓库根目录>" --external-worktree-visibility show --json

# 3) 按需查看改动 Diff（仅提交前、已确认无敏感文件时使用）与定点跳行（须由协调者先核实路径；无界面服务端返回 renderer_unavailable 属正常）：
& $ORCA file open-changed --mode diff --worktree "<工作树选择器>" --json
& $ORCA file open "src/app.py" --line 42 --worktree "<工作树选择器>" --json

# 4) 查当前工作树开发服务器端口、读取用户在内嵌浏览器 Design Mode 圈选的批注、跨会话检索历史决策：
& $ORCA ports --worktree "<工作树选择器>" --json
& $ORCA tab list --worktree "<工作树选择器>" --json
& $ORCA tab annotations --page "<页面ID>" --worktree "<工作树选择器>" --json
& $ORCA search "<关键词>" --path "<项目路径>" --sort newest --json

# 5) Fast Lane 探索/原型/孤岛 Worktree 同题多模型赛马（严禁绕过 mmm-block 改正式块或冒充 review-pass；--worktree new-child 隔离防覆盖，支持 --keep-open 续跑与 --interrupt 纠偏）：
& $ORCA orchestration worker-start --environment local `
  --spec "给出方案 A 实现并自测" --task-title "方案赛马-Codex" `
  --worktree new-child --agent codex --model gpt-6.3-astra --effort high --keep-open --json
& $ORCA orchestration send `
  --to "dispatch:<dispatch_id>" --subject "补充约束" --body "优先验证兼容边界" --interrupt --json
# 赛马挑出胜者或正式块合完后，先查看并经确认再清理已无用的孤岛 worktree（防 Windows 占盘）：
& $ORCA worktree list --json
# & $ORCA worktree rm --worktree "<已确认废弃的工作树选择器>" --json

# 6) 按需安装 Orca 官方安卓/模拟器 Skill（先 --dry-run 预览，经用户确认后再安装）：
# & $ORCA skills install --skill orca-emulator-android --dry-run
# & $ORCA skills install --skill orca-emulator-android
```

---

## 三、项目配置层 `<coordDir>/project.json`

通用流程与具体项目解耦（参考 `templates/project.example.json`）：
- `forbidden_files`：协调者专管文件列表（默认 `[]`）
- `direction_globs`：触发方向变更审批的文件模式（如依赖锁文件、契约文件）
- `test_globs`：`--role test-writer`、`red-check`、`freeze-tests` 与未冻结测试拦截止检识别测试文件的 glob 列表
- `red_check_regex`：自定义测试失败识别正则（默认 `null`，使用内置全栈多语言正则）
- `coordinator_model`：协调者直提交自动绑定的写作模型 ID（默认 `"gemini-4-neon"`）
- `allow_win_agy_audited_review`：是否显式允许 Windows 下无沙箱 `agy` 参与非高风险审计审查（默认 `false`；即便开启仍记 `isolation_verified=false`，不可用于 `risk=high`）
- `allow_soft_ls_probe`：是否允许非高风险 `pi` 审查员容忍最多 2 次已被 `pi_ro_guard.ts` 执行前拦截的纯祖先相对路径 `ls ..` 探测（默认 `false`，`risk=high` / `arbitrator` / `agy` 永不放宽）
- `clone_dirs`：`new` 与 `gate` 自动克隆的依赖目录（默认 `["web/node_modules"]`）
- `gate_commands`：自定义门禁命令数组（默认 `null`）
- `gate_fe_network`：前端或自定义 `gate` 是否允许访问外网（默认 `false`）
- `extra_gates`：`finish` 在合并前后自动双跑的附加验证脚本列表
- `protected_path_regex` / `protected_dirs`：严禁触碰或读取的私有数据路径正则与目录列表（只读快照与增量 diff 注入均强制过滤/阻断）
- `protected_pids` / `protected_ports`：严禁停止或连接的常驻守护进程与端口
- `py_bin` / `node_bin` / `wt_root`：项目测试运行器与工作树根目录

---

## 四、本机主力在用模型与顺位替补（同步于 `config/models-policy.json`）

1. **Gemini 4 家（通过 `agy.exe` `1.6.4`）**
   - `gemini-4-neon`：主力均衡总管统筹、列测试点、核对测试断言、主力写前端/常规实现、常规块亲审（`--self-review`）。
   - `gemini-4-carbon`：同家深度分流与顺位替补。
   - `gemini-helium`：极速轻量首选（`families.gemini.fast` 与兼容键 `routing.swarm_monitor` 第一顺位），专用于轻量盯盘、薄桥接专员、快速检索与常规轻量执行（**不进入** `high_risk_reviewers`）。
   - `gemini-4-hydrogen`：旧版极速轻量替补（**不进入** `high_risk_reviewers`；原 `gemini-4-argon` 已下线移除）。
2. **Codex / GPT 家（默认复用 Orca 原生官方 Codex OAuth，直用原 `CODEX_HOME` 不复制 `auth.json` 防一次性 refresh token 互踢；亦兼容 Cockpit / 代理网关模式）**
   - 写活优先派 **Orca 原生 `codex` worker**（吃满 5 账号自动切号、实时可见且可 `--interrupt` 纠偏）；无界面场景由 `mmm-block run` 调原生 `codex.exe --sandbox workspace-write`。
   - 只读审查/仲裁：本机 `pi` 仅留 Grok 时，由 `mmm-block` 自动在脱敏只读快照上跑原生 `codex exec --sandbox read-only`（`isolation_level="codex_ro_sandbox"`）；若另配 `pi` GPT 网关渠道，则自动走 `pi + pi_ro_guard.ts`。
   - `gpt-6.3-astra`：新旗舰，非 GPT 代码的高风险安全/隐私/删除/并发终审首选、复杂后端核心实现、动态仲裁主力。
   - `gpt-6.2-sol`：快而稳的日常后端写手、跨家写测、日常审查，以及 Grok 熔断时的对抗安全视角替补二审（`--review-lens adversarial-security`）。
   - `gpt-6.2-astra` / `gpt-6.1-terra`：旗舰顺位替补与前端/文档整理替补。
3. **Claude 5.5 家（通过 `agy.exe` `1.6.4` / Orca `--agent antigravity --model claude-sonnet-5-5`，额度 >= 30% 时积极用于三家交叉核验与辩论）**
   - `claude-sonnet-5-5`：日常 TDD 先红写测主力、前端视觉美感与设计原型对齐把关、细腻交互精修、三家方案互查。
   - `claude-opus-5-5`：在具备内核级只读沙箱（macOS Seatbelt）的环境下担任争议拍板仲裁第一顺位；在 Windows / 无 Seatbelt Linux 下因 `agy` 缺乏只读沙箱，严禁充当严格仲裁者，脚本自动排除 `claude`/`gemini` 并择优调度 `gpt-6.3-astra`（本机无 `pi` GPT 渠道时走脱敏快照原生 `codex --sandbox read-only`，配了 `pi` GPT 渠道时走 `pi + pi_ro_guard.ts`）或 `grok-4.7`（`pi + pi_ro_guard.ts` 离线强隔离），额度为 0% 时亦可通过 `MMM_UNAVAILABLE_FAMILIES=claude` 显式排除。
4. **Grok 4.7 家（通过 `pi --provider grok-pool`，上游 `sub2api`）**
   - `grok-4.7` / `grok-4.6`：**专职实时联网与 X (Twitter) 资料调研**（`mmm-block.cmd exec --role researcher --model grok-4.7`，安全只读加载 `grok-search.ts` 的 `grok_web_search` 与 `grok-x-search.ts` 的 4 个 `grok_x_*` 工具，`search=1` 金丝雀校验，禁写禁 shell），以及 Windows `risk=high` 四家强隔离双盲审时的离线独立第二审（`search=0`，自动剥离全部搜索扩展）。不再负责日常写测杂活。

---

## 五、底层把关机制速查（熔断、防洗白、轮次预算与透屏提醒）

1. **Grok 熔断自愈与高风险替补细则**：
   - `mmm-block` 仅对块级配对 `spawn`/`exit` 的非重试 Grok 上游 `network`/`quota` 失败累计计数（连续 `2` 次开启 `300s` 冷却，任意 Grok `ok/normal` 立即复位）；缓存与 `events.jsonl` 双轨核验，`grok-circuit.json` 仅为提示缓存，绝不充当免审凭据。
   - 仅当 `spawn` 时刻从受审计 `events.jsonl` 可重建有效熔断开启证据、且块写手/测试手均无 `gpt` 家族时，允许高风险块启用 `gpt-6.2-sol --review-lens adversarial-security` 替补第二审（准入证据落盘至 `spawn`/`exit`/`review-passes.json`，冷却过期后不作废已准入票据）。
   - 若既无 Grok 又无法凑齐独立双强隔离审查，严禁降级 `normal`、单审或 `--self-review`，必须硬停汇报。
2. **同 SHA 防洗白、仲裁裁决与进度感知熔断**：
   - 同 SHA 一旦出现 `VERDICT: FAIL`，禁止原地重跑洗白，须提交新 SHA 或经强隔离独立 `arbitrator` 明确裁定 `ARBITRATION: OVERTURN` 解锁；`REJECT`/`STOP`/`BLOCK`/`ESCALATE` 永久硬停且不可 `--override-round-cap`。
   - 常规审修建议 **1～3 轮不收敛即请人拍板**；脚本级阈值：**5 轮软提醒 / 连续 2 轮同点停滞或连挂 2 次 `gate` 交仲裁 / 连续 4 轮不收敛硬停 / 12 轮有效与 18 次裸提交安全硬顶**；瞬态错误（`2`/`4`/`7`/`8`/`10`）均零扣轮。
3. **Orca 实时透屏与非对称未读提醒细则**：
   - `MMM_ORCA_UI=auto` 在匹配工作树（`exact` 或 `parent`）时惰性创建脱敏 `MMM Live` 观察窗格；仅 `exact` 匹配发送 `--unread`，`parent` 保持纯只读观察（测试模式 `MMM_TEST_MODE=1` 零污染）。
   - 仅当正式块出现 **已核验盲审 `FAIL`**、**只读越界/写违规（`boundary_violation` / `reviewer_write_violation`，码 `9`；`test_writer_violation` 同为码 `9` 但不发未读提醒）**、**额度耗尽/限流（`reason=="quota"`）** 或 **独立隔离仲裁硬停（`REJECT`/`STOP`/`BLOCK`/`ESCALATE`）** 时，在既有 `worktree set` 上附带 `--unread`（`MMM_ORCA_ATTENTION=off` 可静音，绝不自动发 `--read`）。
