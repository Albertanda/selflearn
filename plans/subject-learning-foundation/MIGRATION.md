# Subject Learning 历史数据迁移工具

协调补修说明（2026-11-08）：当前实现与补充验收以 `REVIEW_SL-08.md` 为准，原 worker 报告保留为历史交付。

## 状态

已实现并只在**临时生成的历史 schema 合成副本**演练；**没有对真实用户库运行，没有真实迁移授权，也没有应用启动自动迁移**。真实执行前必须单独 review、备份、停写和回滚演练。

## 1. 工具位置

- 核心：`deeptutor/subjects/learning/migration.py`
- CLI：`scripts/migrate_subject_learning.py`
- 测试：`tests/subject_learning/test_migration.py`、`test_sl_08_02.py`

CLI 需要显式 `--source`（历史快照 JSON）、`--target`（科目目录）、`--subject-id`、`--owner`；没有默认目标，没有 GET/startup 调用，不读取环境中的真实 home 自动定位。

目标目录须已存在，目录名与 subject-id 一致。`--owner` 是离线操作者声明的预期身份；源快照有 owner_scope 时必须匹配。源快照缺少身份元数据时，工具不能独立认证所有者，不能把该选项当作多租户权限认证。

## 2. 合成历史快照

输入是一个 JSON 对象，字段与 `legacy_projection.read_legacy_snapshot` 兼容：

```json
{
  "schema_version": 1,
  "subject_id": "subj_example",
  "legacy_versions": {"schema_version": 1, "study_index_revision": "idx_1"},
  "materials": [],
  "texts": {},
  "knowledge_points": [],
  "study_index": {"revision": "idx_1", "questions": []},
  "question_links": {"revision": "ql_1", "links": []}
}
```

工具通过既有 `legacy_projection.project_snapshot` 读取；不重抽取、不按同名确认身份、不伪造引用。没有可用源证据的题/概念保留在 `legacy_unmapped`。

## 3. 命令

```bash
REPO=/path/to/selflearn
cd "$REPO"
CLI=.venv/bin/python
TOOL=scripts/migrate_subject_learning.py

# 1) 只读校验/计数，不创建目标文件
$CLI $TOOL dry-run --source /tmp/legacy.json --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example

# 2) 显式备份，不激活
$CLI $TOOL backup --source /tmp/legacy.json --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example

# 3) 备份 + journal + 原子激活（必须显式 --confirm）
$CLI $TOOL execute --source /tmp/legacy.json --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example --confirm

# 4) 只读状态
$CLI $TOOL status --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example

# 5) 中断恢复（只处理 backed_up 且状态未后写）
$CLI $TOOL recover --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example

# 6) 回退（必须显式 --confirm；有后写则拒绝）
$CLI $TOOL rollback --target /tmp/subj_example \
  --subject-id subj_example --owner owner-example --confirm
```

退出码：0 成功；2 安全拒绝/错误（stderr 是安全 JSON，不含 key/正文）。

## 4. 写入内容与消费者

- 唯一正式激活文件：`<target>/learning/sl05_knowledge.json`（SL05 规范单文件）。
- 被 `deeptutor.subjects.learning.concepts.read_state`、`review.legacy_projection`、`reference_resolution` 和题目读取接口消费。
- `legacy` 保留旧 id 及 `legacy_unmapped` 状态；`source_publication.concept_map`/`question_map` 保留旧 id 到投影 id；`legacy_question_links` 保留旧链接；不删除旧材料/课程文件。
- 旧材料正文、课程树、workbench 索引不被本工具重建；迁移不调用 parser/embedding/LLM/rerank。
- 迁移不是“同名即确认”：投影概念保持候选/未确认状态，用户须在 review 流程确认。

## 5. 安全/故障语义

目录：`<target>/migration/`
- `sl08_journal.json`：phase、source hash、before/after hash、backup 路径、计数。
- `sl08_planned.json`：待激活的规范 state 与 hash（用于中断恢复）。
- `backups/<migration_id>/state.before.json` 或 `ABSENT`、`manifest.json`。

执行顺序：只读校验 → 空间预检 → journal `prepared` → 备份 durable → journal `backed_up` → 原子替换规范 state → journal `activated`。

- 目标已有不同规范 state 且不是同一迁移：拒绝覆盖。
- 空间不足：在写 state 前失败。
- `os._exit`/崩溃在备份后：`recover` 用 planned state 完成，或检测当前 hash。
- journal 损坏：拒绝；不改 state。
- rollback：仅当当前 state hash 等于本次 after hash 时恢复 backup；否则 `ROLLBACK_CONFLICT`，保留后写。不会清空目录/删除无关新增文件。
- 重复 execute：同 source/state 已 activated 时返回 duplicate，不重写。
- 备份/journal 路径必须 confined 在 target 内。
- execute/backup/recover/rollback 使用同一目标目录锁，检查、备份与激活都在锁内；存在未完成日志时不能用新 execute 覆盖。
- prepared 阶段中断且目标未变时，recover 将其安全标记 rolled_back 后允许重新执行；backed_up 恢复必须同时匹配日志 ID、预期哈希和计划内容。
- 激活后但日志未更新、回退中途的进程退出均可恢复；任何后写冲突保留用户内容。回退完成后再 execute 也不能覆盖期间新增的规范数据。
- 私有备份必须保留原始字节才能无损恢复，可能包含课程正文；它不是可公开的验收日志。CLI 只输出计数、路径和哈希等元数据，不输出备份正文；备份和源快照应保留在受控目录，不提交仓库。
- 备份使用文件同步及原子替换；这仍不代表已验证硬件断电、损坏磁盘或所有文件系统的恢复能力。

## 6. 演练证据

`test_migration.py`：
- 两种合成历史 schema（通过 `legacy_projection` 的合成快照）dry-run/execute。
- 旧 ID、unmapped、question links 保留；`concepts.read_state`/`review`/`reference_resolution`/questions 实际读取。
- 重复执行幂等；手动 backup 不激活。
- `after_backup` 故障恢复；子进程 `os._exit(91)` after backup 后恢复。
- 坏 journal 拒绝；磁盘不足预检；后写 rollback CAS 冲突；symlink/非法 target/source 拒绝。
- 所有测试使用临时 runtime；无真实数据、无模型/网络调用。

## 7. 真实用户执行前置（未完成）

1. 单独授权与变更单；冻结目标、owner、subject。
2. 停止相关写入/任务，取得完整备份并验证可恢复。
3. 在真实副本先 dry-run，核对实体/链接/未映射计数和空间。
4. 真实执行后核对 `sl05_knowledge.json` 消费者与旧材料/课程仍可读。
5. 如需回退，先确认无后写；否则走冲突处理，不删除用户新内容。
6. 不把真实教材/密钥放进公开样例/日志/测试。

真实迁移尚未执行；不能把本次合成演练说成真实用户库已迁移。
