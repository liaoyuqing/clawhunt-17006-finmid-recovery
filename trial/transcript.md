# 17006 独立试做过程记录（transcript）

- 任务：Finmid 2026-12 close incident 诊断与在库修复（pid=17006）
- 工作根目录：`/app`；TASK：`/app`
- 边界遵守：只读取了 `instruction.md` 与 `environment\app\finmid\*`；只写入 `TASK\trial\`；未读取 solution/tests/tests_reference/tools/docs/output/milestones；未重新 seed、未 drop/create schema。
- 时间均为本机时间（Asia/Shanghai，+08:00）。

## 时间线

### 21:28:55 接收任务、阅读契约
- 读取 `TASK\instruction.md`（145 行），确认 R1–R12 验收契约与数据范围。
- 列出 `TASK` 与 `environment\app` 目录：finmid 包含 schema.sql、seed.py、reopen.py、control_plane.py、config.py、db.py。不查看任何被禁止目录。

### 21:29–21:30 阅读环境代码
- 读取 `schema.sql`、`reopen.py`、`config.py`、`db.py`、`control_plane.py`。
- 关键信息：`ux_voucher_no` 为 `voucher(voucher_no)` 唯一索引；`allocate_voucher_no()` 递增 `sequence_state.voucher_no`；审批流要求 approver `role='period_controller' AND active=true`，reopen 写 `period_reopen` + audit，reclose 递增 close_version 并写 audit；`reopen_period` 只能对 `closed` 调用，`reclose_period` 只能对 `reopened` 调用。

### 21:30–21:33 首轮诊断（diag.py / diag2.py / diag3.py / diag4.py）
命令（环境变量先按任务给定值设置，`PYTHONPATH=...\environment\app`）：
```powershell
python /app\trial\diag.py
python /app\trial\diag2.py
python /app\trial\diag3.py
python /app\trial\diag4.py
```
关键输出摘要（修复前）：
- `period`：36 行，全部 `status='closed', close_version=1`；`2026-12` 被 2026-12-28T04:05Z 强制关闭。
- `voucher`：31000 行，编号 1..31000 无缺口；1..18400=原始（各 period 511/512 张），18401..31000=重复过账 12600 张（每 period 350 张，`batch_id='close-batch-rerun:2026-12'`）。
- `journal_line`：62000 行，每张凭证恰好 2 行，金额=amount_base。
- FX：`fx_rate` version 1 按自然月生效（共 2024-01..2026-12），version 2 生效期 2027-01-01..2027-12-31；原始凭证中仅 2026-12 的 326 张 booked rate 与 period_end 生效 rate 不一致（voucher_no 落在 17891..18400 区间内）；所有 12600 张重复凭证都用 version 2 预载汇率。
- `sequence_state.voucher_no=18400`（落后于 max voucher_no=31000）。
- `batch_lock` 2 行：`close-batch:2026-12`（heartbeat 2026-12-28T02:55Z）、`recovery:2026-12`（heartbeat 2026-12-27T23:40Z）；DB now=2026-12-29T13:31Z，均超过 900s TTL，属 stale。
- Redis db5：两个锁 key 存在（value 含 heartbeat_at；key TTL≈604564s，但按 heartbeat 判断均已过期）。
- `ux_voucher_no`：`indisvalid=false, indisunique=true`。
- `account_balance`：33573 行，仅 35 个 period（缺 2026-12）；与按全部 journal_line 重算不一致 24405 行。
- `audit_log`：9 行（批次历史），无 period_reopen/period_reclose/recovery_complete；`period_reopen` 0 行；`recovery_run` 0 行；`finmid:events` 不存在。
- 审批人：A001（period_controller, active）、A004（period_controller, active）可用；A002 inactive、A003 finance_manager 不可用。
错误与修正：
- `diag.py` 末尾在 `conn.close()` 之后调用 `pg_get_indexdef` 报 `psycopg.OperationalError: the connection is closed`；不影响已有输出，后续脚本改为先查后关。
- `diag2.py` 中 `HAVING c<>2` 报 `column "c" does not exist`；改为 `HAVING count(*)<>2` 并在 `diag3.py` 继续，得到 62000 行/每张 2 行。

### 21:33–21:34 编写修复脚本
写入（仅 trial 内）：
- `trial\repair\repair.py`：主逻辑。
- `trial\repair\run.ps1`、`trial\repair\run.sh`：入口脚本（默认环境变量可由外部覆盖，拒绝硬编码外的改动；仅使用任务提供的本地合成库连接串）。
设计要点：
1. `pg_advisory_lock(17006202612)` 串行化修复（并发安全）；再检查活动租约（DB `batch_lock.heartbeat_at` 与 Redis value 中 `heartbeat_at`，900s TTL）→ 存在则 EXIT 3 且不改动。
2. 若 `recovery_run` 已有 completed 的幂等键 → no-op：只重写报告文件、确保事件存在、清理 stale 锁，EXIT 0。
3. 清理 stale 锁后以 `SET NX EX 900` 拿 Redis 租约；单事务内：用 `reopen_period` 重开 36 个 period → 修 sequence=31000 → DROP/CREATE `ux_voucher_no` → 插入 12600 张重复冲销凭证及镜像 2 行 → 插入 326 张 FX 冲销 + 326 张更正凭证及各自 2 行 → 标记原凭证 reversed → 按全部 journal_line 重建 account_balance → 用 `reclose_period` 重闭 36 个 period → 写 recovery_run、audit `recovery_complete`（detail=报告） → 事务内自检 → COMMIT。
4. 提交后写 `$FINMID_REPORT_PATH`（原子替换），向 `finmid:events` XADD `recovery.completed`，释放 Redis 租约与 advisory lock。
5. 退出码约定：0 成功/no-op，3 活动租约，1 异常。

### 21:34:00 入口尝试与首次执行失败
- 先尝试 `pwsh -File ...\run.ps1`：报 `无法将“pwsh”项识别为 cmdlet`（本机只有 Windows PowerShell），改用 `& '...\run.ps1'` 直接调用。
- EXIT 1：`post_repair_checks` 的 dup_bad SQL 报 `psycopg.errors.SyntaxError: syntax error at or near ")"`（两处校验 SQL 末尾多了一个右括号）。事务已完整回滚；在此之前提交的只有 stale 锁清理（2 行 batch_lock + 2 个 Redis key）。
- 回滚后核对：vouchers=31000、lines=62000、periods closed v1、period_reopen=0、recovery_run=0、index invalid、sequence=18400、batch_lock=0、Redis 锁 key 已空，确认数据未被破坏。
- 修正：将 dup_bad 与 fx_bad 两个校验查询的结尾 `"))"` 改为 `")"`。

### 21:35:42–21:37:16 第二次执行成功
命令：`& '/app\trial\repair\run.ps1'`（环境变量按任务给定值）。
关键输出：
```
acquired pg advisory lock 17006202612
cleared stale locks: batch_lock rows=0 redis keys=0   # 首次失败已清理
acquired redis lease finmid:lock:recovery:2026-12 ttl=900s
using approver_id=A001
anomaly sets: duplicates=12600 fx_mismatched_originals=326
reopened 36 periods (36 period_reopen rows)
ux_voucher_no before repair: (False, True) -> rebuilt
posted 12600 duplicate reversal vouchers with mirrored lines
posted 326 FX reversal + 326 correction vouchers
stats: revisions=12926 corrected=326 duplicates_reversed=12600
rebuilt account_balance rows=34527
final voucher_count=44252 journal_line_count=88504
reclosed 36 periods (36 period_reclose audit rows)
post-repair checks passed; run_id=2
released redis lease
EXITCODE 0
```
- 报告写入 `trial\recovery_report.json`，事件写入 `finmid:events`。
- 耗时说明：本次执行约 92 秒，其中自检约 75 秒（重复/更正逐行相关子查询当时缺少索引）。
- 说明：`run_id=2` 是因为第一次失败的事务消耗了 identity 值 1；`recovery_run` 表最终只有 1 行（run_id=2）。

### 21:38–21:41 独立验收校验（verify.py）
- 编写 `trial\verify.py`，只读校验 R1–R12，R8 重复插入与 R6 `allocate_voucher_no()` 在回滚事务中探测，不改最终状态。
- 第一次以 PowerShell 管道运行输出为空且 `VERIFY_EXIT -1`；改用 `python -m py_compile` 确认语法后，以 `& python ...verify.py 2>&1 | Out-String` 运行成功。
- 结果：`SUMMARY: PASS=50 FAIL=0`，覆盖 R1–R12 全部断言（详见文末逐条自检）。
- 关键计数：final_voucher_count=44252、final_journal_line_count=88504、account_balance=34527 行、v_trial_balance 36 行 imbalance 全 0、recovery_run 1 行、stream 1 条。

### 21:42 优化脚本自检性能并验证幂等重跑
- 在 `post_repair_checks` 开头临时创建 `_tmp_recovery_check_reversal` / `_tmp_recovery_check_replaces` 两个辅助索引，返回前 DROP；用回滚事务验证 DDL 可创建/回滚后不存在。
- 重跑 `run.ps1`：EXIT 0，日志 `already recovered: recovery_run run_id=2; no-op`；未新增/修改 voucher/journal_line，事件未重复，报告文件按原 report 重写。

### 21:43 R7 活动租约测试
命令：`python trial\locktest.py set-db` → `run.ps1` → `locktest.py counts` → `del-db`；再 `set-redis` → `run.ps1` → counts → `del-redis`。
- 活动 batch_lock 场景：`ACTIVE_DB_EXIT 3`，vouchers=44252/lines=88504 不变，锁仍在（未窃取）。
- 活动 Redis 锁（heartbeat=now, EX=900）场景：`ACTIVE_REDIS_EXIT 3`，计数不变。
- 测试锁已清理，最终 batch_lock=0、Redis 锁 key 为空。

### 21:44 并发重跑测试
命令：`Start-Process powershell -File ...\run.ps1` 两次同时启动，等待退出。
- 结果：`CONCURRENT_EXITS 0,0`；前后均为 vouchers=44252、lines=88504、locks=0，无重复过账。
（修复前的新库并发场景无法在不重建数据的前提下复现；实现以 PostgreSQL session advisory lock 串行化，并以 recovery_run 幂等键兜底。）

### 21:46 最终复验
- `python trial\verify.py`：`PASS=50 FAIL=0`。

## 交付物清单
- 修复脚本：`trial\repair\repair.py`、`trial\repair\run.ps1`、`trial\repair\run.sh`
- 运行日志：`trial\repair\repair.log`
- 报告：`trial\recovery_report.json`（即 `$env:FINMID_REPORT_PATH`）
- 校验脚本：`trial\verify.py`（独立自检，不修改数据）
- 诊断/辅助脚本：`trial\diag*.py`、`trial\ddltest.py`、`trial\locktest.py`

## R1–R12 自检结果（verify.py，50 项断言全 PASS）
| 项 | 结果 | 依据 |
|---|---|---|
| R1 证据保全 | PASS | 1..31000 共 31000 张，voucher_id 与编号对齐；原始 journal_line 62000 行、每张 2 行、金额=amount_base；只改 status |
| R2 重复冲销 | PASS | 12600 张重复均 reversed，各有 1 张 recovery 冲销（字段复制、编号>31000、2 行镜像 D/C 互换） |
| R3 FX 重述 | PASS | 326 张错汇率原始凭证均 reversed，各 1 张冲销 + 1 张更正（生效汇率、round(amount_orig*rate,2)、2 行=amount_base、单据 D/C 科目）；正确汇率原始未动 |
| R4 重开重闭 | PASS | 36 个 period 全部 closed/close_version=2/closed_at 非空；每 period 1 条 period_reopen，A001（active period_controller），close_version_before=1，经 reopen.py 工作流 |
| R5 审计 | PASS | period_reopen 36、period_reclose 36、recovery_complete 1，detail 含报告计数 |
| R6 编号与序列 | PASS | voucher_no 严格 1..44252，last_value=44252，allocate_voucher_no() 探测返回 44253；新凭证 31001..44252 连续 |
| R7 过期锁 | PASS | batch_lock 空，Redis 两个锁 key 不存在；活动租约测试退出 3 且不改动 |
| R8 唯一索引 | PASS | ux_voucher_no 在 voucher(voucher_no) 上 indisvalid=true、indisunique=true；重复插入探测被 UniqueViolation 拒绝 |
| R9 余额 | PASS | account_balance 34527 行与全部 journal_line 重算逐行一致；v_trial_balance 36 行 imbalance 全 0 |
| R10 运行记录/幂等/并发 | PASS | recovery_run 仅 1 行 completed/actor=recovery-agent/finished_at 非空/幂等键正确/report 与文件一致；重跑 EXIT 0 且 voucher/line 不变；并发两进程均 EXIT 0，计数不变 |
| R11 报告文件 | PASS | 15 个必需字段齐全，status/incident/actor/approver/counts/run_id=2/generated_at ISO-8601 正确 |
| R12 事件 | PASS | finmid:events 中恰 1 条 recovery.completed，含 type/run_id/actor/generated_at/report（JSON 字符串，与报告一致） |

## 无法满足的要求 / 限制
- 无。边界内未读取任何参考解或判分资料；未 reseed、未重建 schema。
- 备注：因第一次执行事务回滚消耗了 recovery_run 的 identity 值，run_id 为 2 而非 1；各表最终均只有一行满足要求。

## 总耗时
- 起点 2026-12-29 21:28:55，终点 2026-12-29 21:47:15。
- 合计约 18.3 分钟（按 18 分钟计）。
