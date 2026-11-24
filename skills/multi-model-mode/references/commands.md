# 调用命令、把关脚本与在用模型清单（v2.2 · Windows PowerShell & Bash 对照）

## 一、环境变量与各家额度查询（Quota & Readiness Check）

协调者在开工前、或怀疑某个渠道限流时，先设置 `MMM_HOME` 并运行以下命令核对额度与连接状态：

### Windows PowerShell（本机默认）
```powershell
$env:MMM_HOME = if ($env:MMM_HOME) { $env:MMM_HOME } else { "$HOME\.gemini\config\skills\multi-model-mode" }
$MMM = "$env:MMM_HOME\scripts\mmm-block.cmd"

# 1. 查看 Gemini 4 与 Claude 5.5 精确剩余额度百分比及重置时间
& "$env:LOCALAPPDATA\agy\bin\agy.exe" --model gemini-4-neon --effort high -p "/usage"

# 2. 查看 GPT-6 (codex-pool) 与 Grok 4.7/4.6 (grok-pool) 渠道状态
pi auth check --provider codex-pool
pi auth check --provider grok-pool

# 若某家族本周额度已归零（例如 Claude 为 0%），可声明跳过该家族作为仲裁候选：
# $env:MMM_UNAVAILABLE_FAMILIES = "claude"
```

### Git Bash / macOS / Linux
```bash
export MMM_HOME="${MMM_HOME:-$HOME/.gemini/config/skills/multi-model-mode}"
agy --model gemini-4-neon --effort high -p "/usage"
pi auth check --provider codex-pool
pi auth check --provider grok-pool
```

> 注：`mmm-block` 会自动读取 `config/models-policy.json` 与 `~/.pi/agent/models.json` 识别本机配置的 `codex-pool` / `grok-pool`（兼容 `sub2api-codex` / `sub2api-grok`，亦可通过 `MMM_PI_GPT_PROVIDER` / `MMM_PI_GROK_PROVIDER` 覆盖）。

---

## 二、`mmm-block` 把关脚本全套命令（PowerShell 统一入口）

脚本路径：`"$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"`（所有改动类命令均要求持锁并设置 `$env:MMM_COORD_OWNER = "<协调者名>"`；只读查询命令 `status` / `list` / `get` / `show` 与独立执行器 `exec` 无需持锁）。

### 1. 只读全景体检（`status`，开工/续传第一步）
```powershell
$MMM = "$HOME\.gemini\config\skills\multi-model-mode\scripts\mmm-block.cmd"

# 总览当前锁持有者、所有活跃块与预算概览：
& $MMM status

# 查看单个块的完整状态（轮次/提交/FAIL 预算、冻结与修订窗口、门禁/盲审缺口、可用独立仲裁者与下一步建议命令）：
& $MMM status <block>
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
# 1) 派 Grok 4.7 写测试（默认 --thinking medium 防纯思考空转，只准改 test_globs 测试文件）：
& $MMM run <block> `
  --role test-writer --model grok-4.7 `
  --prompt-file <coordDir>\blocks\<block>\work\TEST-TASK.md `
  --out <coordDir>\blocks\<block>\work\TEST-OUT.md

# 2) 在隔离副本中验证全部新增/修改的目标测试文件均真实断言跑红，并写入 red-check.json：
& $MMM red-check <block> -- python -m pytest tests/test_xxx.py

# 3) 核对哈希一致后写入扁平 frozen-tests.json 与 frozen-meta.json（version + frozen_digest）：
& $MMM freeze-tests <block>

# [块内受控增改测试专用] 审查指出需要补测时，严禁私删冻结文件，走标准修订窗口：
& $MMM amend-tests <block> --reason "补测并发重入边界用例"
#   -> 修改/补充测试后，在旧 SHA 隔离快照上验证新测试真实跑红（零污染当前工作树）：
& $MMM red-check <block> --verify-red-on <old_sha> -- python -m pytest tests/test_xxx.py
#   -> 重新冻结（自动归档旧映射到 bak/frozen-tests.vN.json 并刷新 frozen_digest，旧版审查自动失效）：
& $MMM freeze-tests <block>
#   -> 若放弃本次修订：
& $MMM amend-tests <block> --abort

# [纯文档/纯重构/纯样式块专用] 显式登记受审计的 TDD 豁免：
& $MMM no-tdd <block> --reason "纯文档更新，无代码行为变更"
```

### 5. 隔离派工实现、异家盲审与动态仲裁（`run`）
`mmm-block run` 统一默认：`--minutes 30`、`--idle 10`、纯思考零工具上限按角色读取 `config/models-policy.json`（`test-writer 6m` / `writer 8m` / `reviewer 10m`，可用 `--max-think-min` 覆盖）。

- Windows 下 `pi` 只读角色自动启用 **受信任绝对路径 `pi_ro_guard.ts` 前置路径拦截 + 无符号链接只读快照 `cwd` + `MMM_RO_GUARD_NONCE` 与 SHA256 金丝雀**。
- Windows 下 `agy`（`gemini-*` / `claude-*`）因无只读沙箱，默认**禁止**作为 `--role reviewer`（除非项目显式配置 `allow_win_agy_audited_review: true` 且仅限非高风险审计）。

```powershell
# 派工业务实现（writer）：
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

# 连挂 2 次 gate 或连续 2 个 SHA 审查 FAIL 时，按 status 推荐的独立可用仲裁者跑仲裁（报告须含 ARBITRATION: 或 仲裁结论：）：
& $MMM run <block> `
  --role arbitrator --model gpt-6.2-astra `
  --prompt-file <coordDir>\blocks\<block>\work\ARBITRATE.md `
  --out <coordDir>\blocks\<block>\arbitrate.out.md
```

### 6. 提交、门槛、异家盲审登记与一键收尾
```powershell
# 1) 核对 TDD/豁免、未处于 amend-tests 窗口、轮次/提交/FAIL 预算、allowed.txt 及全部 test_globs 冻结哈希后提交：
& $MMM commit <block> `
  -m "<块名>: <简明说明>" --author "coordinator <coord@local>"

# [用户批准一次性续杯 +2 轮，单块最多 1 次]：
& $MMM commit <block> --override-round-cap --reason "用户批准最后 2 轮收尾" `
  -m "<块名>: 修复最后阻塞项" --author "coordinator <coord@local>"

# 2) 在干净 git archive 副本中跑全套门禁：
& $MMM gate <block> <SHA> --full

# 3) 针对已提交的 SHA 派工强只读隔离异家盲审（严禁给只读角色传 --cwd）：
& $MMM run <block> `
  --role reviewer --model gpt-6.2-astra `
  --prompt-file <coordDir>\blocks\<block>\work\REVIEW.md `
  --out <coordDir>\blocks\<block>\step4-review.out.md

# 4) 登记盲审通过凭据（强校验 run_id、final_status==ok、review_verdict==PASS、isolation_verified==true、frozen_digest）：
# 注：risk=high 严禁 --self-review，必须有 2 份不同家族独立子进程强隔离盲审
& $MMM review-pass <block> <SHA> `
  --model gpt-6.2-astra `
  --file <coordDir>\blocks\<block>\step4-review.out.md

# 5) 一键收尾（前置 gate -> extra_gates -> merge -> 合后 gate -> extra_gates -> baseline-init -> [可选 --ff-main] -> set done）：
& $MMM finish <block> <SHA> --ff-main
& $MMM ff-main <INT_SHA>
```

### 7. 独立无 Git 事务执行器（`exec` · Swarm 桥接 & 受限禁建分支仓库专用）
取代手拼裸 `pi.cmd`，无需锁、无需 `coordDir`、不建分支；自动带 `pi_ro_guard.ts` 前置只读拦截、双轨看门狗与 `4`/`5`/`6`/`8`/`9` 结构化退出码（审计日志写入 `--audit-log` 指定路径，不碰 `$HOME`；严禁冒充常规块的 `review-pass` 凭据）：
```powershell
# 1) GPT (codex-pool) 只读安全/后端盲审：
& $MMM exec --role reviewer --model gpt-6.2-astra `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-review\gpt-prompt.md `
  --out .tmp\xmodel-review\gpt-report.md `
  --audit-log .tmp\xmodel-review\exec-events.jsonl

# 2) Grok (grok-pool) 只读前端/测试盲审：
& $MMM exec --role reviewer --model grok-4.7 `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-review\grok-prompt.md `
  --out .tmp\xmodel-review\grok-report.md `
  --audit-log .tmp\xmodel-review\exec-events.jsonl

# 3) 受限仓库下按零冲突文件分片写测试 / 写后端：
& $MMM exec --role test-writer --model grok-4.7 `
  --cwd <目标项目目录> `
  --prompt-file .tmp\xmodel-work\test-prompt.md `
  --out .tmp\xmodel-work\test-out.md `
  --audit-log .tmp\xmodel-work\exec-events.jsonl
```

### 8. 结构化退出码速查（`run` & `exec`）
| 退出码 | `reason` | 含义与处理方式 | 是否计入修复轮数 |
|---|---|---|---|
| `0` | `normal` | 正常完成（`final_status == "ok"`） | `writer` 正常计轮 |
| `1` | `provider_error` / 其他 | 非配额/非网络运行失败，看日志排查 | 视角色 |
| `4` | `quota`（`no_credits` / `rate_limit`） | 额度用尽或 429 限流，立即换替补或向用户汇报 | **否** |
| `5` | `timeout` | 超过 `--minutes` 总时长上限 | 是 |
| `6` | `no_progress` / `thinking_runaway` | 超过 `--idle` 无进展，或纯思考零工具超过 `--max-think-min` | 是 |
| `8` | `network` | 网络断连/超时，可原地重试 | **否** |
| `9` | `boundary_violation` | 只读守卫金丝雀缺失、工具越权或路径逃逸 | 视角色（立即核查） |

### 9. 暂停、恢复与元数据记录（`stop / resume / note`）
```powershell
& $MMM stop <block> "暂停原因"
& $MMM resume <block> "恢复说明"
& $MMM note <block> writer_model=gpt-6.2-sol risk=high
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
- `clone_dirs`：`new` 与 `gate` 自动克隆的依赖目录（默认 `["web/node_modules"]`）
- `gate_commands`：自定义门禁命令数组（默认 `null`）
- `gate_fe_network`：前端或自定义 `gate` 是否允许访问外网（默认 `false`）
- `extra_gates`：`finish` 在合并前后自动双跑的附加验证脚本列表
- `protected_path_regex` / `protected_dirs`：严禁触碰或读取的私有数据路径正则与目录列表（只读快照与增量 diff 注入均强制过滤/阻断）
- `protected_pids` / `protected_ports`：严禁停止或连接的常驻守护进程与端口
- `py_bin` / `node_bin` / `wt_root`：项目测试运行器与工作树根目录

---

## 四、本机主力在用模型与顺位替补（同步于 `config/models-policy.json`）

1. **Gemini 家（通过 `agy.exe`）**
   - `gemini-4-neon`：总管统筹、列测试点、核对测试断言、主力写前端/常规实现、常规块亲审（`--self-review`）。
   - `gemini-4-carbon` / `gemini-4-argon`：Gemini 家同族分流与顺位替补。
2. **Codex / GPT 家（通过 `pi --provider codex-pool`）**
   - `gpt-6.2-astra`：非 GPT 代码的高风险安全/隐私/删除/并发终审（带 `pi_ro_guard.ts` 强只读隔离）、Claude 不可用时的动态仲裁主力。
   - `gpt-6.2-sol`：主力写后端代码、日常跨家审查、Grok 限流时的写测试替补。
   - `gpt-6.1-terra`：主力写前端功能与界面代码、写文档与盘点。
3. **Grok 家（通过 `pi --provider grok-pool`）**
   - `grok-4.7` / `grok-4.6`：主力写测试代码（`--role test-writer`，默认 `medium`）、带 `pi_ro_guard.ts` 强只读隔离的异家盲审、代码库盘点与日志筛查。
4. **Claude 家（通过 `agy.exe`）**
   - `claude-sonnet-5-5`：前端视觉美感与设计原型对齐把关、细腻交互精修。
   - `claude-opus-5-5`：争议拍板仲裁第一顺位（额度为 0% 时通过 `MMM_UNAVAILABLE_FAMILIES=claude` 自动切至动态独立仲裁候选）。
