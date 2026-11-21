# 批 0 冻结与止损报告

日期：2026-11-21。Spec：[spec.md §二 批 0](spec.md)。票据：
`.scratch/srct-identity-repair-20261121/issues/01-batch0-freeze-stoploss.md`。

## 结论

止损已在主库生效：fixture 722（JC 2042923，摩纳哥 vs 欧塞尔）的错绑
PropLine 683463（朗斯 vs 图卢兹）与两条污染别名退出全部读口，错价终值
冻结在 48 拍/144 条，解绑后零新增。分母三表从冻结原料复现，全口径对平。

## 起始冻结（`evidence/manifest.json`，代码版本 2f1706b3）

| 工件 | 行数 | SHA-256 前缀 |
|---|---:|---|
| 桥表 `jc_srct_identity`（bridge/ 目录） | 32,648（linked 29,943） | a7cdbd36 |
| 桥变体 `jc_srct_name_variants` | 229 | 378c3834 |
| 源 T 维表 `fixture_universe` 投影 | 49,239 | c09abd98 |
| 逐 ID 基线底稿 | 72,196 | 31b7730e（spec 钉死值全等） |

spec 输入钉（manifest `spec_input_pins`，冻结时当场重哈希）：11-15
bronze 前缀 9594b849 ✓、11-21 bronze 前缀 69784c4b ✓、旧三玩法 Silver
parquet 498922ce ✓；日页/行情树项目指纹 b42da9af 只登记不重算（审计
隔离复建口径）。

运行面水位（同 manifest）：错价对 722×`propline:pinnacle` 终值
**48 拍/144 条**（首 2026-11-20T03:28:47Z，末 2026-11-21T02:54:08Z）。
桥指纹=`bronze_anchor 108671983 / universe_rows 49,239`，与 spec 隔离
复建记录一致。

## 止损落地（v65，`identity_exclusions` 不可用名单）

| 排除行 | 键 | 效果（对账报告实测） |
|---|---|---|
| propline_binding | (722, 683463) | fixtures 解绑（propline_event_id=NULL）；join 守卫拒重绑 |
| quote_source | (722, propline:pinnacle) | 哨兵第二源腿读 None；store_events 写侧零写入 |
| alias | (129, Racing Club de Lens, propline) | 出 english_aliases/alias_index/clubelo·TM 桥/census，原料行保留 |
| alias | (402, Toulouse FC, propline) | 同上 |

机制：append-only 表（v24 行政排除表同型）+ 读口守卫（team_align 六读口、
别名学习双写入、哨兵读、join/写入）。排除不删原料，解除走取代关系。

## 错价对账（45/135 + 增量逐项）

审计冻结口径 45 拍/135 条（audit-official L93）；对账报告机器复核
`audit_freeze_reconciliation`：**前 45 拍恰为 135 条价格行，两数与审计
钉死值全等**。审计截点后哨兵仍在采（开球 11-21T19:45Z），**新增 3 拍/
9 条**，逐观测列于 `evidence/stoploss-report-20261121.json`
（`after_audit_freeze` 单列，末拍观测含主/平/客 2.08/3.90/3.40 朗斯场
价）。v65 生效后增量收敛为 0。

## 分母复现（`--baseline` 机器复核全过）

72,196（Bronze ID）／71,521（旧 Silver ID）／29,579（Silver∩linked）／
29,943（linked 全量）／29,855（linked−88 比分冲突）——基线文件 SHA 与
spec 钉死值全等；研究桥面 32,648/29,943 与冻结 manifest 一致。

## 悬案与移交

- **683467 双侧重验**（正确候选，AS Monaco–AJ Auxerre）：批 1 裁决。
  排除名单第 5 行把 (722, 683467) 也钉为禁冷启动自动绑——即便将来别名
  学习补齐 AS Monaco/AJ Auxerre 使该事件可解析，join 也不会抢在人工
  裁决前重绑；重验通过后走显式绑定通道。
- 正确重绑后的**新行与旧行混源处置**：quote_source 排除把 722 的全部
  `propline:pinnacle` 行挡在消费外；批 3 重接时需另行裁决（快照级隔离
  或重采），排除行 reason 已注记。
- **特征隔离现状**：错价对下游为零（audit 坐实 bet_legs/track2/
  market_baseline/frozen_decisions 均 0），价格面隔离即特征面隔离；
  Gold xG/射门错场是另案实例（427+2+4），归批 3。
- **七项圈内去向对平**（34/2,053/314/338/88/29,855/39,514 ↔ 72,196）
  需 bronze 五玩法面数据逐项复算，归批 1 验收（本批复现的五个口径
  为基线文件可独立支撑的全部）。
- 运行栈注意：serve 栈每 flow run 重导工作树，v65 已经由此在主库生效
  （10-31 已知行为）；合入部署后无额外迁移步骤。

## 评审记录

- 双轴 review（Standards/Spec）发现并已修：forecast `_team_aliases`
  别名读口漏守卫（改走属主守卫口 `team_align.aliases_for_team`）、
  683467 自动重绑缺口（加第 5 行排除种子）、冻结 manifest 输入钉缺
  （补 spec 输入表重哈希）、135 价格数未机器复核（补
  `audit_freeze_reconciliation`）、证据件只落在未跟踪 `.scratch/`
  （manifest+对账报告已随本目录提交）。
- 对抗性 correctness review 见提交流水（第三轴）。
