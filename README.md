# 赶集接访材料核验台

摊位先匿名登记咨询类别，居民之后用自己的已登记身份认领咨询。居民在本机计算材料摘要，并决定由哪位经办人、在何时之前核验哪一项材料。跨岗位经办人核验本人当前权限后只看到所分派的摘要。协调员查看材料进度，在必需项目全部核验后出具签章凭据。用途限于材料核验和进度证明，房屋审批、规划与选址另有线下流程。

## 启动和管理员操作

需要 Python 3.11 和 SQLite 3.35 以上版本。本项目只使用标准库，从项目根目录运行。

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q marketdesk tests
python3 -m marketdesk demo
python3 -m marketdesk initialize
python3 -m marketdesk create-key
python3 -m marketdesk serve
```

演示使用合成登记，通过真实回环接口完成匿名认领、三类核验、签章、图纸补正和第二轮签章，并核对旧凭据。临时数据会随演示结束清理。服务默认只监听 `127.0.0.1:8071`。用 `--db` 与 `--key` 分别指定数据库和签章文件。服务信任本机管理员、系统时钟和独占文件，生产部署的实名审核和纸质原件核验由已获授权的现场流程承担。

管理员用 `import-registry` 导入权限为 `0600` 的 UTF-8 JSON。对象可含 `offices` 和 `people` 两组数组，每组至多 80 项。任何登记错误会使整份导入回滚。

| 登记项 | 字段 |
| --- | --- |
| 机构 | `code`、`name`、`area` |
| 人员 | `code`、`name`、`role`、初始 `password`，工作人员另含 `office` |

岗位含居民 `resident`、接访人员 `stall`、协调员 `coordinator`、审计员 `auditor`，四类核验员岗位分别为 `registrar`、`surveyor`、`design_reader`、`safety_reader`。每位核验员只能承担一个材料类别。居民不属于机构，只有同服务片区的核验机构和案件归属机构可形成授权。内部标识为 3 至 64 位小写字符，首位为英文字母。

用 `set-status` 停用或恢复登记人和机构，用 `reset-password` 在本机终端重置口令。停用时旧会话和受影响的待用披露权限会终止，重新启用后须重新登录和授权。已签结论仍可查证。`clean` 清理过期的登录失败记录和授权。`registry-report` 查看指定机构的账号与暂停影响，用 JSON 文件传入 `office`，人员报告另支持 `active_only`、`limit` 和 `after`。

## 居民终端

运行 `python3 -m marketdesk.terminal --help` 查看终端操作。每人以独占会话文件登录，口令由交互终端输入，不用命令行传递。登记成功后的作业可用 `call` 传递 JSON 文件或标准输入。

- 接访员使用 `print-card` 将认领卡写入新的独占文件。卡值不显示在标准输出。居民用 `claim-card` 认领。更正未认领咨询时可以带原卡使用 `replace-card`，原卡随即失效。
- `mark-material` 在本机读取材料并计算 SHA-256，服务器所需字段只有摘要。原件应由提交者或核验人按线下协议保管。
- `save-evidence` 将签章或审计片段保存到独占文件，可由登记方使用原签章配置执行 `verify` 或 `verify-export`。
- 结束终端操作可用 `logout`，还可重新核验口令或更改自己的口令。会话有效期一小时，关键操作要求本会话在最近四分钟内再次核验口令。

## 业务生命周期

咨询卡有效七天，须与已登录居民身份一起使用。认领转成正式核验申请，使用过的卡无法被其他居民再次认领。已认领后，原接访员的咨询清单仅显示类别和状态。应用不保存身份证号、家庭住址或材料原文。

材料类别包括住户 `household`、地点 `site`、图纸 `drawing` 和安全材料 `safety`。合成原址加层 `extension` 需要住户、图纸和安全材料，原址重建 `rebuild` 需要住户、地点和安全材料，另行选址 `relocation` 需要住户、地点和图纸。授权最长 48 小时。核验员只有打开有效授权后才能提交结论，不能代居民转交本人的范围。居民可在结论形成前撤回，核验员也可退回未完成授权。

居民替换一项材料后，只终止该项旧版本的待用权限。其他类别已有结论保持有效。形成签章后需先开始一轮补正，之前签过的凭据保留原内容并显示历史状态。协调员不能读取摘要，审计可以按本机构参与过的事实查看事件或核对签章片段。

## 已认领咨询的权属异议

纸卡编号只用于当次匿名认领，窗口陈述也只是文字线索：二者都不能改变归属。归属只能由异议流程的共同决定改变。

1. 异议居民以本人已核验身份（关键写入需最近四分钟重新核验口令）调用 `file-dispute`，针对一条已认领咨询提出异议，选择该咨询所属摊位的一名在岗 `stall` 作为选定受理人员，并提交 1 至 4 项本机算出的材料摘要线索与陈述。原认领人不能对自己名下的咨询提异议；同一咨询同时只允许一件待处理异议。
2. `list-intake-staff` 返回本摊位接访人员名册。只有被选定的受理员能通过 `view-dispute` 看到双方需要比对的材料线索明文摘要与逐类比对结果；同摊位其他接访员、其他机构均查不到该异议。受理员用 `record-dispute-comparison` 记录比对结论，服务器同时保存重算的逐类一致标记。
3. 申请人与原认领人分别调用 `confirm-dispute-facts` 确认自己提供的核对事实；原认领人确认时冻结在案材料版本与摘要快照。异议人在自己的页面、时间线、结论、授权和回执列表中都看不到原认领者的材料摘要、核验员或其旧回执；系统本就不保存联系方式。
4. 原摊位协调员（`coordinator` 且机构等于案件归属摊位）与同服务片区、另一独立机构的审计员（`auditor`，同 `area` 且机构不同）分别调用 `cast-dispute-vote` 投出 `uphold`（维持原归属）或 `transfer`（改由异议人办理）。两票一致时同一事务内作出共同决定；两票分歧时异议保持待处理，同一席位可凭新请求改判收敛，每次投票都写入审计链。
5. 异议待处理期间，原申请的材料保管关系、授权、结论与签章全部保留，但 `open-review`（新增披露）与 `issue-certificate`（出具新凭据）返回 `dispute_in_progress`；协调清单、核验到期清单和授权页面对既有等待核验标注 `dispute_suspended` 与案件级 `dispute_hold`。时间照常流逝，期间过期的授权在裁定后仍按原期限规则不可重新开通。
6. 裁定 `uphold` 后持有解除，原认领人可继续办理；裁定 `transfer` 时建立新的归属边界（`ownership_boundaries` 与材料、授权、结论、凭据上的 `boundary`）：案件 `owner` 改为异议人，清单、轮次从边界 2 重新开始且全部为空。原边界的任何摘要、核验、授权或回执都不进入新人的页面；原认领人仍可在自己的旧边界页面查看并核对自己的旧回执。
7. 旧签章用原密钥仍可验签且 `valid=true`，状态新增 `ownership_transferred`，表示它仍证明签发当时的事实，但此后不再证明当前归属；维持原归属时状态仍为 `current`/`historical` 等原语义。
8. 异议受理与签章相遇时，两类写入都经 `BEGIN IMMEDIATE` 事务串行化；审计链序号与时间戳给出各动作合法发生的先后（先提交的签章合法有效，后受理的异议可继续；先受理则签章被持有规则拒绝）。`file-dispute`、`confirm-dispute-facts`、`record-dispute-comparison`、`cast-dispute-vote` 均支持同一请求编号与原内容重放；决定生效后重复投票返回 `dispute_decided`，重复提交同一决定不会二次建立归属边界或续办。

`python3 -m unittest discover -s tests -p test_disputes.py -v` 覆盖维持/转移两种裁定、已签与未签申请、受理前后流程、双方页面/会话/独占回执文件隔离、席位与片区越权、分歧收敛、幂等与并发顺序；`python3 -m marketdesk demo` 末尾的异议章节用合成人员在真实回环接口上走完转移流程。

## 接口约定

本机回环 API 接收 UTF-8 JSON。POST `/v1/session` 提交 `code` 和 `password`，后续在 Bearer 请求头中带会话凭据。POST `/v1/recheck` 接收 `password`，POST `/v1/change-password` 接收 `previous` 和 `new`。所有日常办理统一 POST `/v1/call`，顶层含 `action`、`request` 和 `body`。成功在 `data` 中返回，失败在 `error` 中返回稳定代码和值。已生效的写入可由同一身份使用原请求编号及原内容取得原结果。授权打开等敏感读取会重新验证当前权限，历史成功结果不重新授予敏感读取权。所有时间为 UTC Unix 秒，期限采用左闭右开区间。

| 业务操作 | 正文字段 |
| --- | --- |
| `record-consultation` | `code`、`topic` |
| `revise-consultation` | `consultation`、`topic`、`previous_card` |
| `view-consultation`、`discard-consultation` | `consultation` |
| `list-consultations` | 可选 `state`、`after`、`limit` |
| `claim-consultation` | `consultation`、`claim_card` |
| `list-intake-staff` | `consultation`，返回该咨询所属摊位的在岗接访人员 |
| `file-dispute` | `dispute`、`consultation`、`handler`、`statement`、`clues`（`category`+`digest` 列表，1 至 4 项） |
| `confirm-dispute-facts` | `dispute`，可选 `note`；申请人与原认领人各自确认 |
| `record-dispute-comparison` | `dispute`、`conclusion`（`clues_consistent`/`clues_inconsistent`/`clues_partial`），可选 `note`；仅选定受理员 |
| `cast-dispute-vote` | `dispute`、`verdict`（`uphold`/`transfer`）、`reason`，可选 `note`；协调员与同片区独立审计员各投一席 |
| `view-dispute` | `dispute`；按当事人、选定受理员、两类裁定岗位分别投影 |
| `list-disputes` | 可选 `state`、`after`、`limit`；按居民当事、受理员经办、摊位协调、同片区审计四个范围 |
| `attach-material` | `case`、`version`、`category`、`digest` |
| `grant-review` | `case`、`version`、`category`、`reviewer`、`permission`、`expires` |
| `revoke-review`、`open-review` | `permission` |
| `return-review` | `permission`、`reason`，原因可选 `temporary_absence`、`conflict_declared`、`incorrect_routing` |
| `enter-finding` | `permission`、`digest`、`result`、`reason` |
| `close-case`、`reopen-case` | `case`、`version` |
| `issue-certificate` | `case`、`version`、`certificate` |
| `view-certificate` | `certificate` |
| `view-case` | `case` |
| `case-timeline` | `case`，可选 `kind`、`category`、`after`、`limit` |
| `compare-cycles` | `case`、`from_cycle`、`to_cycle` |
| `list-cases`、`coordinator-queue` | 可选 `after`、`limit` 及所需状态筛选 |
| `list-permissions`、`list-findings`、`list-certificates`、`reviews-due` | 按相关办理体及游标分页，其中核验到期列表用可选 `seconds` |
| `staff-list`、`view-audit`、`export-audit` | 名册使用 `office`，审计使用分页字段，导出使用 `start`、`end` 及可选 `case` |
| `whoami`、`signout`、`sessions`、`retire-session` | 会话列表允许 `limit`，停用另一会话使用 `session` |

核验通过用 `verified` 和 `source_confirmed`，需补正用 `needs_correction` 并附 `document_unreadable`、`identifier_disagrees` 或 `signature_absent`。等待清单对本机构的待办理申请按游标查询，可选 `status` 和 `overdue`。它不包含居民的材料摘要。`reviews-due` 只返回本人有权处理且即将到期的授权。

## 离线复核

`inspect` 校验审计链、材料序列、授权事实和签过的凭据引用。`archive` 将活动数据复制到一个新的独占 SQLite 文件，校验通过才公开副本路径。`inspect-archive` 用原签章配置复核副本，不把副本当活动服务。审计导出受本机构权限和所选开始、结束时间限制，最长 31 天，每份最多 180 项，可用 `verify-export` 对照仍持有的审计记录。签章密钥只由登记方保管。
