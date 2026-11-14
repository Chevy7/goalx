# 13 U11 监测小票——E-36 信号②③④自动腿（E-49）

Type: task
Status: resolved
批次: 二波；spec=`spec.md` U11 节（User Stories 20–22）；非 EV 面建设条

## Question

按 spec U11 执行 E-49（唯一建设票，豁免理由=补全 E-36 决议断裂载体）：

1. **信号②自动腿**：分玩法 overround rolling 读数（bronze 末笔面派生，
   H8 R1 同源扩展）+ lottery.gov.cn tzgg/zctz 公告页最小爬拍 diff（列表
   页薄面）——验收=历史三次断点（2014-10/2019-02-11/2020-11-01）回溯
   校验可复检出；2026 停售新规官方原文补核（E-14 open 项）随车。
2. **信号③④**：联赛构成漂移读数（fixtures/match_codes 派生）+轻扫执行
   载体；读数落 edge_observations/周报惯例。
3. **红线**：监测读数不当搜索手段（E-34）、不进三窗不产候选；行为变更走
   三轴 review + PR base=main。

晨检接线按 H8 先例（读数项+缺档可见），栈重启归运维步。

## 2026-11-13 夜 resolved 记录（协调者）

- 交付并合 main：af211c1（实现：jc_overround 五玩法+league_mix+lottery_gov 薄面+两 deployment
  +晨检 29/30 项）+ 3e36111（三轴修复：F1 周窗时区 astimezone(UTC)/F2 空解析致盲 empty_parse/
  F3 信号④运行证据派生/F4 cap 文案分立/F5 分玩法黄可见/F6 charset+杂项）→ merge 29a31e3。
  2291 tests 绿 / 覆盖率 93.54%；断点回溯归档=research/u11-breakpoint-retrocheck.md
  （2019 +2.95pp / 2020 +0.51pp 均复检越门；2014-10 超 bronze 面不可复检已注记）。
- 首拍已实跑：lottery.gov.cn 可达（浏览器 TLS 画像+Referer），33 条公告入账落语料树 raw。
- 运维步挂号（待人裁后执行）：task serve-schedules 栈重启注册 lottery-ann-weekly + quarterly-sweep；
  首拍 2026-11-17（周二 09:30）；W45 drift 黄态读数（ttg/hafu −2.85pp、crs −3.98pp、had 11 月抬升
  ~1pp）+ E-14 停售新规原文补核=人裁定读数项。
- 2026-11-14 人裁（全按推荐）：W45 drift 黄态=**观察不唤醒**（单周黄+月级回收形态，挂 12-01 月读复核；had 11 月抬升 ~1pp 与 E-14 停售新规窗的相容性随公告爬拍补核并线）
