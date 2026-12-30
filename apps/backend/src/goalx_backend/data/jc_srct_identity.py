"""
JC SP↔源T sid 历史身份对齐件（feature-mining 票 06；研究库面）。

JC 官方 SP 历史场（bronze jc/sp_history，十年 72K 场）× 源T
fixture_universe（49,239 场）的确定性身份桥——④赔率序列族跨源时序
拼接的最大缺口（research/02-inventory ③；主库 ``source_match_links``
仅前向，票 77/ADR-0012 是运行面「名字桥」先例，本票把同一身份机制
铺到历史全量面）。**只建面不建假设**：对齐件不产任何特征。

四步确定性键（禁自信合并：唯一命中才落链，多候选/零候选挂因队列）：

- ① ``name_day``（tier1）：主客全名 + 最后变价北京日精确——联赛门定向
  （JC 联赛受控词表折 CorpusScope 名）优先，全域唯一兜底（源T 联赛标签
  漂移时不丢唯一命中，``meta.league_free`` 留痕）；
- ② ``name_window``（tier2）：同键窗口 ``[last, last+7]`` 唯一——JC 停售
  ≈开球、变价末日可早于开球日（深夜场/无临场变价），真树实测同日命中
  9.7K、窗内位移再捕 11.1K，窗口方向安全（last>开球日零例）；
- ③ ``derive_*``（tier3）：联赛+窗口+**单侧全名精确唯一锚**推另一侧——
  变体侧双**当季**词典门（JC 名不在源T 候选行当季词典 且 候选源T 名
  不在 JC 当季词典——同季同名撞车=德比/双赛周真危险拦下，跨季名复用=
  改名收获合法场景放行，真树实测联赛级全季词典过度拦 1.8K 场）；
  对侧锚集须空或同场（互相拆台即弃）；
- ④ ``variant_*``（tier4）：JC teamId 锚定的变体组回放——③ 与①②链接
  收获 (JC teamId, JC 名)→源T 名 对（赞助冠名变更/系统性字面变体如
  赫塔费/赫塔菲、巴黎圣日尔曼/巴黎圣日耳曼的跨源异形），回放再走①②键。
  收获快照在回放前冻结（回放链接不反哺），单轮即定、序无关。

v9 两道跨赛事防线（spec 票 02）：①**中立场反向探针**——前向名字键落空时按
(客, 主, 日) 查（杯赛决赛中立场「主队(中)」等源T 登记成主客互倒的场），
须联赛门佐证且唯一、位移 ≤ ``REVERSED_PROBE_MAX_DRIFT_DAYS`` 才落链
（``meta.reversed_neutral``，不收获别名，strict 须换向比分相符）；②**兜底的
开球纪元门**——league_free 兜底的唯一候选开球日距末次变价 >
``LEAGUE_FREE_MAX_DRIFT_DAYS`` 天即不落链，挂 ``league_free_epoch_conflict``
（ambiguous，候选 sid 入 meta，进裁决队列）。已证错链形态：杯赛官方 ID 挂到
同对阵同比分的联赛场。

v10 跨标签门（spec 票 02「跨标签匹配须有独立赛事阶段证据」）：竞彩标签与源T
标签归一后不同的链（兜底、变体回放），只有 (竞彩标签, 源T 标签) 对在**赛事族
登记表**（:data:`JC_LEAGUE_FAMILIES`，逐对写依据）里、且源T 行的 stage 列与登记
阶段相符才保留；否则不落链，挂 ``cross_label_unverified``（ambiguous，候选入
meta，进裁决队列）。登记表内的直链（tier1/2 兜底）以登记表+阶段证据替代比分作
独立佐证（无效场次也可 strict；比分不符仍不放行）。配套**阶段族探针**：前向
名字键落空时（源T 名带「(中)」场地标记、或登记成主客互倒的阶段行）按登记表
找候选，位移 ≤ ``REVERSED_PROBE_MAX_DRIFT_DAYS``、唯一即成链——不收获别名，
strict 须结算比分相符。同标签链行为不变；人工强制链不受门约束。

比分对账 = report-only 审计（非准入键）：JC ``sectionsNo999`` 终场比分 ×
源T goals 逐链标记 ``score_check``——JC 台账有未结算占位（0:0 簇）与改判
差异（判负改比分），不能作门；账面 per-tier mismatch 率是错链透镜。

挂因队列（miss 行带 cause，不硬凑）：

- ``league_absent``：受控词表内、源T 语料零行（瑞超——结构性缺口）；
- ``league_day_empty``：联赛在、窗内零场（源T 该比赛日洞）；
- ``name_unresolved``：窗内有候选但无确定性键命中（meta 留窗内候选）；
- ``ambiguous``：多候选（meta.candidates）。

口径细节：

- JC 侧无 kickoff（银面 137/71,521 才有）——时间信号=五玩法变价末日
  （max updateDate，北京日）；源T 侧 kickoff=北京 naive 墙钟日；
- JC 赛季轴 = 最后变价日 Jul→Jun 折 ``2016-17`` 形（与源T season 标签
  同形，夏令联赛亦然）；
- 同一源T sid 被 JC 多场认领（重售/改期双挂）合法保留双链（键按 JC 场
  唯一），账面 ``sids_multi_claimed`` 计数可见；
- CorpusScope 外联赛（日职/美职/巴甲等，JC 面 121 联赛的大头）不进桥面，
  物化报告 ``out_of_scope`` 计数——源T 语料本就无这些联赛。

增量纪律：输入指纹（bronze 文件锚、universe 行数+最大开球+廉价内容
摘要）不变 → 零动作零写入（noop）；变了 → 全量确定性重建（DELETE+
INSERT）——本面 ~3.3 万行、秒级重建，整面粒度换取重跑字节级一致
（流序确定，jc_silver 同则）。摘要兜 universe 就地值回填、摘要外深度
改写不在承诺内（``--full`` 兜底，票 05 同款边界）；bronze 缺席或读成
空面+旧面非空 = degraded 不清面（空 face 重建清零旧面是红线）。首跑（旧面
空）照常建面，但这个豁免的资格在写事务内、拿到写锁之后才复查——事务外
判「旧面为空」读到的只是已提交快照，并发物化刚建好的面不被空输入清掉。
写入口径：整跑一事务（atomic），中途失败回滚旧面完整。

消费红线：链接仅研究库面，不回写主库 ``source_match_links``（那是运行
面前向链，ADR-0012 属主）；④⑦族读侧按 tier 自选信任度，score_check
mismatch 行慎用。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import duckdb
from loguru import logger

from goalx_backend.data import mapping, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.leagues import RAW_LABEL_TO_SCOPE

# 站内中文名规范化（剥「(中)」场地标记 + 受控别名）的属主是 srct_identity；
# 本模块只读复用，不另立一份（两处口径分叉=身份判定的隐性裂缝）
from goalx_backend.data.srct_identity import ZH_NAME_MARKER_SUFFIX, canonical_zh_name
from goalx_backend.db import atomic, table_exists, utc_now_iso

DuckCon = duckdb.DuckDBPyConnection

#: 面版本戳（口径变更时递增，account 可查）
FACE_VERSION = "jc_srct_identity_v1"

#: v2 目录面版本戳（值随口径变更递增）：v2=批 1（收获闸+tier4 回放恢复
#: + strict 统一佐证语义）；v3=批 2 终态闸（数字比分须开奖组合佐证，
#: 赛中截面判 unsettled）；v4=批 5（人工裁决通道消费 catalog_link 覆写
#: + 读口版本化切换——v1 桥冻结退役）；v5=票 14 #2（比分换向自洽=
#: ok+meta.orientation_swap，mismatch 只剩真分歧）；v6=票 16（uniform
#: 官方完场作第二结算佐证源——JC 归档早于开奖的 unsettled 用 uniform
#: 比分替代归档截面对账）；v7=续修批 2（主客方向由球队身份判定——
#: 同向身份×反向比分=分歧 ``score_reversed``、身份对不上方向
#: ``orientation_unknown``，不再用比分反推换向）；v8=续修裁决 2（人工方向裁决
#: ``catalog_orientation`` 入面——名字判不出的换向经 confirm 按换向归一，
#: 与行自身证据矛盾的不施加并标 ``orientation_conflict``）；v9=中立场反向
#: 探针（主客互倒+联赛门佐证的链 ``meta.reversed_neutral``）+ league_free
#: 兜底的开球纪元门（候选开球日距末次变价 > ``LEAGUE_FREE_MAX_DRIFT_DAYS``
#: 天不落链，挂 ``league_free_epoch_conflict``）；v10=跨标签门（登记表外的
#: (竞彩标签, 源T 标签) 对不再凭比分给 strict，挂 ``cross_label_unverified``）
#: + 阶段族探针（中立场同序/互倒的阶段行按登记表成链）
FACE_VERSION_V2 = "jc_srct_catalog_v10"

#: bronze 数据集坐标（属主=data/ingest/jc.py；本模块不 import ingest——
#: importlinter 分层契约，leagues.py 同款注释先例）
JC_PROVIDER = "jc"
JC_SP_DATASET = "sp_history"

#: 待源窗（日页滞后+1 日余量）：anchor 在窗内的 miss 是待收编非缺口。
#: 值须随 ingest/srct_night.CURRENT_SEASON_LAG_DAYS（分层契约不 import）
#: 同步：LAG 改动时此处一并调（test_unaccounted_miss_rows_gate 钉关系）。
PENDING_SOURCE_DAYS = 3

#: JC 联赛名（leagueAbbName）→ CorpusScope 源T联赛名受控词表。
#: 真树全量分布实测（72,119 场 121 联赛）：scope 内 15 项目标全部直名，
#: 仅欧冠/欧罗巴两个跨源词形差一字；词表目标域 ⊆ CORPUS_SCOPE_LEAGUES
#: 由单测钉住。JC 不售卖的 scope 联赛（土超）留映射、零行无害。
JC_LEAGUE_TO_SCOPE: dict[str, str] = {
    "英超": "英超",
    "英冠": "英冠",
    "西甲": "西甲",
    "德甲": "德甲",
    "意甲": "意甲",
    "法甲": "法甲",
    "荷甲": "荷甲",
    "葡超": "葡超",
    "土超": "土超",
    "比甲": "比甲",
    "苏超": "苏超",
    "瑞超": "瑞超",
    "挪超": "挪超",
    "欧冠": "欧冠杯",
    "欧罗巴": "欧罗巴杯",
}

#: v2（批 1）：JC 联赛名 → 源T 日页赛事标签改名词表。JC 121 联赛中 66 个
#: 与目录标签直名相同（不在表内原样精确匹配）；下列 39 个经 JC 队名在候选
#: 标签下的出现计数实证（批 1 报告附底稿）。多目标元组 = 源T 按洲际/半季
#: 拆分而 JC 归一售卖（世预赛按洲、墨超按秋/春/附）。女足/次级标签绝不
#: 前缀并入（spec story 3：瑞典女超/瑞典甲与瑞典超各归各）。
JC_LEAGUE_TO_CATALOG: dict[str, tuple[str, ...]] = {
    # —— 15 项 CorpusScope 内的两个跨源词形（v1 同款）——
    "瑞超": ("瑞典超",),  # 审计根因：日页标签「瑞典超」，scope 清单字面「瑞超」
    "欧冠": ("欧冠杯",),
    "欧罗巴": ("欧罗巴杯",),
    # —— 高量缺口联赛（队名重叠 ≥8 实证）——
    "日职": ("日职联",),  # 审计三钉 2033323/24/25 ↔ 2701852/2701847/2701849
    "美职": ("美职业", "美职业附"),
    "巴甲": ("巴西甲",),
    "墨超": ("墨西联秋", "墨西联春", "墨西联附"),
    "沙职": ("沙特联",),
    "圣保罗锦": ("巴圣锦标", "巴圣锦标附"),
    # v10 LLM 映射普查实证的同赛事双译名/半季拆分（ambiguous×候选联赛
    # 计数=证据；智利甲半季拆分同墨超先例；「附」=季后赛标签族）。
    # 词表批 2（残池处置普查）：**多目标条目必须含原名**——显式条目会
    # 取代 identity 缺省映射，漏写原名会把源侧平名行挤出联赛门
    # （批 1 自伤实录：智利甲/亚冠精英/解放者杯 143 行卡死，普查回收）。
    "解放者杯": ("解放者杯", "自由杯"),  # 平名 198 行 + 自由杯 n=188
    "澳超": ("澳超", "澳洲甲", "澳洲甲附"),  # 平名 191 链行（探测器 1122 补身份）
    "智利甲": ("智利甲", "智利甲春", "智利甲秋", "智利甲附"),  # 平名 2178 行
    "亚冠精英": ("亚冠精英", "亚冠杯"),  # 平名 305 行
    "国冠杯": ("国际冠军杯",),  # n=38
    "公开赛杯": ("美公开赛",),  # n=28
    "欧协联": ("欧协联", "欧会杯"),  # n=24+平名 6 链行（探测器 2026-11-22 补身份标签）
    "中北美冠": ("美冠杯",),  # n=20
    "荷乙": ("荷乙", "荷乙附"),  # n=19
    "苏足总杯": ("苏总杯",),  # n=19
    "比甲": ("比甲", "比甲附"),  # n=14
    "女欧洲杯": ("女欧国杯",),  # n=14
    "联合会杯": ("洲际杯",),  # n=12
    "荷甲": ("荷甲", "荷甲附"),  # n=9
    "欧超杯": ("欧超杯", "超霸杯"),  # n=9+平名 2 链行（探测器 2026-11-22 补身份标签）
    "葡萄牙杯": ("葡杯",),  # n=8
    "东亚锦": ("东亚杯",),  # n=8
    "英甲": ("英甲", "英甲附"),  # n=5（附拆分同族收尾）
    # 词表批 2 新对（残池处置普查证据；源侧行数复核入注）
    "日乙": ("日职乙", "日职乙附"),  # n=4（源 21 行）
    "韩职": ("韩K联", "韩K联冠", "韩K联降"),  # 冠/降附 n=4+4（源 156/155）
    "澳杯": ("澳足总",),  # n=9（源 2793 行）
    "澳大利亚杯": ("澳足总",),  # n=3
    "英社区盾": ("英社盾",),  # n=5（源 11 行）
    "俄罗斯杯": ("俄杯",),  # n=4（源 1365 行）
    "英乙": ("英乙", "英乙附"),  # n=3
    "东南亚锦": ("东南锦",),  # n=3（源 162 行）
    "优胜者杯": ("南美超杯",),  # n=4（源 22 行）
    "国际赛": ("国际友谊", "FIFA系列赛"),  # n=3（源 33 行）
    "法乙": ("法乙", "法乙升", "法乙附"),  # n=2+2
    "德乙": ("德乙", "德乙降"),  # n=2
    # —— 杯赛词形差——
    "英联赛杯": ("英联杯",),
    "日联赛杯": ("日联杯",),
    "日天皇杯": ("日皇杯",),
    "意大利杯": ("意杯",),
    "西国王杯": ("西杯",),
    "葡联赛杯": ("葡联杯",),
    "法联赛杯": ("法联杯",),
    "苏联赛杯": ("苏联杯",),
    "英锦标赛": ("英锦赛",),
    "俱世界杯": ("世俱杯",),
    "金杯赛": ("美金杯",),
    "俱乐部杯": ("南球杯", "自由杯"),  # JC 归一售卖的洲际俱乐部杯两线
    "俱乐部赛": ("球会友谊",),
    # —— 国家队面（队名跨赛事重叠无判别力，映射=目录的洲际拆分标签并集；
    #     联赛门只做候选收窄，身份键仍是双名+日）——
    "世预赛": (
        "亚洲预选",
        "北美预选",
        "南美预选",
        "欧洲预选",
        "非洲预选",
        "大洋预选",
        "沙世亚预",
        "沙世欧预",
        "沙世非预",
    ),
    "欧预赛": ("欧洲预选",),
    "欧锦赛21": ("欧青U21", "欧青U21外"),
    "亚洲杯23": ("亚青U23", "亚洲杯U23"),
    "世界杯20": ("世青杯",),
}


def league_targets(league_jc: str) -> tuple[str, ...]:
    """JC 联赛名 → 目录标签元组（不在改名词表=直名精确匹配单元素）。"""
    return JC_LEAGUE_TO_CATALOG.get(league_jc, (league_jc,))


#: 赛事族关系：同一赛事的另一个名字/词形
FAMILY_VARIANT = "variant"
#: 赛事族关系：该项赛事官方定义内的分组/淘汰/附加阶段
FAMILY_STAGE = "stage"
#: 赛事族关系：跨级升降级附加赛（竞彩归上级联赛售卖，源T 按下级联赛的升级/保级
#: 赛登记；参赛=上级联赛倒数位对下级联赛附加赛胜者——「跨级附加赛按正式赛事
#: 归属和参赛级别核定」）
FAMILY_PLAYOFF = "promotion_playoff"
#: 赛事族关系：预选赛/附加赛阶段（源T 归在正赛标签下，竞彩单独售卖）
FAMILY_QUALIFIER = "qualifier"
FAMILY_RELATIONS: tuple[str, ...] = (
    FAMILY_VARIANT,
    FAMILY_STAGE,
    FAMILY_PLAYOFF,
    FAMILY_QUALIFIER,
)

#: 源T 日页 stage 列的联赛形态——登记表各标签在日页里登记成这个阶段（实测
#: 2026-11-30：全目录 1,721,245 行里只有 欧冠杯/欧罗巴杯 另有 main/qualifier）
_LEAGUE_STAGE: tuple[str, ...] = ("league",)


@dataclass(frozen=True)
class LeagueFamily:
    """
    赛事族登记表的一行：源T 日页赛事标签在竞彩联赛名所指赛事里的身份。

    ``relation`` 取 :data:`FAMILY_RELATIONS` 之一；``basis`` 是这一对的依据
    （赛制事实 + v8 目录只读普查的链数，普查 2026-11-30）；``stages`` 是该标签
    在源T 日页 stage 列的合法取值——对不上即阶段证据不成立。**登记表只收能对上
    且不产生歧义的对**：竞彩泛标签（杯赛/国际赛/俱乐部赛/Play-offs 1/2）不点名
    赛事、真跨赛事的对（英联赛杯↔英超）、女足对男足（瑞典女超↔瑞超）不入表。
    """

    relation: str
    basis: str
    stages: tuple[str, ...] = _LEAGUE_STAGE


def _family(relation: str, basis: str) -> LeagueFamily:
    return LeagueFamily(relation, basis)


#: 赛事族登记表：竞彩联赛名 → {源T 日页赛事标签: 身份}。跨标签链的独立赛事阶段
#: 证据（v10）：不在表里的对不落链。每对写依据；新增条目=新的证据判断，改表
#: 即触发重建（入增量指纹）。
JC_LEAGUE_FAMILIES: dict[str, dict[str, LeagueFamily]] = {
    # —— 同一赛事的另一个译名/词形 ——
    "韩国杯": {
        "韩足总": _family(
            FAMILY_VARIANT,
            "韩国足协杯（K 联赛球队的足协杯赛）的两个译名；v8 普查 46 链"
            + "（全北现代/蔚山现代/浦项制铁等 K 联赛球队的周中杯赛），比分全部相符",
        ),
    },
    "亚冠乙": {
        "亚冠联2": _family(
            FAMILY_VARIANT,
            "亚足联冠军联赛二级联赛（AFC Champions League Two）；亚足联比赛中心"
            + "实证 2025-11-26 杜尚别独立 0–4 利雅得胜利（D 组）同一对阵"
            + "（研究 external-reality-check）；v8 普查 21 链",
        ),
    },
    "女亚洲杯": {
        "女亚杯": _family(
            FAMILY_VARIANT,
            "亚足联女子亚洲杯（AFC Women's Asian Cup）；v8 普查 13 链，"
            + "参赛为各国女足国家队",
        ),
    },
    "女东亚锦": {
        "东亚女足": _family(
            FAMILY_VARIANT,
            "东亚足联 E-1 女足锦标赛；v8 普查 15 链（日本/中国/韩国/中国台北女足）",
        ),
    },
    "Concacaf Nations League": {
        "美洲联": _family(
            FAMILY_VARIANT,
            "中北美及加勒比海足联国家联赛（CONCACAF Nations League）；v8 普查 2 链",
        ),
    },
    "墨超": {
        "墨西联春附": _family(
            FAMILY_VARIANT,
            "墨西哥甲秋季联赛（Apertura）季后赛——JC 词表已把「墨西联附/秋/春」"
            + "归墨超，本对是带半季前缀的同一季后赛；v8 普查 3 链（2020-11 季后赛）",
        ),
    },
    "荷乙": {
        label: _family(
            FAMILY_VARIANT,
            "荷兰乙级联赛（Eerste Divisie）升级附加赛的第 N 期——JC 词表已登记"
            + "「荷乙附」，带期号的是同一附加赛；v8 普查 附1 3 链、附4 2 链"
            + "（均在赛季末五月）",
        )
        for label in ("荷乙附1", "荷乙附4")
    },
    # —— 该项赛事官方定义内的分组/淘汰/附加阶段 ——
    "英冠": {
        label: _family(
            FAMILY_STAGE,
            "英格兰足球联赛冠军联赛附加赛（EFL Championship play-offs，决赛在"
            + "温布利中立场）；源T 标签逐年漂移「英冠附/英冠升」是同一附加赛；"
            + "EFL 官方历年决赛记录 + 研究 1007206（2021 升级附加赛决赛 "
            + "布伦特福德 2–0 斯旺西）实证；v8 普查 附 18 链、升 26 链",
        )
        for label in ("英冠附", "英冠升")
    },
    "英甲": {
        "英甲升": _family(
            FAMILY_STAGE,
            "英格兰甲级联赛附加赛（EFL League One play-offs）；JC 词表已登记"
            + "「英甲附」；v8 普查 6 链（2020/2021 赛季末）",
        ),
    },
    "日乙": {
        "日职乙升": _family(
            FAMILY_STAGE,
            "日本 J2 联赛升级附加赛（J2 自身的淘汰阶段）；v8 普查 4 链"
            + "（2022/2024/2025 赛季末）",
        ),
    },
    "芬超": {
        label: _family(
            FAMILY_STAGE,
            "芬兰超级联赛（Veikkausliiga）常规赛后的争冠组/保级组附加轮，"
            + "属同一赛事的分组阶段；v8 普查 冠 31 链、降 2 链（2025 年 9 月起）",
        )
        for label in ("芬超冠", "芬超降")
    },
    "日职": {
        "日职联附": _family(
            FAMILY_STAGE,
            "源T 归在 J1 名下的附加赛（2016 年 J1 锦标赛、年末 J1 参入附加赛）；"
            + "v8 普查 3 链（2016-11/12 川崎前锋/鹿岛鹿角/浦和红钻）",
        ),
        "日职联东": _family(
            FAMILY_STAGE,
            "J1 联赛 2026–27 赛季起的东西两分区赛（東/西），属同一赛事的分组阶段；"
            + "v8 普查 3 链（2026-05-23，柏太阳神/千叶市原 在東）",
        ),
        "日职联西": _family(
            FAMILY_STAGE,
            "J1 联赛 2026–27 赛季起的东西两分区赛（東/西），属同一赛事的分组阶段；"
            + "v8 普查 3 链（2026-05-23，京都不死鸟/长崎航海 在西）",
        ),
    },
    "澳超": {
        "澳超附": _family(
            FAMILY_STAGE,
            "澳大利亚 A 联赛总决赛系列（淘汰阶段）；v8 普查 4 链（2025/2026 赛季末）",
        ),
    },
    "美职": {
        label: _family(
            FAMILY_STAGE,
            "2020 赛季美职联复赛分组赛（七月，A–F 六个小组，小组赛计入常规赛），"
            + "同一赛事的分组阶段；v8 普查 16 链（2020-07-17 至 07-24）",
        )
        for label in ("美职业A", "美职业B", "美职业C", "美职业D", "美职业E", "美职业F")
    },
    # —— 跨级升降级附加赛（竞彩归上级联赛售卖；源T 按下级联赛登记） ——
    "德甲": {
        label: _family(
            FAMILY_PLAYOFF,
            "德国甲乙级联赛间的升降级附加赛（Relegation：德甲第 16 对德乙第 3）；"
            + "参赛 2021 科隆—基尔、2022/2023 汉堡—柏林赫塔/斯图加特、2016 "
            + "法兰克福—纽伦堡（标签 德乙附）；v8 普查 升 18 链、附 2 链",
        )
        for label in ("德乙升", "德乙附")
    },
    "法甲": {
        label: _family(
            FAMILY_PLAYOFF,
            "法国甲乙级联赛间的升降级附加赛（法甲倒数位对法乙附加赛胜者）；"
            + "参赛 2021 图卢兹—南特、2022 欧塞尔—圣埃蒂安、2024 圣埃蒂安—梅斯"
            + "（标签 法乙附）；v8 普查 升 13 链、附 7 链",
        )
        for label in ("法乙升", "法乙附")
    },
    "葡超": {
        label: _family(
            FAMILY_PLAYOFF,
            "葡萄牙超级联赛与甲级联赛间的升降级附加赛；参赛 2023 阿马多拉—"
            + "马里迪莫（标签 葡甲附）、2024 波尔蒂芒尼斯—阿维斯SAD、2025 "
            + "阿维斯SAD—维兹拉；v8 普查 升 6 链、附 2 链",
        )
        for label in ("葡甲升", "葡甲附")
    },
    "瑞超": {
        label: _family(
            FAMILY_PLAYOFF,
            "瑞典超级联赛与超级甲级联赛（Superettan）间的升降级附加赛；"
            + "v8 普查 升 5 链、附 8 链（赛季末 11–12 月）",
        )
        for label in ("瑞典甲升", "瑞典甲附")
    },
    "苏超": {
        label: _family(
            FAMILY_PLAYOFF,
            "苏格兰超级联赛与冠军联赛间的升降级附加赛（决赛两回合）；源T 逐年"
            + "登记成「苏冠附」或直接用下级联赛名「苏冠」；参赛 2016 福尔柯克—"
            + "基尔马诺克、2017 邓迪联—汉密尔顿、2018 利文斯顿—帕尔蒂克；"
            + "v8 普查 苏冠 2 链、苏冠附 4 链",
        )
        for label in ("苏冠", "苏冠附")
    },
    "挪超": {
        "挪甲": _family(
            FAMILY_PLAYOFF,
            "挪威超级联赛与甲级联赛间的升降级附加赛，源T 这几年直接用下级联赛名"
            + "登记；参赛 2017 松达尔—兰赫姆、2019 斯达—利勒斯特罗姆；v8 普查 4 链",
        ),
        "挪甲附": _family(
            FAMILY_PLAYOFF,
            "挪威超级联赛与甲级联赛间的升降级附加赛（附=下级联赛的附加赛）；"
            + "v8 普查 8 链（赛季末 11–12 月）",
        ),
        "挪超保": _family(
            FAMILY_PLAYOFF,
            "挪威超级联赛保级附加赛（上级联赛倒数位对甲级联赛附加赛胜者）；"
            + "参赛 2025 布莱尼—奥勒松；v8 普查 2 链",
        ),
    },
    "俄超": {
        "俄超附": _family(
            FAMILY_PLAYOFF,
            "俄罗斯超级联赛升降级附加赛，源T 归在上级联赛名下的附加阶段；"
            + "参赛 2016 库班—托木斯克、2017 叶尼塞—图拉兵工厂；v8 普查 4 链",
        ),
    },
    "法乙": {
        label: _family(
            FAMILY_PLAYOFF,
            "法国乙级联赛与全国联赛（Championnat National）间的升降级附加赛；"
            + "参赛 2018 格勒诺布尔—布尔格、2019 勒芒—阿雅克肖GFCO（标签 法丙升）、"
            + "2022 维利法兰—奎维利鲁昂（标签 法丙附）；v8 普查 升 6 链、附 2 链",
        )
        for label in ("法丙升", "法丙附")
    },
    "韩职": {
        label: _family(
            FAMILY_PLAYOFF,
            "K 联赛 1 与 K 联赛 2 间的升降级附加赛（JC 词表已登记「韩K联冠/降」）；"
            + "参赛 2024 大邱FC—忠南牙山、2025 水原三星—济州SK；"
            + "v8 普查 升 4 链、附 3 链",
        )
        for label in ("韩K联升", "韩K联附")
    },
    "智利甲级联赛附加赛": {
        "智利乙附": _family(
            FAMILY_PLAYOFF,
            "智利乙级联赛（Primera B）升级附加赛决赛（升入甲级）——竞彩标签点名"
            + "甲级联赛的附加赛；参赛 2017 拉卡莱拉联合—圣地亚哥漫步者（两回合）；"
            + "v8 普查 2 链",
        ),
    },
    # —— 预选赛/附加赛阶段（源T 归在正赛标签下） ——
    "欧预赛": {
        "欧洲杯": _family(
            FAMILY_QUALIFIER,
            "欧洲足球锦标赛（UEFA European Championship）的预选赛阶段——源T 把"
            + "预选赛与正赛登记在同一标签「欧洲杯」下；v8 普查 328 链（含研究实证 "
            + "1021301 比利时—瑞典：半场中止按 1–1 计、竞彩判无效）",
        ),
    },
    "亚预赛": {
        "亚洲杯": _family(
            FAMILY_QUALIFIER,
            "亚足联亚洲杯（AFC Asian Cup）的预选赛阶段，源T 归在正赛标签下；"
            + "v8 普查 11 链",
        ),
    },
    "世预赛": {
        "世界杯附": _family(
            FAMILY_QUALIFIER,
            "世界杯预选赛的附加赛阶段（洲际/跨洲附加赛）；参赛 2017 "
            + "洪都拉斯—澳大利亚、新西兰—秘鲁，2022 澳大利亚—秘鲁、"
            + "哥斯达黎加—新西兰，2026 三月；v8 普查 10 链",
        ),
    },
}


def strict_flag(
    tier: str | None,
    score_check: str | None,
    *,
    league_free: bool = False,
    alias_matched: bool = False,
    reversed_neutral: bool = False,
    family_probe: bool = False,
    league_family_ok: bool = False,
) -> int:
    """研究目录 strict 资格判定（公开读口供 dispositions 只读重放）。"""
    return _strict_flag(
        tier,
        score_check,
        league_free=league_free,
        alias_matched=alias_matched,
        reversed_neutral=reversed_neutral,
        family_probe=family_probe,
        league_family_ok=league_family_ok,
    )


def league_family(league_jc: str, league_srct: str) -> LeagueFamily | None:
    """登记表查表：源T 标签在竞彩联赛所指赛事里的身份；未登记=None。"""
    return JC_LEAGUE_FAMILIES.get(league_jc, {}).get(league_srct)


def cross_label_verified(league_jc: str, target: UniverseMatch) -> tuple[bool, str]:
    """
    跨标签链的独立赛事阶段证据核对 → ``(通过, 依据)``。

    依据是 ``same_label``（归一后同标签，本就不需要登记表）、登记表里的关系名
    （:data:`FAMILY_RELATIONS` 之一），或不通过的原因：``unregistered``（对不在
    登记表）/ ``stage_mismatch``（在表，但源T 行的 stage 列与登记阶段不符）。
    证据只取两侧赛事自己的标签与登记表，不取这条链导入的赔率/别名/比分。
    """
    if same_competition_label(league_jc, target.league):
        return True, "same_label"
    family = league_family(league_jc, target.league)
    if family is None:
        return False, "unregistered"
    if (target.stage or "") not in family.stages:
        return False, "stage_mismatch"
    return True, family.relation


#: 窗口键上界（天）：变价末日 → 开球日最大位移（真树实测位移>2 天的
#: 改期场存在、>7 天零例；宽窗由「窗内唯一」门兜底歧义）
WINDOW_MAX_DRIFT_DAYS = 7

#: 最后变价日提取的玩法清单（bronze oddsHistory 五玩法全量；银面只物化
#: 前三——日期信号取全量面）
_PLAYTYPE_LISTS = ("hadList", "hhadList", "ttgList", "crsList", "hafuList")

STATUS_LINKED = "linked"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_MISS = "miss"

CAUSE_AMBIGUOUS = "ambiguous_candidates"
CAUSE_LEAGUE_ABSENT = "league_absent"
CAUSE_LEAGUE_DAY_EMPTY = "league_day_empty"
CAUSE_NAME_UNRESOLVED = "name_unresolved"
#: league_free 兜底被开球纪元门拦下（status=ambiguous，候选在 meta.candidates）
CAUSE_LEAGUE_FREE_EPOCH_CONFLICT = "league_free_epoch_conflict"
#: 跨标签链未获独立赛事阶段证据（v10：对不在登记表或 stage 不符；status=
#: ambiguous，候选与证据在 meta.candidates / meta.cross_label）
CAUSE_CROSS_LABEL_UNVERIFIED = "cross_label_unverified"

#: league_free 兜底的开球纪元门（天）：候选开球日 − 末次变价日超过它就不落链。
#: 依据=真树 2026-11-29 只读普查：499 条兜底链里 495 条 drift∈{0,1}（0 天 156、
#: 1 天 339——北京凌晨开球的场停售在前一晚），另 4 条 drift∈{2,3,4} 待核；
#: 已证错链 104510（英联赛杯场挂到 4 天后的英超场，两场同比分 0:3）落在界外。
#: 跨赛事兜底缺联赛腿，正常的「停售日→开球日」关系是它仅剩的时间佐证
LEAGUE_FREE_MAX_DRIFT_DAYS = 1

#: 反向探针认的最大位移（天）：与兜底同一口径——探针缺的是「同向」这条腿，
#: 只信正常停售→开球纪元内的互倒行。窗拍里更远的互倒行（两回合制淘汰赛的
#: 次回合：同对阵、主客互换、一周内）在首回合缺页时会被误当本场，此界把它
#: 挡在探针外（落到原有 miss/兜底分支）
REVERSED_PROBE_MAX_DRIFT_DAYS = LEAGUE_FREE_MAX_DRIFT_DAYS

#: meta 键：反向探针落的链（JC 主客与源T 互倒 + 联赛门佐证）
META_REVERSED_NEUTRAL = "reversed_neutral"
#: meta 键：阶段族探针落的链（按登记表对上的阶段/变体标签行；值恒 True）
META_STAGE_FAMILY = "stage_family"
#: meta 键：登记表内的跨标签链的赛事族关系（FAMILY_RELATIONS 之一）
META_LEAGUE_FAMILY = "league_family"

#: 降级原因（报告 ``degraded`` 的取值）：调用方与测试引用常量，不抄字面量。
#: 三道护栏都是「输入读空 ∧ 旧面非空」；桥缺席那一道与运行面同步、核验同一措辞
#: （``mapping.BRIDGE_UNAVAILABLE``）。
DEGRADED_BRONZE_MISSING = "bronze missing (anchor empty) with existing face"
DEGRADED_JC_FACE_EMPTY = "jc face empty with existing face"
DEGRADED_UNIVERSE_EMPTY = "universe empty with existing face"

METHOD_NAME_DAY = "name_day"
METHOD_NAME_WINDOW = "name_window"
METHOD_DERIVE_HOME = "derive_home_exact"
METHOD_DERIVE_AWAY = "derive_away_exact"
METHOD_VARIANT_DAY = "variant_day"
METHOD_VARIANT_WINDOW = "variant_window"

_TIER_BY_METHOD: dict[str, str] = {
    METHOD_NAME_DAY: "tier1",
    METHOD_NAME_WINDOW: "tier2",
    METHOD_DERIVE_HOME: "tier3",
    METHOD_DERIVE_AWAY: "tier3",
    METHOD_VARIANT_DAY: "tier4",
    METHOD_VARIANT_WINDOW: "tier4",
}

_TIER_ORDER = ("tier1", "tier2", "tier3", "tier4")

#: 跨年赛季分界月（Jul→Jun；欧洲轴口径，夏令联赛源T 同用跨年标签）
_SEASON_START_MONTH = 7


def season_of(day: str) -> str:
    """北京日 → 跨年赛季码（Jul→Jun；与源T season 标签同形）。"""
    year, month = int(day[:4]), int(day[5:7])
    start = year if month >= _SEASON_START_MONTH else year - 1
    return f"{start}-{(start + 1) % 100:02d}"


@dataclass(frozen=True)
class UniverseMatch:
    """fixture_universe 映射投影行（桥的地基行）。"""

    sid: str
    league: str
    home: str
    away: str
    season: str
    kickoff_day: str | None  # 北京 naive 墙钟日（ISO）；缺行不参与桥
    home_goals: int | None
    away_goals: int | None
    #: 完整开球时刻（北京 naive ISO）——匹配只用日，但同日改时刻须触发
    #: 重核，故入增量指纹（续修批 2）
    kickoff_at: str | None = None
    #: 源T 日页 stage 列（league/main/qualifier；v1 桥与开球缺行为 None）——
    #: 跨标签链的阶段证据之一
    stage: str | None = None


@dataclass(frozen=True)
class JcMatch:
    """bronze jc/sp_history latest-per-matchId 身份投影行。"""

    match_id: str
    league_jc: str
    league_targets: tuple[str, ...]  # 源T 侧联赛标签集（v1 单元素=scope 名）
    home: str
    away: str
    home_team_id: int
    away_team_id: int
    last_change: str  # 五玩法变价末日（北京日 ISO）
    season: str
    score: str | None  # sectionsNo999（report-only 审计）
    is_cancel: int
    settled: bool = False  # matchResultList 有开奖组合=终态佐证（批 2）
    #: "uniform"=JC 归档无开奖组合、以 uniform 官方完场比分替代归档截面
    #: 做对账基准（票 16）；None=JC payload 自证（含无证=unsettled）
    settle_evidence: str | None = None


class UniverseIndex:
    """
    universe 内存索引（确定性键解析；v2 全目录=百万行级）。

    两层结构（v2）：**全量层**（by_sid + by_pair_day）吃整个 day_catalog
    ——league_free 兜底的唯一性判定若只见词表内联赛，友谊赛同名行会拆台
    而不自知（同名跨联赛反例）；**词表层**（联赛键/词典）只装 JC 联赛
    词表命中的行——derive 锚与挂因上下文本来就按联赛门走。v1 单流构建
    两层同源（fixture_universe 本身即 scope 面）。
    """

    def __init__(self) -> None:
        self.by_sid: dict[str, UniverseMatch] = {}
        self.by_pair_day: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day_home: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day_away: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day: dict[tuple[str, str], set[str]] = {}
        self.leagues_present: set[str] = set()
        # (联赛, 赛季) 名词典——derive 门用**当季**口径：同季同名撞车是
        # 德比/双赛周的真危险；跨季名复用是改名收获的合法场景（源T 改名
        # 后 JC 旧名在别季存在不该拦），联赛级全季词典会过度拦截
        self.league_season_names: dict[tuple[str, str], set[str]] = {}
        # 手动名变体（v10）：JC 名→源T 名集合——pair_hits 别名展开用；
        # 空表零行为变化。来源=jc_srct_manual_variants（LLM 判读高置信
        # 名对的持久供给，ADR-0013 别名属主写入）
        self.aliases: dict[str, set[str]] = {}
        # 中立场行的去标记键 (plain_home, plain_away, day) → sid（v9）：名字带
        # 「(中)」的行另登记一把。**只供反向探针读**（pair_hits_reversed）——
        # 前向 pair_hits / pair_hits_exact 不看这里，既有前向查找语义不变
        self.by_neutral_pair_day: dict[tuple[str, str, str], list[str]] = {}

    @classmethod
    def build(cls, rows: Iterator[UniverseMatch]) -> UniverseIndex:
        """单流构建（v1：全量层=词表层同源）。"""
        index = cls()
        index.absorb_full(rows)
        index.absorb_scoped(index.by_sid.values())
        return index

    @classmethod
    def build_split(
        cls,
        full_rows: Iterator[UniverseMatch],
        scoped_rows: Iterator[UniverseMatch],
    ) -> UniverseIndex:
        """v2 双流构建：full=全目录（pair 键+sid 面值），scoped=词表内联赛键。"""
        index = cls()
        index.absorb_full(full_rows)
        index.absorb_scoped(scoped_rows)
        return index

    def absorb_full(self, rows: Iterator[UniverseMatch]) -> None:
        """
        全量层：sid 面值 + (主,客,日) pair 键（重复 sid 首行胜出）。

        v9：主或客名带「(中)」的行另登记去标记键（原键保留）。
        """
        for row in rows:
            self.by_sid.setdefault(row.sid, row)
            if row.kickoff_day is None:
                continue  # 开球缺行不参与键（历史浅层场）
            self.by_pair_day.setdefault(
                (row.home, row.away, row.kickoff_day), []
            ).append(row.sid)
            if row.home.endswith(ZH_NAME_MARKER_SUFFIX) or row.away.endswith(
                ZH_NAME_MARKER_SUFFIX
            ):
                self.by_neutral_pair_day.setdefault(
                    (
                        canonical_zh_name(row.home),
                        canonical_zh_name(row.away),
                        row.kickoff_day,
                    ),
                    [],
                ).append(row.sid)

    def absorb_scoped(self, rows: Iterable[UniverseMatch]) -> None:
        """词表层：联赛门键 + 当季名词典（derive/挂因专用）。"""
        for row in rows:
            self.leagues_present.add(row.league)
            if row.kickoff_day is None:
                continue
            self.by_lg_day_home.setdefault(
                (row.league, row.kickoff_day, row.home), []
            ).append(row.sid)
            self.by_lg_day_away.setdefault(
                (row.league, row.kickoff_day, row.away), []
            ).append(row.sid)
            self.by_lg_day.setdefault((row.league, row.kickoff_day), set()).add(row.sid)
            names = self.league_season_names.setdefault((row.league, row.season), set())
            names.add(row.home)
            names.add(row.away)

    def pair_hits(self, home: str, away: str, days: tuple[str, ...]) -> list[str]:
        """
        (主,客) 对在给定日集内的全部 sid（跨日聚合，调用方裁唯一性）。

        手动变体（v10）：JC 名先经别名展开（原名+sorted 别名），一名多
        译时全积聚合——唯一性/歧义判定仍在调用方，确定性由 sorted 保序。
        """
        homes = (home, *sorted(self.aliases.get(home, ())))
        aways = (away, *sorted(self.aliases.get(away, ())))
        return [
            sid
            for h in homes
            for a in aways
            for day in days
            for sid in self.by_pair_day.get((h, a, day), [])
        ]

    def pair_hits_exact(self, home: str, away: str, days: tuple[str, ...]) -> list[str]:
        """原名精确对命中（不展开别名）——alias 腿佐证判定用（F3/F4）。"""
        return [
            sid for day in days for sid in self.by_pair_day.get((home, away, day), [])
        ]

    def pair_hits_reversed(
        self, home: str, away: str, days: tuple[str, ...]
    ) -> list[str]:
        """
        (主,客) 对**互倒**后在日集内的全部 sid：查 (客, 主, 日)（v9）。

        命中两处：登记成主客互倒的普通行（原键即 (客,主,日)）与中立场行
        （「主队(中)」）的去标记键。别名展开与 :meth:`pair_hits` 同构
        （客名组配主位、主名组配客位），sid 去重保序。**只读不裁决**——
        联赛门与唯一性由调用方（反向探针）把关。
        """
        homes = (away, *sorted(self.aliases.get(away, ())))
        aways = (home, *sorted(self.aliases.get(home, ())))
        seen: set[str] = set()
        out: list[str] = []
        for h in homes:
            for a in aways:
                for day in days:
                    key = (h, a, day)
                    for bucket in (
                        self.by_pair_day.get(key, ()),
                        self.by_neutral_pair_day.get(key, ()),
                    ):
                        for sid in bucket:
                            if sid not in seen:
                                seen.add(sid)
                                out.append(sid)
        return out

    def pair_hits_neutral(
        self, home: str, away: str, days: tuple[str, ...]
    ) -> list[str]:
        """
        (主,客) 对**同向**在带「(中)」场地标记的行里的命中（v10 阶段族探针用）。

        只读 ``by_neutral_pair_day``：源T 把中立场场登记成「主队(中)」时前向
        名字键落空，同向其实对得上（杯赛决赛/附加赛决赛的常态）。别名展开与
        :meth:`pair_hits` 同构。**只读不裁决**——登记表与唯一性由调用方把关。
        """
        homes = (home, *sorted(self.aliases.get(home, ())))
        aways = (away, *sorted(self.aliases.get(away, ())))
        return [
            sid
            for h in homes
            for a in aways
            for day in days
            for sid in self.by_neutral_pair_day.get((h, a, day), [])
        ]

    def anchor_hits(
        self, league: str, days: tuple[str, ...], *, home: str, away: str
    ) -> tuple[list[str], list[str]]:
        """单侧全名精确锚：联赛×日集×主名 / ×客名 的 sid 清单。"""
        home_hits = [
            sid
            for day in days
            for sid in self.by_lg_day_home.get((league, day, home), [])
        ]
        away_hits = [
            sid
            for day in days
            for sid in self.by_lg_day_away.get((league, day, away), [])
        ]
        return home_hits, away_hits

    def league_window_sids(self, league: str, days: tuple[str, ...]) -> list[str]:
        """联赛×日集内全部 sid（name_unresolved 挂因的窗内候选上下文）。"""
        out: set[str] = set()
        for day in days:
            out.update(self.by_lg_day.get((league, day), ()))
        return sorted(out)


def load_universe(duck_con: DuckCon) -> Iterator[UniverseMatch]:
    """fixture_universe → 桥投影行（kickoff=北京 naive 墙钟）。"""
    rows = duck_con.execute(
        """
        SELECT sid, league, kickoff, home, away, season, home_goals, away_goals
        FROM fixture_universe
        """
    ).fetchall()
    for sid, league, kickoff, home, away, season, hg, ag in rows:
        yield UniverseMatch(
            sid=str(sid),
            league=str(league),
            home=str(home),
            away=str(away),
            season=str(season),
            kickoff_day=kickoff.date().isoformat() if kickoff is not None else None,
            kickoff_at=kickoff.isoformat() if kickoff is not None else None,
            home_goals=None if hg is None else int(hg),
            away_goals=None if ag is None else int(ag),
        )


def _window_days(last_change: str) -> tuple[str, ...]:
    """[last, last+N] 北京日集（窗口方向：停售≤开球，真树零反向例）。"""
    start = date.fromisoformat(last_change)
    return tuple(
        (start + timedelta(days=offset)).isoformat()
        for offset in range(WINDOW_MAX_DRIFT_DAYS + 1)
    )


def _drift_days(match: JcMatch, target: UniverseMatch) -> int | None:
    """开球日 − 末次变价日（天；源T 行无开球日=None——进不了名字键，防御）。"""
    if target.kickoff_day is None:
        return None
    return (
        date.fromisoformat(target.kickoff_day) - date.fromisoformat(match.last_change)
    ).days


def _epoch_conflict(match: JcMatch, target: UniverseMatch) -> bool:
    """
    兜底候选的开球纪元与竞彩末次变价对不上。

    两条判据：停售→开球漂移超 ``LEAGUE_FREE_MAX_DRIFT_DAYS`` 天；或跨赛季
    （竞彩末次变价所在季 ≠ 源T 开球所在季——赛季中段的改期不会这样，只有
    恰好压在季界上的错场才会）。
    """
    drift = _drift_days(match, target)
    if drift is not None and drift > LEAGUE_FREE_MAX_DRIFT_DAYS:
        return True
    # 赛季按同一把尺子量两边：源T 行的季轴是 silver.season_of 的 8 月界
    # （本模块 season_of 是 7 月界的目录码，不能混用）
    jc_season = silver.season_of_kickoff_or_day(None, match.last_change)
    return jc_season != target.season


def _as_dict(value: object) -> dict[str, object]:
    """Bronze 嵌套值窄化（非 dict 视为空——防御坏行，jc ingest 同则）。"""
    if isinstance(value, dict):
        return cast("dict[str, object]", value)
    return {}


def _get_str(holder: dict[str, object], key: str) -> str:
    """嵌套字段 → str（None/缺省 → 空串）。"""
    value = holder.get(key)
    return value if isinstance(value, str) else ""


def _last_change_date(odds_history: dict[str, object]) -> str | None:
    """五玩法变价末日（updateDate）；全空（无竞彩数据面）返回 None。"""
    dates: list[str] = []
    for playtype in _PLAYTYPE_LISTS:
        rows = odds_history.get(playtype)
        if not isinstance(rows, list):
            continue
        for item in cast("list[object]", rows):
            row = _as_dict(item)
            day = row.get("updateDate")
            if isinstance(day, str) and day:
                dates.append(day)
    return max(dates) if dates else None


@dataclass(frozen=True)
class JcFaceLoad:
    """一次 bronze jc 身份面装载的结果（jc_rows 报告口径）。"""

    face: list[JcMatch]
    bronze_sids: int  # latest-per-matchId 去重后的场数
    out_of_scope: int  # CorpusScope 外联赛（不进桥面）
    skipped: int  # 无 oddsHistory/无变价日/缺队 id 的跳过行


def load_jc_face(store: CorpusStore) -> JcFaceLoad:
    """
    Bronze jc/sp_history → scope 内身份投影行（latest-per-matchId）。

    latest 规则=文件后行胜出（append-only，jc_silver 同则）。走
    ``iter_bronze_lines`` 流式而非 ``read_bronze``——bronze 追加是逐行
    member（append_bronze 每批起 gzip member，真树实测 74K member），
    ``gzip.decompress`` 全缓冲多 member 路径在 py3.13 下近平方慢
    （真树实测 >6 分钟 vs 流式 3 秒），流式且内存有界。
    """
    return _load_jc_rows(store, scoped=True)


def load_jc_catalog_face(
    store: CorpusStore,
    uniform_finals: Mapping[int, tuple[int, int]] | None = None,
) -> JcFaceLoad:
    """
    Bronze jc/sp_history → 全联赛身份投影行（v2：不做 scope 过滤）。

    联赛标签经 ``league_targets`` 折（改名词表+直名原样）；JC 全部
    售卖联赛进面（spec §一「轻量身份覆盖所有官方销售赛事」）。
    ``uniform_finals``：官方彩果流完场比分（match_id → 主客比分），
    仅补 JC 归档无开奖组合的场（票 16 第二结算佐证源）。
    """
    return _load_jc_rows(store, scoped=False, uniform_finals=uniform_finals)


def jc_result_published(payload: Mapping[str, object]) -> bool:
    """
    JC 末版响应是否带开奖组合（批 2 终态佐证谓词）。

    ``matchResultList`` 任一玩法条目有 ``combination`` = 官方结算已发布；
    空列表 = 未开奖——此时 ``sectionsNo999`` 的数字比分是**赛中动态截面**
    （收口拍开球后 30 分钟抓取的响应形态），不得当终场。无效场次/取消的
    终态走 sectionsNo999 状态串（无数字比分），不经本谓词。
    """
    results = payload.get("matchResultList")
    if not isinstance(results, list):
        return False
    for entry in cast("list[dict[str, Any]]", results):
        if entry.get("combination"):
            return True
    return False


def _uniform_settle_override(
    match_id: str,
    payload_score: str | None,
    payload_settled: bool,
    uniform_finals: Mapping[int, tuple[int, int]] | None,
) -> tuple[str | None, bool, str | None]:
    """
    票 16：JC 归档无开奖组合时的官方完场证替代（比分/佐证/落痕）。

    归档末版早于开奖发布（无组合佐证）但官方彩果流已完场——用 uniform
    比分替代归档截面（截面对源侧终场会假 mismatch，170 早收口同构）；
    payload 自证优先，uniform 同场分歧不扰动。
    """
    # isdigit Unicode 超集（'²' 可过）会炸 int()——isascii 同闸
    # （evaluation/weekly_agent.py 同款先例，correctness F2）
    if (
        payload_settled
        or uniform_finals is None
        or not (match_id.isascii() and match_id.isdigit())
    ):
        return payload_score, payload_settled, None
    final = uniform_finals.get(int(match_id))
    if final is None:
        return payload_score, payload_settled, None
    return f"{final[0]}:{final[1]}", True, "uniform"


def _face_eligible(odds: dict[str, Any]) -> tuple[str, int, int] | None:
    """
    面构建器的入面判据：可入面=(末次变价日, 主队 ID, 客队 ID)，否则 None（跳过）。

    跳过=无 oddsHistory / 无带日期的玩法行 / 无球队 ID。日账的处置差额须用
    **同一条判据**：面构建器跳过、日账不豁免的 ID 会永远落在「面里缺」里，
    日门恒红。
    """
    if not odds or _last_change_date(odds) is None:
        return None
    home_id = odds.get("homeTeamId")
    away_id = odds.get("awayTeamId")
    if not isinstance(home_id, int) or not isinstance(away_id, int):
        return None
    return str(_last_change_date(odds)), home_id, away_id


def _load_jc_rows(
    store: CorpusStore,
    *,
    scoped: bool,
    uniform_finals: Mapping[int, tuple[int, int]] | None = None,
) -> JcFaceLoad:
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        parsed: object = json.loads(line)
        if isinstance(parsed, dict):
            row = cast("dict[str, object]", parsed)
            sid = _get_str(row, "sid")
            if sid:
                latest[sid] = row  # 后行胜出
    face: list[JcMatch] = []
    out_of_scope = 0
    skipped = 0
    for match_id in sorted(latest):
        payload = _as_dict(latest[match_id].get("payload"))
        odds = _as_dict(payload.get("oddsHistory"))
        if not odds:
            skipped += 1
            continue
        league_jc = _get_str(odds, "leagueAbbName")
        if scoped:
            targets: tuple[str, ...] | None = (
                (JC_LEAGUE_TO_SCOPE[league_jc],)
                if league_jc in JC_LEAGUE_TO_SCOPE
                else None
            )
            if targets is None:
                out_of_scope += 1
                continue
        else:
            targets = league_targets(league_jc)
        eligible = _face_eligible(odds)
        if eligible is None:  # 无带日期的玩法行 / 无球队 ID
            skipped += 1
            continue
        last, home_id, away_id = eligible
        cancel = payload.get("isCancel")
        score, settled, settle_evidence = _uniform_settle_override(
            match_id,
            _get_str(payload, "sectionsNo999").strip() or None,
            jc_result_published(payload),
            uniform_finals,
        )
        face.append(
            JcMatch(
                match_id=match_id,
                league_jc=league_jc,
                league_targets=targets,
                home=_get_str(odds, "homeTeamAllName"),
                away=_get_str(odds, "awayTeamAllName"),
                home_team_id=home_id,
                away_team_id=away_id,
                last_change=last,
                season=season_of(last),
                score=score,
                is_cancel=cancel if isinstance(cancel, int) else 0,
                settled=settled,
                settle_evidence=settle_evidence,
            )
        )
    return JcFaceLoad(
        face=face, bronze_sids=len(latest), out_of_scope=out_of_scope, skipped=skipped
    )


@dataclass
class LinkOutcome:
    """单场解析结果（linked 带方法；ambiguous 带候选；miss 带挂因）。"""

    status: str
    sid: str | None = None
    method: str | None = None
    candidates: tuple[str, ...] = ()
    cause: str | None = None
    context: tuple[str, ...] = ()
    meta_extra: dict[str, Any] = field(default_factory=dict)
    #: 链由反向探针落下（主客互倒）——不进别名收获，strict 须结算比分佐证
    reversed: bool = False
    #: 链由阶段族探针落下（按登记表对上的阶段/变体标签行）——同上不收获别名，
    #: strict 须结算比分佐证
    probed: bool = False


class _Resolver:
    """四步键解析器（序无关：pass1 → derive → 收获快照 → variant 回放）。"""

    def __init__(
        self,
        index: UniverseIndex,
        jc_lexicon: dict[tuple[str, str], set[str]],
        families: Mapping[str, Mapping[str, LeagueFamily]] | None = None,
    ) -> None:
        self._index = index
        self._jc_lexicon = jc_lexicon  # (源T 联赛, 赛季) → JC 当季名词典（derive 门）
        # 赛事族登记表（v10 阶段族探针）；None=不装探针（v1 桥冻结，只走原分支）
        self._families: Mapping[str, Mapping[str, LeagueFamily]] = families or {}
        self._harvest: dict[int, dict[str, set[str]]] = {}
        self._harvest_via: dict[tuple[int, str, str], set[str]] = {}

    # -- harvest -----------------------------------------------------------

    def note_link(self, match: JcMatch, sid: str, method: str) -> None:
        """链接收获变体对（JC teamId 锚定；供回放与词典件）。"""
        target = self._index.by_sid.get(sid)
        if target is None:
            return
        for team_id, jc_name, srct_name in (
            (match.home_team_id, match.home, target.home),
            (match.away_team_id, match.away, target.away),
        ):
            bucket = self._harvest.setdefault(team_id, {}).setdefault(jc_name, set())
            bucket.add(srct_name)
            self._harvest_via.setdefault((team_id, jc_name, srct_name), set()).add(
                method
            )

    def variants_snapshot(self) -> dict[int, dict[str, set[str]]]:
        """回放用收获快照（derive 后冻结——回放链接不反哺，序无关）。"""
        return {
            team_id: {name: set(names) for name, names in by_name.items()}
            for team_id, by_name in self._harvest.items()
        }

    def variants_rows(self) -> list[tuple[int, str, str, str]]:
        """词典件行（jc 名≠源T 名才入档；确定性排序）。"""
        return sorted(
            (team_id, jc_name, srct_name, ",".join(sorted(methods)))
            for (team_id, jc_name, srct_name), methods in self._harvest_via.items()
            if jc_name != srct_name
        )

    # -- 四步键 ------------------------------------------------------------

    def resolve(self, match: JcMatch) -> LinkOutcome:
        """
        ①② 名字键（日优先、窗内位移；联赛门定向、全域唯一兜底）。

        correctness F3/F4（v10 别名腿）：league_free 兜底只认**原名精确对**
        命中——别名唯一命中但联赛门不佐证时同名跨俱乐部会过并（独立=竞技
        族实测），落候选不落链；别名腿命中的链 meta 留 ``alias_matched``
        旗，strict 门须结算比分佐证（story 7：别名不得自证入严格消费）。

        v9：前向不恰为联赛门内唯一（含零命中）时先过**反向探针**
        （:meth:`_probe_reversed`），探针无唯一命中才走兜底/歧义分支；
        兜底另过开球纪元门（``LEAGUE_FREE_MAX_DRIFT_DAYS``）。

        v10：前向零命中时反向探针之后过**阶段族探针**（:meth:`_probe_family`）。
        """
        index = self._index
        day = (match.last_change,)
        for days, method in (
            (day, METHOD_NAME_DAY),
            (_window_days(match.last_change), METHOD_NAME_WINDOW),
        ):
            hits = index.pair_hits(match.home, match.away, days)
            if not hits:
                # 前向零命中也过探针：中立场行的前向名字键落空是常态
                probe = self._probe_reversed(match, days, method)
                if probe is not None:
                    return probe
                family = self._probe_family(match, days, method)
                if family is not None:
                    return family
                continue
            exact_hits = set(index.pair_hits_exact(match.home, match.away, days))
            scoped = [
                sid for sid in hits if index.by_sid[sid].league in match.league_targets
            ]
            if len(scoped) == 1:
                extra = {} if scoped[0] in exact_hits else {"alias_matched": True}
                return LinkOutcome(
                    STATUS_LINKED, sid=scoped[0], method=method, meta_extra=extra
                )
            return self._unscoped(match, days, method, hits, exact_hits)
        return LinkOutcome(STATUS_MISS)

    def _probe_reversed(
        self, match: JcMatch, days: tuple[str, ...], method: str
    ) -> LinkOutcome | None:
        """
        中立场反向探针（v9）：JC (主,客) 互倒后同日集/窗内查源T 行。

        同一对队同一比赛日只有一场比赛——源T 把它登记成主客互倒（杯赛决赛
        中立场「主队(中)」等）时前向名字键落空。落链须**联赛门佐证且唯一**，
        且位移在正常停售→开球纪元内（``REVERSED_PROBE_MAX_DRIFT_DAYS``）；
        没有唯一命中返回 None，由调用方走原有分支（兜底不得产生反向链）。
        method 按拍取名（name_day / name_window）。
        """
        index = self._index
        scoped: list[str] = []
        for sid in index.pair_hits_reversed(match.home, match.away, days):
            target = index.by_sid[sid]
            drift = _drift_days(match, target)
            if (
                target.league not in match.league_targets
                or drift is None
                or drift > REVERSED_PROBE_MAX_DRIFT_DAYS
            ):
                continue
            if sid not in scoped:
                scoped.append(sid)
        if len(scoped) != 1:
            return None
        return LinkOutcome(
            STATUS_LINKED,
            sid=scoped[0],
            method=method,
            meta_extra={META_REVERSED_NEUTRAL: True},
            reversed=True,
        )

    def _probe_family(
        self, match: JcMatch, days: tuple[str, ...], method: str
    ) -> LinkOutcome | None:
        """
        阶段族探针（v10）：登记表把竞彩联赛与其阶段/变体标签对上的行里找候选。

        v9 反向探针只认联赛门内的互倒行，两类阶段行落空：源T 名带「(中)」场地
        标记而与竞彩**同序**（附加赛决赛常态），或互倒但标签是登记表里的阶段
        标签（英冠附）。本探针两个方向都查，候选须 league 在登记表内、位移在
        正常停售→开球纪元内（``REVERSED_PROBE_MAX_DRIFT_DAYS``）。唯一即成链
        （``meta.stage_family``，互倒另带 ``reversed_neutral``）；多候选落歧义
        （候选进 meta 供裁决）；没有返回 None，由调用方走原有分支。
        """
        families = self._families.get(match.league_jc)
        if not families:
            return None
        index = self._index
        found: dict[str, bool] = {}  # sid → 是否互倒
        for sid in index.pair_hits_neutral(match.home, match.away, days):
            found.setdefault(sid, False)
        for sid in index.pair_hits_reversed(match.home, match.away, days):
            found.setdefault(sid, True)
        scoped: dict[str, bool] = {}
        for sid, swapped in found.items():
            target = index.by_sid[sid]
            drift = _drift_days(match, target)
            if (
                target.league in families
                and drift is not None
                and drift <= REVERSED_PROBE_MAX_DRIFT_DAYS
            ):
                scoped.setdefault(sid, swapped)
        if not scoped:
            return None
        if len(scoped) > 1:
            return LinkOutcome(
                STATUS_AMBIGUOUS,
                candidates=tuple(sorted(scoped)),
                cause=CAUSE_AMBIGUOUS,
            )
        sid, swapped = next(iter(scoped.items()))
        extra = {META_STAGE_FAMILY: True}
        if swapped:  # 互倒：同 v9 反向探针留旗，读口按同一标记识别换向链
            extra[META_REVERSED_NEUTRAL] = True
        return LinkOutcome(
            STATUS_LINKED,
            sid=sid,
            method=method,
            meta_extra=extra,
            reversed=swapped,
            probed=True,
        )

    def _unscoped(
        self,
        match: JcMatch,
        days: tuple[str, ...],
        method: str,
        hits: list[str],
        exact_hits: set[str],
    ) -> LinkOutcome:
        """前向有命中但联赛门内不唯一：反向探针 → league_free 兜底 → 歧义。"""
        probe = self._probe_reversed(match, days, method)
        if probe is not None:
            return probe
        if len(hits) == 1:
            if hits[0] in exact_hits:
                if _epoch_conflict(match, self._index.by_sid[hits[0]]):
                    # 开球纪元门：跨赛事兜底只认同季、正常停售→开球关系的候选
                    return LinkOutcome(
                        STATUS_AMBIGUOUS,
                        candidates=(hits[0],),
                        cause=CAUSE_LEAGUE_FREE_EPOCH_CONFLICT,
                    )
                return LinkOutcome(
                    STATUS_LINKED,
                    sid=hits[0],
                    method=method,
                    meta_extra={"league_free": True},
                )
            # F3：别名腿唯一命中+联赛门空——同名异俱乐部的过并防线
            return LinkOutcome(
                STATUS_AMBIGUOUS,
                candidates=(hits[0],),
                cause=CAUSE_AMBIGUOUS,
            )
        return LinkOutcome(
            STATUS_AMBIGUOUS,
            candidates=tuple(sorted(set(hits))),
            cause=CAUSE_AMBIGUOUS,
        )

    def derive(self, match: JcMatch) -> LinkOutcome:
        """
        ③ 单侧锚推导：联赛+窗口+单侧全名精确唯一，变体侧双**当季**词典门。

        源T 词典取候选行自身赛季、JC 词典取 JC 场赛季——同季同名撞车
        （德比/双赛周）拦下，跨季名复用（改名收获的合法场景）放行；
        对侧锚集须空或同场（互相拆台即弃）。v2 多目标联赛：锚/词典按
        目标标签并集聚合，源T 侧词典键改用候选行自身标签（并集门更宽
        时的当季撞车照样拦）。
        """
        index = self._index
        days = _window_days(match.last_change)
        home_hits: list[str] = []
        away_hits: list[str] = []
        for league in match.league_targets:
            hh, ah = index.anchor_hits(league, days, home=match.home, away=match.away)
            home_hits.extend(hh)
            away_hits.extend(ah)
        jc_lex: set[str] = set()
        for league in match.league_targets:
            jc_lex |= self._jc_lexicon.get((league, match.season), set())
        if len(set(home_hits)) == 1:
            cand = home_hits[0]
            target = index.by_sid[cand]
            srct_lex = index.league_season_names.get(
                (target.league, target.season), set()
            )
            if (
                target.away != match.away
                and match.away not in srct_lex
                and target.away not in jc_lex
                and set(away_hits) <= {cand}
            ):
                return self._derived(match, cand, METHOD_DERIVE_HOME, "away")
        if len(set(away_hits)) == 1:
            cand = away_hits[0]
            target = index.by_sid[cand]
            srct_lex = index.league_season_names.get(
                (target.league, target.season), set()
            )
            if (
                target.home != match.home
                and match.home not in srct_lex
                and target.home not in jc_lex
                and set(home_hits) <= {cand}
            ):
                return self._derived(match, cand, METHOD_DERIVE_AWAY, "home")
        return LinkOutcome(STATUS_MISS)

    def _derived(
        self, match: JcMatch, cand: str, method: str, variant_side: str
    ) -> LinkOutcome:
        target = self._index.by_sid[cand]
        extra: dict[str, Any] = {
            "anchored": "home" if method == METHOD_DERIVE_HOME else "away"
        }
        if variant_side == "away":
            extra["away_variant"] = [match.away, target.away]
        else:
            extra["home_variant"] = [match.home, target.home]
        return LinkOutcome(STATUS_LINKED, sid=cand, method=method, meta_extra=extra)

    def replay(
        self, match: JcMatch, harvest: dict[int, dict[str, set[str]]]
    ) -> LinkOutcome:
        """④ 变体组回放：JC teamId 变体对 × ①② 同款名字键。"""
        home_names = {
            match.home,
            *harvest.get(match.home_team_id, {}).get(match.home, set()),
        }
        away_names = {
            match.away,
            *harvest.get(match.away_team_id, {}).get(match.away, set()),
        }
        day = (match.last_change,)
        for days, method in (
            (day, METHOD_VARIANT_DAY),
            (_window_days(match.last_change), METHOD_VARIANT_WINDOW),
        ):
            hits = {
                sid
                for home in sorted(home_names)
                for away in sorted(away_names)
                for sid in self._index.pair_hits(home, away, days)
            }
            if len(hits) == 1:
                return LinkOutcome(STATUS_LINKED, sid=next(iter(hits)), method=method)
            if len(hits) > 1:
                return LinkOutcome(
                    STATUS_AMBIGUOUS,
                    candidates=tuple(sorted(hits)),
                    cause=CAUSE_AMBIGUOUS,
                )
        return LinkOutcome(STATUS_MISS)


ORIENTATION_SAME = "same"
ORIENTATION_REVERSED = "reversed"
ORIENTATION_UNKNOWN = "unknown"


def orientation_of(
    match: JcMatch,
    target: UniverseMatch,
    manual: Mapping[str, set[str]],
    harvest: Mapping[int, dict[str, set[str]]] | None = None,
) -> str:
    """
    主客方向由**双方球队身份**判定（续修批 2；比分不参与定向）。

    一支 JC 球队的身份 = 字面名 ∪ 人工变体（按名）∪ 本轮链接收获的源T 名
    变体（按 **JC teamId + 名**查——与 ``_Resolver.replay`` 配对用的是同一套
    查找；不按名摊平，别的联赛里同名俱乐部的变体对不属于这支队）。JC
    主/客身份落在源T 的哪一侧：**任一侧身份锚定即可定向**（单侧锚推导链
    只锚主队或客队，另一侧名字对不上仍是同向——同一支队不会同时是本场
    对手）；同向与互倒证据同时出现、或两侧都对不上（人工强制链、名字无
    变体关系）= 无法判定。

    比较前双侧名字都过站内规范化（``canonical_zh_name``：剥「(中)」场地
    标记 + 受控别名）——中立场行「主队(中)」的标记不是球队身份，带着它比
    会把同一家俱乐部判成对不上。
    """
    teams = harvest or {}
    home_ids = {
        canonical_zh_name(match.home),
        *manual.get(match.home, ()),
        *teams.get(match.home_team_id, {}).get(match.home, ()),
    }
    away_ids = {
        canonical_zh_name(match.away),
        *manual.get(match.away, ()),
        *teams.get(match.away_team_id, {}).get(match.away, ()),
    }
    target_home = canonical_zh_name(target.home)
    target_away = canonical_zh_name(target.away)
    same = target_home in home_ids or target_away in away_ids
    reversed_ = target_away in home_ids or target_home in away_ids
    if same == reversed_:
        return ORIENTATION_UNKNOWN
    return ORIENTATION_SAME if same else ORIENTATION_REVERSED


def _score_check(
    match: JcMatch, target: UniverseMatch, orientation: str
) -> tuple[str, bool]:
    """
    比分对账（report-only），返回（判定, 换向旗）。

    方向取 :func:`orientation_of`（球队身份）；比分只负责核对该方向下的
    终场——**同向身份而比分反向=分歧**（源侧发布镜像/体彩镜像发布等，
    ``meta.score_reversed`` 留痕供复核来源），不再用比分反推换向（续修
    批 2 修正：复审 131 旗中 6 条属此）。身份互倒时按换向对账，自洽 →
    ok+旗（消费侧按 ``meta.orientation_swap`` 翻正）。

    批 2 终态闸：数字比分**必须带开奖组合佐证**（``settled``）才判
    ok/mismatch——无佐证的数字比分是收口拍的赛中动态截面（170 例早收口
    冲突根因），判 ``unsettled``（非冲突：终态未到，严格佐证闸天然不吃）。
    无效场次/取消等状态串（无数字比分）仍 ``unavailable``。
    """
    verdict = _score_check_verdict(match, target)
    if verdict in ("unavailable", "unsettled"):
        return verdict, False
    if match.score is None or target.home_goals is None or target.away_goals is None:
        return "mismatch", False
    jc_home, jc_away = (int(part) for part in match.score.split(":")[:2])
    swapped_equal = (jc_home, jc_away) == (target.away_goals, target.home_goals)
    if orientation == ORIENTATION_REVERSED:
        return ("ok", True) if swapped_equal else ("mismatch", False)
    return verdict, False


def _score_check_verdict(match: JcMatch, target: UniverseMatch) -> str:
    """单侧（同向）比分判定；换向复核在 :func:`_score_check` 收口。"""
    if not match.score or ":" not in match.score:
        return "unavailable"
    if not match.settled:
        return "unsettled"
    if target.home_goals is None or target.away_goals is None:
        return "unavailable"
    try:
        jc_home, jc_away = (int(part) for part in match.score.split(":")[:2])
    except ValueError:
        return "unavailable"
    return (
        "ok"
        if (jc_home, jc_away) == (target.home_goals, target.away_goals)
        else "mismatch"
    )


def _annotate_orientation(
    meta: dict[str, Any],
    match: JcMatch,
    target: UniverseMatch,
    orientation: str,
    score_check: str,
) -> None:
    """方向标注（续修批 2）：换向旗 / 方向未知隔离旗 / 同向比分反向分歧旗。"""
    if orientation == ORIENTATION_REVERSED:
        meta["orientation_swap"] = True  # 球队身份互倒（无比分行同样成立）
    elif orientation == ORIENTATION_UNKNOWN:
        # 方向无法判定：从依赖方向的模型输入中隔离（消费侧读本旗）
        meta["orientation_unknown"] = True
    elif (
        score_check == "mismatch"
        and _score_check(match, target, ORIENTATION_REVERSED)[1]
    ):
        meta["score_reversed"] = True  # 同向身份 × 反向比分=分歧，复核来源


def _annotate_linked_meta(meta: dict[str, Any], match: JcMatch) -> None:
    """Linked 行 meta 附加：票面取消旗 + 票 16 对账基准落痕。"""
    if match.is_cancel:
        meta["is_cancel"] = match.is_cancel
    if match.settle_evidence:  # 票 16：对账基准=uniform 官方完场（非 JC 归档）
        meta["settle_evidence"] = match.settle_evidence


def _same_frame_score_agrees(match: JcMatch, target: UniverseMatch) -> bool:
    """按同向对账比分相符、且比分非对称（对称比分在哪个方向都相符，不构成矛盾）。"""
    check, _ = _score_check(match, target, ORIENTATION_SAME)
    if check != "ok" or not match.score or ":" not in match.score:
        return False
    try:
        jc_home, jc_away = (int(part) for part in match.score.split(":")[:2])
    except ValueError:
        return False
    return jc_home != jc_away


def _orient(
    match: JcMatch,
    target: UniverseMatch,
    index: UniverseIndex,
    harvest: Mapping[int, dict[str, set[str]]] | None,
    ruling: sqlite3.Row | None,
) -> tuple[str, dict[str, Any], bool]:
    """
    行的主客方向 → (方向, 方向相关的 meta, 人工方向裁决是否改了方向)。

    缺省按球队身份判定（``orientation_of``）。生效的方向裁决（kind=
    catalog_orientation 的 confirm）把方向判为反序——名字判不出的换向
    （竞彩载荷的名字字段偶与赔率/赛果帧反序）。**不施加**于与行自身证据
    矛盾的裁决：名字同向且同比分（非对称）相符——名字与赛果都否认换向，
    多半是 subject 录错，留 ``meta.orientation_conflict`` 待复核。对称比分、
    无可比比分、方向未知的行不构成矛盾，以裁决为准。
    """
    orientation = orientation_of(match, target, index.aliases, harvest)
    if ruling is None or str(ruling["decision"]) != "confirm":
        return orientation, {}, False
    if orientation == ORIENTATION_SAME and _same_frame_score_agrees(match, target):
        return orientation, {"orientation_conflict": True}, False
    return (
        ORIENTATION_REVERSED,
        {"orientation_adjudicated": int(ruling["id"])},
        orientation != ORIENTATION_REVERSED,  # 名字已判反序=裁决只是背书
    )


def _epoch_candidate_notes(
    index: UniverseIndex, match: JcMatch, sids: tuple[str, ...]
) -> list[dict[str, Any]]:
    """开球纪元门拦下的候选证据行（sid / 源T 联赛 / 开球日 / 位移天数）。"""
    notes: list[dict[str, Any]] = []
    for sid in sids:
        target = index.by_sid.get(sid)
        if target is None:
            continue
        notes.append(
            {
                "sid": sid,
                "league_srct": target.league,
                "kickoff_date": target.kickoff_day,
                "drift_days": _drift_days(match, target),
            }
        )
    return notes


def _face_row(
    match: JcMatch,
    index: UniverseIndex,
    outcome: LinkOutcome,
    built_at: str,
    harvest: Mapping[int, dict[str, set[str]]] | None = None,
    ruling: sqlite3.Row | None = None,
) -> tuple[Any, ...]:
    """
    解析结果 → 表行（含挂因裁定的收尾分支）。

    ``harvest``=本轮链接收获的变体对（定向用）；``ruling``=该场生效的方向裁决
    （kind=catalog_orientation）。
    """
    target = index.by_sid.get(outcome.sid or "") if outcome.sid else None
    meta: dict[str, Any] = {"method": outcome.method} if outcome.method else {}
    if outcome.meta_extra:  # None=无附加（v10 别名旗缺省不占 meta）
        meta.update(outcome.meta_extra)
    status = outcome.status
    cause = outcome.cause
    if status == STATUS_LINKED and target is not None and outcome.method is not None:
        meta.pop("method", None)  # method 已有专列，meta 不重复
        _annotate_linked_meta(meta, match)
        orientation, ruling_meta, _ = _orient(match, target, index, harvest, ruling)
        meta.update(ruling_meta)
        score_check, _ = _score_check(match, target, orientation)
        _annotate_orientation(meta, match, target, orientation, score_check)
    else:
        score_check = None
        if status == STATUS_MISS:
            days = _window_days(match.last_change)
            if not any(lg in index.leagues_present for lg in match.league_targets):
                cause = CAUSE_LEAGUE_ABSENT
            else:
                context_set: set[str] = set()
                for lg in match.league_targets:
                    context_set.update(index.league_window_sids(lg, days))
                context = sorted(context_set)
                cause = CAUSE_LEAGUE_DAY_EMPTY if not context else CAUSE_NAME_UNRESOLVED
                if context:
                    meta["context_candidates"] = context
        elif status == STATUS_AMBIGUOUS:
            meta["candidates"] = list(outcome.candidates)
            if cause == CAUSE_LEAGUE_FREE_EPOCH_CONFLICT:
                # 候选行不带 sid/开球列（候选不得产生标准开球）——证据入 meta，
                # 裁决队列据此直接出证，不必回查 universe
                meta["epoch_conflict"] = _epoch_candidate_notes(
                    index, match, outcome.candidates
                )
            elif cause == CAUSE_CROSS_LABEL_UNVERIFIED:
                meta["cross_label"] = _cross_label_notes(
                    index, match, outcome.candidates
                )
    return (
        match.match_id,
        outcome.sid,
        match.league_jc,
        target.league if target is not None else match.league_targets[0],
        match.season,
        match.home,
        match.away,
        target.home if target else None,
        target.away if target else None,
        match.last_change,
        target.kickoff_day if target else None,
        outcome.method,
        _TIER_BY_METHOD.get(outcome.method or ""),
        status,
        cause,
        score_check,
        json.dumps(meta, ensure_ascii=False),
        built_at,
    )


def _universe_digest(rows: list[UniverseMatch]) -> str:
    """
    Universe **匹配字段内容哈希**（续修批 2）。

    逐行取 sid / 联赛 / 主 / 客（含顺序）/ 完整开球时刻 / 终场比分 / 赛季，
    按 sid 定序流式 sha256——等长改名、主客交换、同日改时刻、赛果换向
    任一变化都改变指纹（旧「进球数和+队名长度和+开球日数值和」的廉价
    摘要对这四类变更全盲，noop 会把变更静默遮蔽）。百万行级秒级完成。
    """
    digest = hashlib.sha256()
    for row in sorted(rows, key=lambda r: r.sid):
        digest.update(
            "|".join(
                (
                    row.sid,
                    row.league,
                    row.home,
                    row.away,
                    row.kickoff_at or "",
                    str(row.home_goals),
                    str(row.away_goals),
                    row.season,
                )
            ).encode()
        )
    return digest.hexdigest()


def _input_fingerprint(
    bronze_anchor: str,
    universe: list[UniverseMatch],
    max_kickoff: str | None,
    *,
    face_version: str = FACE_VERSION,
    adjudication_anchor: str = "",
    manual_variants_anchor: str = "",
    uniform_finals_anchor: str = "",
) -> str:
    """
    增量水位输入指纹（bronze 文件锚+universe 行数/最大开球/匹配字段内容哈希）。

    bronze 锚=size:mtime（append 任何批次必变，票 04 信封缓存同锚）；
    不数行——数行须全量解析（流式也要 3 秒），锚已足证「输入未变」。
    锚由调用方在读取 bronze **之前**取（TOCTOU：读后取会存下未消费的
    追加→下一轮 noop 陈旧面；读前取最坏多一次重建，correctness F3）。
    批 5 起 adjudication_anchor（裁决通道活跃集锚）入指纹——裁定落账
    即触发重建，无裁定时为空串不扰动。v10 起 manual_variants_anchor
    同理（变体落账即触发重建）。票 16 起 uniform_finals_anchor 同理
    （官方完场证更新即触发重建；空串=v1 桥与无证路径不扰动）。
    """
    return json.dumps(
        {
            "face_version": face_version,
            "bronze_anchor": bronze_anchor,
            "universe_rows": len(universe),
            "universe_max_kickoff": max_kickoff,
            "universe_digest": _universe_digest(universe),
            "adjudication_anchor": adjudication_anchor,
            "manual_variants_anchor": manual_variants_anchor,
            "uniform_finals_anchor": uniform_finals_anchor,
            # 词表内容入指纹：显式改 JC_LEAGUE_TO_CATALOG 而忘 --full/版本
            # 号时不再被 noop 遮蔽（静默不生效=词表批事故温床）
            "league_vocab": hashlib.sha256(
                json.dumps(
                    JC_LEAGUE_TO_CATALOG, ensure_ascii=False, sort_keys=True
                ).encode()
            ).hexdigest(),
            # 赛事族登记表同理（v10）：改表即改跨标签门的判定，不得被 noop 遮蔽
            "league_families": hashlib.sha256(
                json.dumps(
                    {
                        jc: {label: (f.relation, f.stages) for label, f in fam.items()}
                        for jc, fam in JC_LEAGUE_FAMILIES.items()
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode()
            ).hexdigest(),
        },
        sort_keys=True,
    )


# 表名字面量分发（sql_ownership 静态审计：表名不插值）
_MAX_KICKOFF_SQL: dict[str, str] = {
    "fixture_universe": "SELECT max(kickoff) FROM fixture_universe",
    "day_catalog": "SELECT max(kickoff) FROM day_catalog",
}


def _max_kickoff(duck_con: DuckCon, table: str = "fixture_universe") -> str | None:
    row = duck_con.execute(_MAX_KICKOFF_SQL[table]).fetchone()
    value = row[0] if row else None
    return value.date().isoformat() if value is not None else None


#: 「旧面非空」判据（两套面的主表名 → SQL；表名字面量分发同上）——三道护栏
#: 共用：输入读空 ∧ 旧面非空 ⇒ 降级不清面；旧面为空=首跑，照常建面。
_FACE_HAS_ROWS_SQL: dict[str, str] = {
    "jc_srct_identity": "SELECT EXISTS (SELECT 1 FROM jc_srct_identity) AS has_rows",
    "jc_srct_catalog": "SELECT EXISTS (SELECT 1 FROM jc_srct_catalog) AS has_rows",
}


def _first_reason(*guards: tuple[bool, str]) -> str | None:
    """
    按优先级取第一条成立的护栏原因；都不成立=None（输入健康）。

    ``guards`` 逐对给出 ``(输入读空?, 原因)``：同拍几道护栏同时成立时只报最靠前
    的一条。
    """
    return next((reason for empty, reason in guards if empty), None)


def _face_has_rows(rconn: sqlite3.Connection, face_table: str) -> bool:
    """旧面是否已有行（读的是调用方连接此刻可见的快照）。"""
    return bool(rconn.execute(_FACE_HAS_ROWS_SQL[face_table]).fetchone()["has_rows"])


def _degraded(face_version: str, reason: str, built_at: str) -> dict[str, Any]:
    """护栏命中：``mode: degraded``、零动作、不清旧面。"""
    return {
        "face_version": face_version,
        "mode": "degraded",
        "degraded": reason,
        "built_at": built_at,
    }


class _FirstRunOvertaken(Exception):
    """写事务内的首跑资格复查不成立：``atomic`` 回滚，调用方按 degraded 返回。"""


def _assert_first_run(
    rconn: sqlite3.Connection, face_table: str, empty_input: str | None
) -> None:
    """
    写事务内复查首跑资格（调用处已持写锁）。

    ``empty_input`` 非空=本次有输入读空、靠「旧面为空」豁免了护栏（首跑照常建面）。
    事务外的判空读的是**已提交快照**：并发的另一次物化可能刚在这中间建好非空面
    （它提交之前这里读到的仍是空）——拿到写锁后旧面已非空，再建就是拿空输入清
    真面（红线）。复查不成立即抛 :class:`_FirstRunOvertaken`，由 ``atomic`` 回滚
    （此时尚未写任何东西）。输入健康（``None``）时不读——健康路径不多一次查询。
    """
    if empty_input is not None and _face_has_rows(rconn, face_table):
        raise _FirstRunOvertaken(empty_input)


_STATE_FETCH_SQL: dict[str, str] = {
    "jc_srct_identity_state": (
        "SELECT input_fingerprint, stats FROM jc_srct_identity_state WHERE id = 1"
    ),
    "jc_srct_catalog_state": (
        "SELECT input_fingerprint, stats FROM jc_srct_catalog_state WHERE id = 1"
    ),
}
_STATE_TOUCH_SQL: dict[str, str] = {
    "jc_srct_identity_state": (
        "UPDATE jc_srct_identity_state SET last_run_at = ? WHERE id = 1"
    ),
    "jc_srct_catalog_state": (
        "UPDATE jc_srct_catalog_state SET last_run_at = ? WHERE id = 1"
    ),
}


def _noop_report(
    rconn: sqlite3.Connection,
    fingerprint: str,
    built_at: str,
    *,
    state_table: str = "jc_srct_identity_state",
) -> dict[str, Any] | None:
    """输入指纹未变 → 复读上次 stats（mode=noop）并只翻新 last_run_at。"""
    fetch = _STATE_FETCH_SQL[state_table]
    state = rconn.execute(fetch).fetchone()
    if state is None or state["stats"] is None:
        return None
    stats = json.loads(str(state["stats"]))
    if str(state["input_fingerprint"]) != fingerprint:
        return None
    stats["mode"] = "noop"
    rconn.execute(_STATE_TOUCH_SQL[state_table], (built_at,))
    rconn.commit()
    return stats


def _jc_lexicon(face: list[JcMatch]) -> dict[tuple[str, str], set[str]]:
    """(联赛, 赛季) → JC 当季名词典（derive 门；v1/v2 共用）。"""
    lexicon: dict[tuple[str, str], set[str]] = {}
    for match in face:
        for league in match.league_targets:
            names = lexicon.setdefault((league, match.season), set())
            names.add(match.home)
            names.add(match.away)
    return lexicon


def _resolve_all(resolver: _Resolver, face: list[JcMatch]) -> dict[str, LinkOutcome]:
    """
    四步键全量解析（序无关）：①②名字键 → ③单侧锚 → 收获快照 → ④回放。

    ③的收获在④前冻结——回放链接不反哺变体组，单轮即定。收获含派生链
    （tier3/4 一体）：循环自证的防线不在收获层而在 v2 的 strict 闸——
    派生别名（含其回放）未经结算比分独立佐证永不进严格消费（story 7）。

    反向探针链**不收获别名**（v9）：链上 JC 名对位的是源T 的客位，按
    (teamId, 名) 摊平收获会把对手记成这支队的名变体——一条中立场链毒化
    整个回放面。阶段族探针链同样不收获（v10）：对位的源T 名带场地标记，收获
    会把「某队(中)」记成该队的名变体。
    """
    outcomes: dict[str, LinkOutcome] = {}
    for match in face:  # face 已按 match_id 排序（确定性）
        outcome = resolver.resolve(match)
        if outcome.status == STATUS_LINKED and not (outcome.reversed or outcome.probed):
            resolver.note_link(match, outcome.sid or "", outcome.method or "")
        outcomes[match.match_id] = outcome
    for match in face:
        outcome = outcomes[match.match_id]
        if outcome.status != STATUS_MISS:
            continue
        derived = resolver.derive(match)
        if derived.status == STATUS_LINKED:
            resolver.note_link(match, derived.sid or "", derived.method or "")
        outcomes[match.match_id] = derived if derived.status != STATUS_MISS else outcome
    snapshot = resolver.variants_snapshot()
    for match in face:
        outcome = outcomes[match.match_id]
        if outcome.status != STATUS_MISS:
            continue
        replayed = resolver.replay(match, snapshot)
        if replayed.status == STATUS_LINKED:
            # 回放链接不反哺变体组（快照已冻结=序无关），但其所证实的
            # 变体对入词典件（replay 命中对的对侧可能是未收获新对）
            resolver.note_link(match, replayed.sid or "", replayed.method or "")
        outcomes[match.match_id] = replayed
    return outcomes


def materialize_jc_srct_identity(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    *,
    now: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """
    物化 JC↔源T 历史身份对齐件（研究库 ``jc_srct_identity`` 三表）。

    输入指纹不变 → noop 零写入；变化（或 ``force``）→ 全量确定性重建
    （整跑一事务）。duck 桥缺席 = degraded 零动作不清旧面（票 05 同则）。
    返回报告 dict（CLI/测试消费）。

    增量边界声明（F1/F2，票 05 同款）：

    - universe 就地值回填（行数+最大开球不动）由指纹内的**廉价内容摘要**
      （goals 和/队名长度和/开球日数值和）兜住；摘要外的深度改写不在
      增量承诺内（摘要可碰撞、非全量校验），``force``/``--full`` 全量
      重建兜底；
    - bronze 文件缺席/stat 瞬时失败 → 锚空串：旧面非空时 degraded 零动作
      **不清旧面**（空 face 全量重建会把 3.3 万行真面清零——F2 红线）；
      首跑（旧面空）照常建空面（诚实零行）；
    - 全集读空（``fixture_universe`` 读得出却一行都没有）而旧面非空：同理
      degraded 零动作**不清旧面**（票 09，与上一条对称——空 universe 的全量
      重建会把真面整体刷成 ``league_absent`` 挂因）；首跑照常建面；
    - bronze 文件在位却读成空面而旧面非空（票 10，与上两条对称）：崩溃留下
      的 0 字节文件锚是 ``"0:mtime"`` 这样的非空串，Bronze 护栏不触发，而
      空 face 全量重建同样把真面清零——同理 degraded 零动作**不清旧面**；
      首跑照常建空面。「面空」看**读出的面**（``load_jc_face`` 的 ``face``）：
      Bronze 有行但全部不可入面、或全在 CorpusScope 外，同样算空面——这种
      重建一样把旧面清成零行。

    三道护栏的原因优先级：Bronze 锚 → 全集 → JC 面内容，同拍同时成立时只报
    最靠前的一条。JC 面内容排在最后，因为它的读取在全集护栏**之后**：Bronze
    排在指纹 noop 之后才读（noop 路径不读 Bronze，护栏不为它多读一遍），
    护栏判在读取之后、写入之前——noop 返回即不读，走到读取处必然还没写过
    库；noop 只翻新水位 ``last_run_at``、从不清面，存档指纹又含 Bronze 锚
    （清空 / 截断必改 size），空面读不会被 noop 遮蔽。撕裂的 gzip 尾在读取
    时抛 ``EOFError``（读失败，发生在事务之外，本就不写库），不归本护栏。

    首跑的资格在写事务内复查：事务外判「旧面为空」读到的是**已提交快照**，并发
    的另一次物化可能刚在这中间建好非空面（它提交之前这里读到的仍是空）——
    拿到写锁后旧面已非空即回滚、按 degraded 返回（零动作，原因=首跑时记下的
    那条读空），仍为空才按首跑建；否则等它提交后这一拍会把刚建好的真面清掉。
    输入健康时不多这一次查询；noop 返回得更早，不受影响。
    """
    built_at = now or utc_now_iso()
    if duck_con is None:
        return _degraded(FACE_VERSION, mapping.BRIDGE_UNAVAILABLE, built_at)
    universe = list(load_universe(duck_con))
    index = UniverseIndex.build(iter(universe))
    anchor = store.bronze_anchor(JC_PROVIDER, JC_SP_DATASET)
    # 护栏（Bronze 锚空串——文件缺席/stat 瞬时失败；票 09 的全集读得出却一行
    # 都没有——桥指向空库 / 银面刚被清）：输入读空 ∧ 旧面非空 ⇒ degraded 零
    # 动作、不清旧面；``force`` 不越过。旧面为空=首跑，照常建面——记下读空的
    # 输入 ``empty_input``（优先级序取第一条），首跑的资格到写事务里才复查
    # （见 docstring「首跑的资格」与 ``_assert_first_run``）。
    empty_input = _first_reason(
        (not anchor, DEGRADED_BRONZE_MISSING), (not universe, DEGRADED_UNIVERSE_EMPTY)
    )
    if empty_input is not None and _face_has_rows(rconn, "jc_srct_identity"):
        return _degraded(FACE_VERSION, empty_input, built_at)
    fingerprint = _input_fingerprint(anchor, universe, _max_kickoff(duck_con))
    if not force:
        noop = _noop_report(rconn, fingerprint, built_at)
        if noop is not None:
            return noop

    load = load_jc_face(store)
    face = load.face
    # 票 10：Bronze 侧的内容护栏——文件在位（锚非空串）却读成空面（崩溃留下的
    # 0 字节文件；或剩下的行全不可入面 / 全在 CorpusScope 外）、旧面非空：这次
    # 空读不可信，照常重建会把旧面清成零行。degraded 零动作、不清旧面；``force``
    # 不越过。判在读取**之后**、任何写入之前——上面唯一会写库的是 noop 的
    # last_run_at 翻新，noop 返回了就不读 Bronze，走到这里必然没写过；首跑
    # （旧面空）照常建空面。
    if not face:
        if _face_has_rows(rconn, "jc_srct_identity"):
            return _degraded(FACE_VERSION, DEGRADED_JC_FACE_EMPTY, built_at)
        empty_input = empty_input or DEGRADED_JC_FACE_EMPTY
    resolver = _Resolver(index, _jc_lexicon(face))
    outcomes = _resolve_all(resolver, face)

    payload = [
        _face_row(match, index, outcomes[match.match_id], built_at) for match in face
    ]
    variants = resolver.variants_rows()
    try:
        with atomic(rconn):
            _assert_first_run(rconn, "jc_srct_identity", empty_input)
            rconn.execute("DELETE FROM jc_srct_identity")
            rconn.execute("DELETE FROM jc_srct_name_variants")
            rconn.executemany(
                """
                INSERT INTO jc_srct_identity (
                    jc_match_id, sid, league_jc, league_srct, season,
                    home_jc, away_jc, home_srct, away_srct,
                    last_change_date, kickoff_date, method, tier, status, cause,
                    score_check, meta, built_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
            rconn.executemany(
                """
                INSERT INTO jc_srct_name_variants (
                    jc_team_id, jc_name, srct_name, via_methods, built_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (team_id, jc_name, srct_name, via, built_at)
                    for team_id, jc_name, srct_name, via in variants
                ],
            )
            report = alignment_account(rconn)
            report.update(
                {
                    "face_version": FACE_VERSION,
                    "mode": "build",
                    "jc_rows": {
                        "bronze_matches": load.bronze_sids,
                        "in_scope": len(face),
                        "out_of_scope": load.out_of_scope,
                        "skipped": load.skipped,
                    },
                    "variants": len(variants),
                    "built_at": built_at,
                }
            )
            stats_json = json.dumps(report, ensure_ascii=False)
            rconn.execute(
                """
                INSERT INTO jc_srct_identity_state (
                    id, input_fingerprint, last_run_at, last_build_at, stats)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    input_fingerprint = excluded.input_fingerprint,
                    last_run_at = excluded.last_run_at,
                    last_build_at = excluded.last_build_at,
                    stats = excluded.stats
                """,
                (fingerprint, built_at, built_at, stats_json),
            )
    except _FirstRunOvertaken as exc:
        # 拿到写锁时旧面已非空——并发的另一次物化刚建好了面：回滚（零动作），
        # 不拿空输入清它，按首跑时记下的那条读空原因降级
        logger.warning("jc-srct-identity 首跑让位：旧面已被并发物化建起（{}）", exc)
        return _degraded(FACE_VERSION, str(exc), built_at)
    logger.info(
        "jc-srct-identity 重建：{} 场（链 {} / 歧义 {} / 挂 {}），tier1 占比 {}",
        len(face),
        report["linked"],
        report["ambiguous"],
        report["miss"],
        report.get("tier1_share"),
    )
    return report


def _empty_bucket() -> dict[str, Any]:
    """季/联赛聚合桶的零值形态（tiers 全 tier 归零）。"""
    return {
        "total": 0,
        "linked": 0,
        "ambiguous": 0,
        "miss": 0,
        "tiers": dict.fromkeys(_TIER_ORDER, 0),
        "tier1_share": None,
        "aligned_rate": 0.0,
    }


def _bump_row(
    buckets: list[dict[str, Any]],
    lbucket: dict[str, int],
    row: sqlite3.Row,
    sid_claims: dict[str, int],
    score_audit: dict[str, int],
) -> None:
    """单行入账：主账+季桶同加，联赛桶四计数，linked 另记 tier/比分/认领。"""
    status = str(row["status"])
    for bucket in buckets:
        bucket["total"] += 1
    lbucket["total"] += 1
    if status == STATUS_LINKED:
        for bucket in buckets:
            bucket["linked"] += 1
            if row["tier"] in bucket["tiers"]:
                bucket["tiers"][row["tier"]] += 1
        lbucket["linked"] += 1
        if row["score_check"] in score_audit:
            score_audit[row["score_check"]] += 1
        sid = row["sid"]
        if sid:
            sid_claims[sid] = sid_claims.get(sid, 0) + 1
    elif status == STATUS_AMBIGUOUS:
        for bucket in buckets:
            bucket["ambiguous"] += 1
        lbucket["ambiguous"] += 1
    else:
        for bucket in buckets:
            bucket["miss"] += 1
        lbucket["miss"] += 1


def _finalize_bucket(bucket: dict[str, Any]) -> None:
    """桶收尾：对齐率 + tier1 占比（零链桶保持 None）。"""
    if bucket["total"]:
        bucket["aligned_rate"] = round(bucket["linked"] / bucket["total"], 4)
    if bucket["linked"]:
        bucket["tier1_share"] = round(bucket["tiers"]["tier1"] / bucket["linked"], 4)


_ACCOUNT_SQL: dict[str, str] = {
    "jc_srct_identity": (
        "SELECT season, league_jc, status, cause, tier, score_check, sid"
        " FROM jc_srct_identity"
    ),
    "jc_srct_catalog": (
        "SELECT season, league_jc, status, cause, tier, score_check, sid, strict"
        " FROM jc_srct_catalog"
    ),
}


def alignment_account(
    rconn: sqlite3.Connection,
    *,
    table: str = "jc_srct_identity",
    face_version: str = FACE_VERSION,
) -> dict[str, Any]:
    """
    对齐率账（验收面）：按季覆盖率 + tier1 占比 + 挂因/比分/多认领审计。

    只读研究库面（v1 桥或 v2 目录面，``table`` 切换）；面空 = 从未跑过
    （``sync_pending`` 诚实计数，不伪装通过）。只报数不裁决——缺口单列
    不藏。v2 面另加 strict 账（strict_linked / candidate_linked）。
    """
    strict_col = table == "jc_srct_catalog"
    rows = rconn.execute(_ACCOUNT_SQL[table]).fetchall()
    total = len(rows)
    account: dict[str, Any] = {
        "face_version": face_version,
        **_empty_bucket(),
        "causes": {},
        "per_season": {},
        "per_league": {},
        "score_audit": {"ok": 0, "mismatch": 0, "unavailable": 0},
        "sids_multi_claimed": 0,
        "sync_pending": total == 0,
    }
    if strict_col:
        account["strict_linked"] = 0
        account["candidate_linked"] = 0
    if total == 0:
        return account
    season_agg: dict[str, dict[str, Any]] = {}
    league_agg: dict[str, dict[str, int]] = {}
    sid_claims: dict[str, int] = {}
    for row in rows:
        bucket = season_agg.setdefault(row["season"], _empty_bucket())
        lbucket = league_agg.setdefault(
            row["league_jc"], {"total": 0, "linked": 0, "ambiguous": 0, "miss": 0}
        )
        _bump_row([account, bucket], lbucket, row, sid_claims, account["score_audit"])
        if strict_col and row["status"] == STATUS_LINKED:
            key = "strict_linked" if row["strict"] else "candidate_linked"
            account[key] += 1
        cause = row["cause"]
        if cause:
            account["causes"][cause] = account["causes"].get(cause, 0) + 1
    _finalize_bucket(account)
    for season, bucket in season_agg.items():
        _finalize_bucket(bucket)
        account["per_season"][season] = bucket
    account["per_league"] = {
        league: dict(sorted(bucket.items()))
        for league, bucket in sorted(league_agg.items())
    }
    account["sids_multi_claimed"] = sum(1 for n in sid_claims.values() if n > 1)
    return account


# ---------------------------------------------------------------------------
# v2 目录面（批 1，srct-identity-repair）：day_catalog universe + 全联赛
#


#: 目录投影的两条读法——stage 列有则一并读（v10 跨标签门的阶段证据），没有
#: 则取 NULL（阶段未知=跨标签链的阶段证据不成立；同标签链不受影响）
_CATALOG_SQL: dict[bool, str] = {
    True: (
        "SELECT sid, league, kickoff, home, away, home_goals, away_goals, day, stage"
        " FROM day_catalog"
    ),
    False: (
        "SELECT sid, league, kickoff, home, away, home_goals, away_goals, day, NULL"
        " FROM day_catalog"
    ),
}


def _catalog_has_stage(duck_con: DuckCon) -> bool:
    """day_catalog 有没有 ``stage`` 列（只看列名，不读行）。"""
    description = duck_con.execute("SELECT * FROM day_catalog LIMIT 0").description
    return any(column[0] == "stage" for column in description)


def load_catalog_universe(
    duck_con: DuckCon, *, leagues: set[str]
) -> tuple[list[UniverseMatch], list[UniverseMatch]]:
    """
    day_catalog 视图 → (全量行, 词表内行) 两层桥投影。

    全量层=整个目录（league_free 唯一性判定的分母——友谊赛同名行必须
    可见）；词表层=JC 联赛词表命中（derive 锚/词典/挂因上下文）。季轴
    从开球派生（silver.season_of 8 月界，与 fixture_universe 银层同口
    径）；开球缺行退业务日。比分缺行保留（score_check=unavailable）。
    """
    full: list[UniverseMatch] = []
    has_stage = _catalog_has_stage(duck_con)
    cursor = duck_con.execute(_CATALOG_SQL[has_stage])
    while True:
        batch = cursor.fetchmany(200_000)
        if not batch:
            break
        for sid, league, kickoff, home, away, hg, ag, day, stage in batch:
            if kickoff is not None:
                season = silver.season_of(kickoff)
                kickoff_day = kickoff.date().isoformat()
            else:
                season = silver.season_of_kickoff_or_day(None, str(day))
                kickoff_day = None
            full.append(
                UniverseMatch(
                    sid=str(sid),
                    league=str(league),
                    home=str(home),
                    away=str(away),
                    season=season,
                    kickoff_day=kickoff_day,
                    kickoff_at=kickoff.isoformat() if kickoff is not None else None,
                    home_goals=None if hg is None else int(hg),
                    away_goals=None if ag is None else int(ag),
                    stage=stage if isinstance(stage, str) and stage else None,
                )
            )
    scoped = [row for row in full if row.league in leagues]
    return full, scoped


def _strict_flag(
    tier: str | None,
    score_check: str | None,
    *,
    league_free: bool = False,
    alias_matched: bool = False,
    reversed_neutral: bool = False,
    family_probe: bool = False,
    league_family_ok: bool = False,
) -> int:
    """
    严格消费资格判定（spec §一：跨赛事兜底与派生链须独立佐证）。

    联赛门内 tier1/2 双侧直链恒可（双侧名+日+联赛三腿直证）；league_free
    兜底（跨赛事兜底——联赛腿缺席）与 tier3/4 派生链须结算比分相符
    （独立佐证——比分与队名证据正交）。v10 correctness F4：**别名腿命中**
    的 tier1/2 同须比分佐证——手动变体是外部映射不是双侧直证，未佐证
    不得自证入严格消费（story 7）。v9：**反向探针链**同须比分佐证——名字
    对位的是互倒方向，主客归属只有换向对账能证；阶段族探针链（v10）同理。

    v10 跨标签门：league_free 直链的 (竞彩标签, 源T 标签) 对在登记表内且
    阶段相符（``league_family_ok``）时，登记表+阶段证据就是独立佐证——不再
    只靠比分，无效场次/未开奖也可 strict；但比分**不符**仍不放行（独立赛果与
    链矛盾=待核）。miss/ambiguous 不适用（调用方置 NULL）。
    """
    if (
        tier in ("tier1", "tier2")
        and not league_free
        and not alias_matched
        and not reversed_neutral
        and not family_probe
    ):
        return 1
    if score_check == "ok":
        return 1
    if (
        league_free
        and league_family_ok
        and tier in ("tier1", "tier2")
        and score_check != "mismatch"
    ):
        return 1
    return 0


# ---------------------------------------------------------------------------
# 人工裁决通道（批 5）：append-only 裁决账 → 目录面覆写消费


KIND_CATALOG_LINK = "catalog_link"
KIND_CATALOG_ORIENTATION = "catalog_orientation"

#: 裁决词汇（研究库 v12 CHECK 同款；CLI choices 同源——SQL CHECK 字面量不可
#: 导入，测试钉住 Python 词表逐项可写）
ADJUDICATION_KINDS: tuple[str, ...] = (
    KIND_CATALOG_LINK,
    "settlement_conflict",
    "dual_claim",
    "xg_pending",
    "admin_flag",
    KIND_CATALOG_ORIENTATION,
)
ADJUDICATION_DECISIONS: tuple[str, ...] = ("confirm", "withdraw", "force_link", "defer")

#: 物化会消费的裁决族（落账即触发重建；其余族只记账）：``catalog_link``=覆写
#: 链本身（withdraw/force_link）；``catalog_orientation``=方向裁决（confirm=该场
#: 竞彩盘口/赛果帧与源T 顺序相反——名字判不出的换向，按换向归一）
MATERIALIZED_ADJUDICATION_KINDS: tuple[str, ...] = (
    KIND_CATALOG_LINK,
    KIND_CATALOG_ORIENTATION,
)


ORIENTATION_CONTRADICTION_MSG = "行自身名字与非对称比分均否认换向，禁止施加矛盾方向裁决"


class OrientationContradictionError(ValueError):
    """Raised when catalog_orientation=confirm contradicts row evidence."""


_SCORE_PAIR_RE = re.compile(r"^\s*(\d+)\s*[:\-]\s*(\d+)")


def _parse_score_pair(raw: object) -> tuple[int, int] | None:
    if not isinstance(raw, str):
        return None
    match = _SCORE_PAIR_RE.match(raw)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _safe_meta_dict(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        return {}
    return dict(loaded) if isinstance(loaded, dict) else {}


def _check_orientation_contradiction_row(
    row: sqlite3.Row,
    *,
    score_override: str | None = None,
    pool_order: str | None = None,
) -> tuple[bool, str | None]:
    if str(row["status"]) != STATUS_LINKED:
        return False, None
    meta = _safe_meta_dict(row["meta"])
    if bool(meta.get("orientation_conflict")):
        return True, ORIENTATION_CONTRADICTION_MSG
    effective_pool_order = (
        pool_order if pool_order is not None else meta.get("pool_order")
    )
    if (
        meta.get("orientation_swap")
        or meta.get("orientation_unknown")
        or meta.get("score_reversed")
        or effective_pool_order == "reversed"
    ):
        return False, None
    if str(row["score_check"] or "") == "ok":
        score_raw = (
            score_override
            or meta.get("jc_score")
            or meta.get("score")
            or meta.get("srct_score")
        )
        pair = _parse_score_pair(score_raw)
        if pair is not None and pair[0] != pair[1]:
            return True, ORIENTATION_CONTRADICTION_MSG
    return False, None


def _validate_adjudication_inputs(
    *,
    subject: str,
    kind: str,
    decision: str,
    reason: str,
    evidence_ref: str,
    decided_by: str,
) -> tuple[str, str, str, str]:
    clean_subject = subject.strip()
    clean_reason = reason.strip()
    clean_ref = evidence_ref.strip()
    clean_by = decided_by.strip()
    if not clean_subject:
        raise ValueError("裁决对象 subject 不能为空")
    if kind not in ADJUDICATION_KINDS:
        raise ValueError(f"非法裁决类型 kind: {kind}")
    if decision not in ADJUDICATION_DECISIONS:
        raise ValueError(f"非法裁决结论 decision: {decision}")
    if not clean_reason:
        raise ValueError("裁决理由 reason 不能为空")
    if not clean_ref:
        raise ValueError("证据出处 evidence_ref 不能为空")
    if not clean_by:
        raise ValueError("裁决人 decided_by 不能为空")
    return clean_subject, clean_reason, clean_ref, clean_by


def record_adjudication(  # noqa: PLR0913
    rconn: sqlite3.Connection,
    *,
    subject: str,
    kind: str,
    decision: str,
    reason: str,
    evidence_ref: str,
    decided_by: str,
    sid: str | None = None,
    supersedes: int | None = None,
    decided_at: str | None = None,
    score_override: str | None = None,
    pool_order: str | None = None,
) -> int:
    """
    落一条人工裁决（append-only；修订=新行 supersedes 旧行）。

    kind=``catalog_link`` 的 withdraw/force_link 与 ``catalog_orientation``
    的 confirm 由目录物化消费（覆写身份行 / 判定主客方向，随指纹触发
    重建）；金侧待裁（xg_pending/admin_flag）与复核族（settlement_conflict/
    dual_claim 的 confirm）只记账。spec §一
    「允许对错误人工裁决追加可追溯的修订」——旧行永不改删。
    """
    subject, reason, evidence_ref, decided_by = _validate_adjudication_inputs(
        subject=subject,
        kind=kind,
        decision=decision,
        reason=reason,
        evidence_ref=evidence_ref,
        decided_by=decided_by,
    )
    with atomic(rconn):
        if supersedes is not None:
            # 批 5 correctness F3：修订链良构——被修订行须同 subject 同 kind
            # （跨族/跨对象取代会无声摘除生效覆写且队列不复列）
            target = rconn.execute(
                "SELECT subject, kind FROM jc_identity_adjudications WHERE id = ?",
                (supersedes,),
            ).fetchone()
            if target is None:
                raise ValueError(f"supersedes 指向不存在的裁决行: {supersedes}")
            if str(target["subject"]) != subject or str(target["kind"]) != kind:
                target_desc = f"{target['subject']}/{target['kind']}"
                raise ValueError(
                    f"修订链须同 subject 同 kind"
                    f"（目标 {target_desc} ≠ {subject}/{kind}）"
                )
        if kind == KIND_CATALOG_ORIENTATION and decision == "confirm":
            # subject 录错会把一条正确的行判成换向（对称比分/无比分时没有任何信号）：
            # 对象须是身份面里已链的官方 ID，且不能与行自身证据矛盾（ADR-0012 / U6）
            linked = rconn.execute(
                "SELECT status, score_check, meta FROM jc_srct_catalog "
                "WHERE jc_match_id = ?",
                (subject,),
            ).fetchone()
            if linked is None or str(linked["status"]) != STATUS_LINKED:
                raise ValueError(f"方向裁决的对象须是身份面里已链的官方 ID: {subject}")
            blocked, block_reason = _check_orientation_contradiction_row(
                linked,
                score_override=score_override,
                pool_order=pool_order,
            )
            if blocked:
                raise OrientationContradictionError(
                    block_reason or ORIENTATION_CONTRADICTION_MSG
                )
        cur = rconn.execute(
            """
            INSERT INTO jc_identity_adjudications
                (subject, kind, decision, sid, reason, evidence_ref, decided_by,
                 decided_at, supersedes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                subject,
                kind,
                decision,
                sid.strip() if isinstance(sid, str) and sid.strip() else None,
                reason,
                evidence_ref,
                decided_by,
                decided_at or utc_now_iso(),
                supersedes,
            ),
        )
    if not cur.lastrowid:
        raise RuntimeError("jc_identity_adjudications INSERT 未产生 rowid")
    return int(cur.lastrowid)


def _active_rulings_for_subject(
    active_by_kind: Mapping[str, Mapping[str, sqlite3.Row]], subject: str
) -> dict[str, dict[str, Any]]:
    rulings: dict[str, dict[str, Any]] = {}
    for kind, subjects in active_by_kind.items():
        ruling = subjects.get(subject)
        if ruling is not None:
            rulings[kind] = {
                "id": int(ruling["id"]),
                "decision": str(ruling["decision"]),
                "reason": str(ruling["reason"]),
                "decided_by": str(ruling["decided_by"]),
                "decided_at": str(ruling["decided_at"]),
            }
    return rulings


def _resolved_pool_order(
    row: sqlite3.Row,
    meta: Mapping[str, Any],
    pool_orders: Mapping[str, Sequence[tuple[str, str]]] | None,
    pool_order_resolver: Callable[[str, str, Sequence[tuple[str, str]]], str] | None,
) -> str | None:
    subject = str(row["jc_match_id"])
    if pool_orders and pool_order_resolver is not None:
        pairs = pool_orders.get(subject, ())
        if pairs:
            verdict = pool_order_resolver(
                str(row["home_jc"] or ""), str(row["away_jc"] or ""), pairs
            )
            if verdict != "absent":
                return verdict
    raw = meta.get("pool_order")
    return str(raw) if raw is not None else None


def pending_live_score_sids(
    rconn: sqlite3.Connection, candidate_jc_ids: Collection[str]
) -> list[str]:
    """返回已有 uniform 完场分且目录未落定 score_check 亦无内嵌 srct_score 的 sid。"""
    if not candidate_jc_ids or not table_exists(rconn, "jc_srct_catalog"):
        return []
    return [
        str(row[0])
        for row in rconn.execute(
            """
            SELECT DISTINCT sid FROM jc_srct_catalog
            WHERE status = 'linked'
              AND sid IS NOT NULL
              AND COALESCE(score_check, '') NOT IN ('ok', 'mismatch')
              AND json_extract(meta, '$.srct_score') IS NULL
              AND jc_match_id IN (SELECT value FROM json_each(?))
            ORDER BY sid
            """,
            (json.dumps(sorted(set(candidate_jc_ids))),),
        ).fetchall()
        if row[0] is not None
    ]


def day_catalog_scores_by_sid(
    store: CorpusStore, sids: Collection[str]
) -> dict[str, tuple[int, int]]:
    """无锁读取银层 day_catalog Parquet 中指定 sid 集的完场比分。"""
    parquet_path = store.silver_path("srct", "day_catalog") / "data.parquet"
    return silver.read_parquet_sid_scores(parquet_path, sids)


def _live_score_evaluation(
    row: sqlite3.Row,
    meta: Mapping[str, Any],
    *,
    uniform_score: str | None,
    srct_scores: Mapping[str, tuple[int, int]] | None,
) -> tuple[str | None, bool, str | None]:
    raw_check = str(row["score_check"]) if row["score_check"] is not None else None
    score_reversed = bool(meta.get("score_reversed"))
    srct_raw = meta.get("srct_score")
    sid = str(row["sid"]) if row["sid"] is not None else None
    if srct_raw is None and sid and srct_scores and sid in srct_scores:
        hg, ag = srct_scores[sid]
        srct_raw = f"{hg}:{ag}"
    srct_str = str(srct_raw) if srct_raw is not None else None
    if (
        str(row["status"]) == STATUS_LINKED
        and (raw_check or "") not in ("ok", "mismatch")
        and uniform_score
        and srct_str
    ):
        ovr = _parse_score_pair(uniform_score)
        sp = _parse_score_pair(srct_str)
        if ovr is not None and sp is not None:
            swapped = bool(meta.get("orientation_swap"))
            expected = (sp[1], sp[0]) if swapped else sp
            if ovr == expected:
                raw_check = "ok"
            else:
                raw_check = "mismatch"
                mirrored = (sp if swapped else (sp[1], sp[0])) == ovr
                if mirrored:
                    score_reversed = True
    return raw_check, score_reversed, srct_str


def _is_reviewable_catalog_row(
    row: sqlite3.Row,
    meta: Mapping[str, Any],
    pool_order: str | None,
    *,
    effective_score_check: str | None = None,
    effective_score_reversed: bool = False,
    live_name_reversed: bool = False,
) -> bool:
    status = str(row["status"])
    if status in (STATUS_AMBIGUOUS, STATUS_MISS):
        return True
    if row["strict"] == 0:
        return True
    check_val = (
        effective_score_check
        if effective_score_check is not None
        else str(row["score_check"] or "")
    )
    if check_val == "mismatch":
        return True
    if pool_order == "reversed" or live_name_reversed:
        return True
    return bool(
        effective_score_reversed
        or meta.get("score_reversed")
        or meta.get("orientation_conflict")
        or meta.get("orientation_swap")
    )


def _live_srct_name_reversed(
    row: sqlite3.Row,
    *,
    subject: str,
    pool_order_resolver: Callable[[str, str, Sequence[tuple[str, str]]], str] | None,
    live_fixtures: Mapping[str, tuple[str, str]] | None,
) -> bool:
    live_pair = live_fixtures.get(subject) if live_fixtures else None
    if live_pair is None or pool_order_resolver is None:
        return False
    return bool(
        str(row["status"]) == STATUS_LINKED
        and row["home_srct"] is not None
        and row["away_srct"] is not None
        and pool_order_resolver(
            live_pair[0],
            live_pair[1],
            [(str(row["home_srct"]), str(row["away_srct"]))],
        )
        == "reversed"
    )


def _prepend_open_sale_reversed_items(
    items: list[dict[str, Any]],
    *,
    limit: int,
    active_by_kind: Mapping[str, Mapping[str, sqlite3.Row]],
    pool_orders: Mapping[str, Sequence[tuple[str, str]]] | None,
    pool_order_resolver: Callable[[str, str, Sequence[tuple[str, str]]], str] | None,
    unseen_live: Mapping[str, tuple[str, str]],
    score_lookup: Mapping[str, str] | None,
) -> int:
    if not (unseen_live and pool_orders and pool_order_resolver is not None):
        return 0
    extra_unruled = 0
    for subject, (home_fx, away_fx) in sorted(unseen_live.items(), reverse=True):
        pairs = pool_orders.get(subject, ())
        if not pairs or pool_order_resolver(home_fx, away_fx, pairs) != "reversed":
            continue
        active_rulings = _active_rulings_for_subject(active_by_kind, subject)
        if not active_rulings:
            extra_unruled += 1
        if len(items) >= limit:
            continue
        items.append(
            {
                "jc_match_id": subject,
                "sid": None,
                "league_jc": "",
                "league_srct": "",
                "season": "",
                "home_jc": home_fx,
                "away_jc": away_fx,
                "home_srct": None,
                "away_srct": None,
                "last_change_date": "",
                "kickoff_date": None,
                "status": "open_sale",
                "cause": "pool_order_reversed",
                "score_check": None,
                "strict": None,
                "pool_order": "reversed",
                "score_reversed": False,
                "orientation_swap": False,
                "orientation_conflict": False,
                "jc_score": score_lookup.get(subject) if score_lookup else None,
                "srct_score": None,
                "orientation_confirm_blocked": False,
                "orientation_block_reason": None,
                "active_rulings": active_rulings,
            }
        )
    return extra_unruled


def list_adjudication_queue(  # noqa: PLR0913 - 只读注入面覆盖名单序/双比分/在售场
    rconn: sqlite3.Connection,
    *,
    limit: int = 100,
    pool_orders: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    official_scores: Mapping[str, str] | None = None,
    uniform_scores: Mapping[str, str] | None = None,
    pool_order_resolver: Callable[[str, str, Sequence[tuple[str, str]]], str]
    | None = None,
    live_fixtures: Mapping[str, tuple[str, str]] | None = None,
    srct_scores: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[list[dict[str, Any]], bool, int, int]:
    """Return (items, catalog_present, catalog_total_rows, total_unruled)."""
    if not table_exists(rconn, "jc_srct_catalog"):
        return [], False, 0, 0
    catalog_total_rows = int(
        rconn.execute("SELECT COUNT(*) FROM jc_srct_catalog").fetchone()[0]
    )
    active_by_kind: dict[str, dict[str, sqlite3.Row]] = {}
    if table_exists(rconn, "jc_identity_adjudications"):
        active_by_kind = load_active_adjudications_by_kind(rconn)
    rows = rconn.execute(
        """
        SELECT jc_match_id, sid, league_jc, league_srct, season,
               home_jc, away_jc, home_srct, away_srct,
               last_change_date, kickoff_date, status, cause,
               score_check, strict, meta
        FROM jc_srct_catalog
        ORDER BY last_change_date DESC, jc_match_id DESC
        """
    ).fetchall()
    seen_subjects = {str(row["jc_match_id"]) for row in rows}
    unseen_live = (
        {k: v for k, v in live_fixtures.items() if k not in seen_subjects}
        if live_fixtures
        else {}
    )
    items: list[dict[str, Any]] = []
    # 在售未入目录的名单反序候选置顶，避免被历史积压 miss 行在 limit 处截断
    total_unruled = _prepend_open_sale_reversed_items(
        items,
        limit=limit,
        active_by_kind=active_by_kind,
        pool_orders=pool_orders,
        pool_order_resolver=pool_order_resolver,
        unseen_live=unseen_live,
        score_lookup=uniform_scores if uniform_scores is not None else official_scores,
    )
    live_scores = uniform_scores if uniform_scores is not None else official_scores
    for row in rows:
        subject = str(row["jc_match_id"])
        meta = _safe_meta_dict(row["meta"])
        pool_order = _resolved_pool_order(row, meta, pool_orders, pool_order_resolver)
        live_name_reversed = _live_srct_name_reversed(
            row,
            subject=subject,
            pool_order_resolver=pool_order_resolver,
            live_fixtures=live_fixtures,
        )
        score_override = official_scores.get(subject) if official_scores else None
        u_score = live_scores.get(subject) if live_scores else None
        eff_check, eff_reversed, srct_score = _live_score_evaluation(
            row, meta, uniform_score=u_score, srct_scores=srct_scores
        )
        if not _is_reviewable_catalog_row(
            row,
            meta,
            pool_order,
            effective_score_check=eff_check,
            effective_score_reversed=eff_reversed,
            live_name_reversed=live_name_reversed,
        ):
            continue
        active_rulings = _active_rulings_for_subject(active_by_kind, subject)
        if not active_rulings:
            total_unruled += 1
        if len(items) >= limit:
            continue
        blocked, block_reason = _check_orientation_contradiction_row(
            row, score_override=score_override, pool_order=pool_order
        )
        jc_score = (
            u_score or score_override or meta.get("jc_score") or meta.get("score")
        )
        items.append(
            {
                "jc_match_id": subject,
                "sid": str(row["sid"]) if row["sid"] is not None else None,
                "league_jc": str(row["league_jc"]),
                "league_srct": str(row["league_srct"]),
                "season": str(row["season"]),
                "home_jc": str(row["home_jc"]),
                "away_jc": str(row["away_jc"]),
                "home_srct": (
                    str(row["home_srct"]) if row["home_srct"] is not None else None
                ),
                "away_srct": (
                    str(row["away_srct"]) if row["away_srct"] is not None else None
                ),
                "last_change_date": str(row["last_change_date"]),
                "kickoff_date": (
                    str(row["kickoff_date"])
                    if row["kickoff_date"] is not None
                    else None
                ),
                "status": str(row["status"]),
                "cause": str(row["cause"]) if row["cause"] is not None else None,
                "score_check": eff_check,
                "strict": bool(row["strict"]) if row["strict"] is not None else None,
                "pool_order": pool_order,
                "score_reversed": eff_reversed,
                "orientation_swap": bool(meta.get("orientation_swap")),
                "orientation_conflict": bool(meta.get("orientation_conflict")),
                "jc_score": str(jc_score) if jc_score is not None else None,
                "srct_score": srct_score,
                "orientation_confirm_blocked": blocked,
                "orientation_block_reason": block_reason,
                "active_rulings": active_rulings,
            }
        )
    return items, True, catalog_total_rows, total_unruled


def list_adjudication_history(
    rconn: sqlite3.Connection, *, limit: int = 100
) -> list[dict[str, Any]]:
    """Return newest append-only adjudication records (never mutates/deletes)."""
    if not table_exists(rconn, "jc_identity_adjudications"):
        return []
    rows = rconn.execute(
        """
        SELECT id, subject, kind, decision, sid, reason, evidence_ref,
               decided_by, decided_at, supersedes
        FROM jc_identity_adjudications
        ORDER BY id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "subject": str(row["subject"]),
            "kind": str(row["kind"]),
            "decision": str(row["decision"]),
            "sid": str(row["sid"]) if row["sid"] is not None else None,
            "reason": str(row["reason"]),
            "evidence_ref": str(row["evidence_ref"]),
            "decided_by": str(row["decided_by"]),
            "decided_at": str(row["decided_at"]),
            "supersedes": int(row["supersedes"])
            if row["supersedes"] is not None
            else None,
        }
        for row in rows
    ]


def _active_adjudication_rows(
    rconn: sqlite3.Connection, kind: str | None
) -> list[sqlite3.Row]:
    """
    未被取代的裁决行（kind 可筛），按 (decided_at, id) 升序。

    生效裁决的查询单一出处：:func:`load_active_adjudications` 与
    :func:`load_active_adjudications_by_kind` 都从这一份行流取数——同一定序
    （后行胜出），不各写一份 SQL。
    """
    return rconn.execute(
        """
            SELECT a.* FROM jc_identity_adjudications a
            WHERE (? IS NULL OR a.kind = ?)
              AND NOT EXISTS (
                SELECT 1 FROM jc_identity_adjudications b
                WHERE b.supersedes = a.id
              )
            ORDER BY a.decided_at, a.id
            """,
        (kind, kind),
    ).fetchall()


def load_active_adjudications(
    rconn: sqlite3.Connection, *, kind: str | None = None
) -> dict[str, sqlite3.Row]:
    """
    Subject → 生效裁决（最新非被取代行；kind 可筛）。

    「被取代」=存在 supersedes 指向自身的后续行；同 subject 多行取
    decided_at 最新（并列取 id 大者——确定性）。消费口须按族筛
    （``kind='catalog_link'`` 取链覆写、``kind='catalog_orientation'`` 取
    方向裁决）——后落的别族行（含记账族 xg_pending/defer）不得遮蔽在先的
    生效裁决。不带 kind 的返回只是「该 subject 最新一条生效行」：同 subject
    的别族行会互相遮蔽，不能当已裁判定用；裁决队列的摘除口径走
    :func:`load_active_adjudications_by_kind`。
    """
    active: dict[str, sqlite3.Row] = {}
    for row in _active_adjudication_rows(rconn, kind):
        active[str(row["subject"])] = row  # 后行（序）胜出
    return active


def load_active_adjudications_by_kind(
    rconn: sqlite3.Connection,
) -> dict[str, dict[str, sqlite3.Row]]:
    """
    族 → {subject: 生效裁决}（裁决队列的摘除口径：每个族只看本族的生效行）。

    与 :func:`load_active_adjudications` 同一份查询、同一定序（decided_at
    最新、并列取 id 大者），只是不把同 subject 的别族行并成一条：后落的
    别族行（含记账族 xg_pending/defer）遮蔽不掉在先的生效裁决——否则已裁
    项会重新回到队列，而物化（同样按族取）照常施加。
    """
    by_kind: dict[str, dict[str, sqlite3.Row]] = {}
    for row in _active_adjudication_rows(rconn, None):
        by_kind.setdefault(str(row["kind"]), {})[str(row["subject"])] = row
    return by_kind


def _adjudication_anchor(rconn: sqlite3.Connection) -> str:
    """
    裁决通道活跃集锚（count/max-id/最后时刻——落账必变）。

    只计物化会消费的族（``MATERIALIZED_ADJUDICATION_KINDS``）；记账族落账
    不触发重建。
    """
    row = rconn.execute(
        "".join(
            (
                "SELECT count(*) AS n, coalesce(max(id), 0) AS max_id,",
                "       coalesce(max(decided_at), '') AS last_at",
                " FROM jc_identity_adjudications WHERE kind IN (",
                ",".join("?" for _ in MATERIALIZED_ADJUDICATION_KINDS),
                ")",
            )
        ),
        MATERIALIZED_ADJUDICATION_KINDS,
    ).fetchone()
    return f"{row['n']}:{row['max_id']}:{row['last_at']}"


def load_manual_variants(rconn: sqlite3.Connection) -> dict[str, set[str]]:
    """手动名变体（v10）：JC 名→源T 名集合（空表={}，零行为变化）。"""
    rows = rconn.execute(
        "SELECT jc_name, srct_name FROM jc_srct_manual_variants"
    ).fetchall()
    aliases: dict[str, set[str]] = {}
    for row in rows:
        aliases.setdefault(str(row["jc_name"]), set()).add(str(row["srct_name"]))
    return aliases


def record_manual_variant(
    rconn: sqlite3.Connection,
    *,
    jc_name: str,
    srct_name: str,
    evidence_ref: str,
    decided_by: str,
    note: str | None = None,
    decided_at: str | None = None,
) -> int:
    """
    落一条手动名变体（append-only；同名对重复落账拒绝——修订走删链重议）。

    消费口=目录物化的 pair_hits 别名展开（随 manual_variants_anchor 触发
    重建）；同族未来场次自然自动链。evidence_ref 指向判读证据包（LLM 波
    工件/人工考据）。自配对（jc==srct）拒绝：pair_hits 原名+别名全积会把
    同一 sid 计双、唯一判定假歧义（correctness F2）。
    """
    if jc_name == srct_name:
        raise ValueError(f"自配对变体无意义且致命中双计: {jc_name}")
    dup = rconn.execute(
        "SELECT 1 FROM jc_srct_manual_variants WHERE jc_name = ? AND srct_name = ?",
        (jc_name, srct_name),
    ).fetchone()
    if dup is not None:
        raise ValueError(
            f"变体对已存在（append-only 不重复落账）: {jc_name}={srct_name}"
        )
    cur = rconn.execute(
        """
        INSERT INTO jc_srct_manual_variants
            (jc_name, srct_name, evidence_ref, decided_by, decided_at, note)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            jc_name,
            srct_name,
            evidence_ref,
            decided_by,
            decided_at or utc_now_iso(),
            note,
        ),
    )
    rconn.commit()
    if not cur.lastrowid:
        raise RuntimeError("jc_srct_manual_variants INSERT 未产生 rowid")
    return int(cur.lastrowid)


def manual_variant_row(rconn: sqlite3.Connection, variant_id: int) -> dict[str, Any]:
    """单条变体回读（CLI 落账回显；ADR-0008 SQL 归属）。"""
    row = rconn.execute(
        "SELECT * FROM jc_srct_manual_variants WHERE id = ?", (variant_id,)
    ).fetchone()
    return dict(row) if row is not None else {}


def manual_variant_rows(rconn: sqlite3.Connection) -> list[dict[str, Any]]:
    """全量变体行（CLI --list 回显；ADR-0008 SQL 归属）。"""
    return [
        dict(row)
        for row in rconn.execute(
            "SELECT * FROM jc_srct_manual_variants ORDER BY id"
        ).fetchall()
    ]


def _manual_variants_anchor(rconn: sqlite3.Connection) -> str:
    """手动变体表锚（count/max-id/最后时刻——落账必变，触发重建）。"""
    row = rconn.execute(
        """
        SELECT count(*) AS n, coalesce(max(id), 0) AS max_id,
               coalesce(max(decided_at), '') AS last_at
        FROM jc_srct_manual_variants
        """
    ).fetchone()
    return f"{row['n']}:{row['max_id']}:{row['last_at']}"


#: _face_row 行序的裁决消费位（18 列 v1 形状；strict 插 16 位后）
_ROW_SID, _ROW_METHOD, _ROW_TIER, _ROW_STATUS, _ROW_CAUSE = 1, 11, 12, 13, 14
_ROW_META = 16


def _forced_outcome(adj: sqlite3.Row) -> LinkOutcome:
    """force_link 先置生效的人工链 outcome（单一行形状事实源）。"""
    return LinkOutcome(
        STATUS_LINKED,
        sid=str(adj["sid"]),
        method="manual_adjudicated",
        meta_extra={"adjudication_id": int(adj["id"])},
    )


#: 随链撤除一并剥除的方向标记（撤掉的链不得再带着方向/换向的结论）
_ORIENTATION_META_KEYS = (
    "league_free",
    META_REVERSED_NEUTRAL,
    META_STAGE_FAMILY,
    META_LEAGUE_FAMILY,
    "orientation_swap",
    "orientation_unknown",
    "score_reversed",
    "orientation_adjudicated",
    "orientation_conflict",
)


def _apply_adjudication(
    row: tuple[Any, ...], strict: int | None, adj: sqlite3.Row
) -> tuple[tuple[Any, ...], int | None]:
    """
    生效裁决覆写身份行（只有 kind=catalog_link 在这里动行）。

    方向裁决 catalog_orientation 在 ``_face_row`` 建行时已消费；其余 kind
    只记账。

    withdraw → miss（cause=adjudication_withdrawn）：sid 摘除且目标侧
    事实（home/away/kickoff/score_check/method/tier）与方向标记一并剥除
    ——miss 行不得携带已撤链路的比对结果（correctness F-B）。force_link → linked
    （method=manual_adjudicated / tier=manual / strict=1——人工裁决恒可入
    严格消费，spec §一「尊重人工覆盖」）；行本身已由物化循环的先置生效
    （``_forced_outcome``）按裁决 sid 建出，此处只补 tier/strict 与记账。
    meta 追加裁决溯源（adjudication_id），原 meta 键保留（withdraw 另剥
    league_free 与方向标记——都是被撤链路的解析结果）。
    """
    if str(adj["kind"]) != KIND_CATALOG_LINK:
        return row, strict
    decision = str(adj["decision"])
    mutable = list(row)
    meta = json.loads(str(mutable[_ROW_META]) or "{}")
    meta["adjudication_id"] = int(adj["id"])
    if decision == "withdraw":
        mutable[_ROW_SID] = None
        # 行序：home_srct(7), away_srct(8), kickoff_date(10), method(11),
        # tier(12), score_check(15)
        for col in (7, 8, 10, 11, 12, 15):
            mutable[col] = None
        for key in _ORIENTATION_META_KEYS:
            meta.pop(key, None)
        mutable[_ROW_STATUS] = STATUS_MISS
        mutable[_ROW_CAUSE] = "adjudication_withdrawn"
        mutable[_ROW_META] = json.dumps(meta, ensure_ascii=False)
        return tuple(mutable), None
    if decision == "force_link" and adj["sid"]:
        mutable[_ROW_SID] = str(adj["sid"])
        mutable[_ROW_METHOD] = "manual_adjudicated"
        mutable[_ROW_TIER] = "manual"
        mutable[_ROW_STATUS] = STATUS_LINKED
        mutable[_ROW_CAUSE] = None
        mutable[_ROW_META] = json.dumps(meta, ensure_ascii=False)
        return tuple(mutable), 1
    return row, strict  # confirm/defer/无 sid 的 force_link：只记账不动行


def _link_confirmed_at(
    previous: tuple[str | None, int | None, str | None] | None,
    row: tuple[Any, ...],
    strict: int | None,
    built_at: str,
) -> str | None:
    """
    链接确认生效时刻（续修批 2）。

    linked ∧ strict=1 才有；指向与 strict 同上一版一致的链保留既有时刻
    （单纯重建不重置），否则自本次构建起算。
    """
    if row[_ROW_STATUS] != STATUS_LINKED or strict != 1:
        return None
    if previous is not None and previous[0] == row[_ROW_SID] and previous[2]:
        return previous[2]
    return built_at


def _uniform_finals_anchor(
    uniform_finals: Mapping[int, tuple[int, int]] | None,
) -> str:
    """官方完场证内容锚（票 16 指纹成分；空 map=v1 桥路径空串不扰动）。"""
    if not uniform_finals:
        return ""
    return hashlib.sha256(
        json.dumps(sorted(uniform_finals.items())).encode()
    ).hexdigest()


def _cross_label_gate(
    match: JcMatch, index: UniverseIndex, outcome: LinkOutcome
) -> LinkOutcome:
    """
    跨标签门（v10）：跨标签链须有登记表+阶段证据才保留。

    链的目标行与竞彩标签归一后不同赛事时，证据取 :func:`cross_label_verified`。
    通过=原样返回，登记表内的跨标签链另留 ``meta.league_family``（关系名）；
    不通过=降为 ambiguous（``cross_label_unverified``，候选进 meta 供裁决）。
    同标签链、非 linked 结果原样返回。
    """
    if outcome.status != STATUS_LINKED or not outcome.sid:
        return outcome
    target = index.by_sid.get(outcome.sid)
    if target is None:
        return outcome
    verified, relation = cross_label_verified(match.league_jc, target)
    if not verified:
        return LinkOutcome(
            STATUS_AMBIGUOUS,
            candidates=(outcome.sid,),
            cause=CAUSE_CROSS_LABEL_UNVERIFIED,
        )
    if relation == "same_label":
        return outcome
    return replace(
        outcome, meta_extra={**(outcome.meta_extra or {}), META_LEAGUE_FAMILY: relation}
    )


def _cross_label_notes(
    index: UniverseIndex, match: JcMatch, sids: tuple[str, ...]
) -> list[dict[str, Any]]:
    """跨标签门拦下的候选证据行（sid / 两侧标签 / 源T stage / 位移 / 未通过原因）。"""
    notes: list[dict[str, Any]] = []
    for sid in sids:
        target = index.by_sid.get(sid)
        if target is None:
            continue
        _verified, reason = cross_label_verified(match.league_jc, target)
        notes.append(
            {
                "sid": sid,
                "league_jc": match.league_jc,
                "league_srct": target.league,
                "stage": target.stage,
                "drift_days": _drift_days(match, target),
                "reason": reason,
            }
        )
    return notes


def _row_with_rulings(
    match: JcMatch,
    index: UniverseIndex,
    outcome: LinkOutcome,
    built_at: str,
    harvest: Mapping[int, dict[str, set[str]]] | None,
    *,
    ruling: sqlite3.Row | None,
    adj: sqlite3.Row | None,
) -> tuple[tuple[Any, ...], int | None, bool]:
    """
    建行并施加两族生效裁决 → (行, strict, 是否有裁决实际改动了行)。

    只计实际改行的裁决（批 5 correctness F7：无 sid 的 force_link 是记账
    no-op；名字已判反序时方向裁决只是背书）——``adjudicated_rows`` 是行数。
    跨标签门（v10）施加在**非强制链**上：force_link 是人工裁决，不被门改写。
    """
    touched = False
    # force_link 目标先于行构建生效（票 09 重接）：只换 sid 的后置覆写
    # 会把 league/home/away/kickoff/score_check 留在旧 sid 的值上——
    # 撤链重接 14 mid 全踩此坑（score_check 陈旧 mismatch 污染真冲突账）。
    # sid 缺于 universe 时 _face_row 的 target=None 路径自然置空目标侧
    # 列（league_srct 落 JC 标签兜底，schema NOT NULL）。
    forced = adj is not None and str(adj["decision"]) == "force_link" and adj["sid"]
    if forced:
        outcome = _forced_outcome(adj)  # type: ignore[arg-type]
    else:
        outcome = _cross_label_gate(match, index, outcome)
    row = _face_row(match, index, outcome, built_at, harvest=harvest, ruling=ruling)
    target = index.by_sid.get(outcome.sid or "") if outcome.sid else None
    if ruling is not None and target is not None:
        touched = _orient(match, target, index, harvest, ruling)[2]
    # v1 行序（_face_row 18 列）：…tier(12), status(13), cause(14),
    # score_check(15), meta(16), built_at(17) → strict 插在 score_check 后
    strict: int | None = None
    if outcome.status == STATUS_LINKED:
        extra = outcome.meta_extra or {}
        strict = _strict_flag(
            row[12],  # tier
            row[15],  # score_check
            league_free=bool(extra.get("league_free")),
            alias_matched=bool(extra.get("alias_matched")),
            reversed_neutral=outcome.reversed,
            family_probe=outcome.probed,
            league_family_ok=META_LEAGUE_FAMILY in extra,
        )
    if adj is not None:
        before = (row, strict)
        row, strict = _apply_adjudication(row, strict, adj)
        touched = touched or (row, strict) != before
    return row, strict, touched


def materialize_jc_srct_catalog(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    *,
    uniform_finals: Mapping[int, tuple[int, int]] | None = None,
    now: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """
    物化 v2 目录身份面（研究库 ``jc_srct_catalog`` 三表；v1 桥不动）。

    与 v1 的语义差（spec §一批 1）：

    - universe = day_catalog（无 CorpusScope 过滤）+ JC 全部联赛
      （改名词表 ``JC_LEAGUE_TO_CATALOG`` + 直名原样）；
    - ``strict`` 列（story 7 防线所在层）：联赛门内 tier1/2 双侧直链
      恒 1；league_free 兜底与 tier3/4 派生链（含派生别名回放——循环
      自证的可能路径）须 score_check=ok（结算比分独立佐证）才 1，否则
      0=候选（历史状态保留、严格消费禁入）。

    v10 跨标签门：目标行标签与竞彩标签归一后不同的链，须在赛事族登记表内
    且阶段相符才落链——登记表内的 league_free 直链以登记表替代比分作独立
    佐证（比分不符仍不放行）；表外挂 ``cross_label_unverified``（ambiguous）。
    阶段族探针把中立场同序/互倒的阶段行按登记表链上（strict 仍须比分相符）。

    增量纪律同 v1（指纹 noop / degraded 不清面 / 整跑一事务）。增量边界声明
    也同 v1 三条——bronze 缺席、bronze 在位却读成空面（票 10：崩溃留下的
    0 字节文件锚是 ``"0:mtime"`` 这样的非空串，Bronze 护栏不触发；「面空」
    看**读出的面** ``load_jc_catalog_face`` 的 ``face``——Bronze 有行但全部
    不可入面同样算空面，这种重建一样把旧面清成零行）、全集读空，旧面非空
    时都 degraded 零动作不清旧面，首跑照常建面；这里的「全集读空」只看
    ``full_universe``。
    ``scoped_universe`` 不算读空：它是按**本轮 JC 面**的目标联赛从全集切出来
    的派生子集，不是另一次读取，切出空集是语料的正当内容形态（JC 联赛在
    目录里零行=逐场 ``league_absent``），不是读失败；且全量层独立承重——
    ①②④ 的名字键建在全量层上，词表层为空时 league_free 链照样解析。若把
    词表层为空也算读空，只有 league_free 链的面自首建起就被冻结（旧面非
    空，每轮降级）。目录非空而 JC 联赛全缺，重建如实反映内容，不归此护栏。

    三道护栏的原因优先级：Bronze 锚 → JC 面内容 → 全集，同拍同时成立时只报
    最靠前的一条。这里的 Bronze 与目录都先读完再判，三道护栏同处一处、按此
    序排，返回之前没有任何写入。撕裂的 gzip 尾在读取时抛 ``EOFError``（读
    失败，发生在事务之外，本就不写库），不归这些护栏。

    首跑的资格在写事务内复查：事务外判「旧面为空」读到的是**已提交快照**，并发
    的另一次物化可能刚在这中间建好非空面（它提交之前这里读到的仍是空）——
    拿到写锁后旧面已非空即回滚、按 degraded 返回（零动作，原因=首跑时记下的
    那条读空），仍为空才按首跑建；否则等它提交后这一拍会把刚建好的真面清掉。
    输入健康时不多这一次查询；noop 返回得更早，不受影响。
    """
    built_at = now or utc_now_iso()
    if duck_con is None:
        return _degraded(FACE_VERSION_V2, mapping.BRIDGE_UNAVAILABLE, built_at)
    # 指纹 TOCTOU（correctness F3）：锚在 bronze 读取**之前**取——v1 同序。
    # 读取途中若有追加，存档锚=旧值，下一轮锚不匹配→重建收敛（宁可多建
    # 一次，不 noop 陈旧面）。
    anchor = store.bronze_anchor(JC_PROVIDER, JC_SP_DATASET)
    load = load_jc_catalog_face(store, uniform_finals)
    face = load.face
    target_leagues = {lg for match in face for lg in match.league_targets}
    full_universe, scoped_universe = load_catalog_universe(
        duck_con, leagues=target_leagues
    )
    index = UniverseIndex.build_split(iter(full_universe), iter(scoped_universe))
    # v10 手动名变体注入。锚先于读取（correctness F1，同 bronze 锚纪律）：
    # 读后取锚会把读取窗口后落账的变体认证为已消费→下轮 noop 陈旧面。
    manual_variants_anchor = _manual_variants_anchor(rconn)
    index.aliases = load_manual_variants(rconn)
    # 三道护栏同处一处、按优先级排，同一形：输入读空 ∧ 旧面非空 ⇒ degraded 零
    # 动作、不清旧面；``force`` 不越过（各道的含义、「只判读得出但为空」「词表
    # 层为空不算读空」见 docstring）。``face`` / ``full_universe`` 就是上面那两次
    # 读取的结果，这里只做判断，读取与取锚的次序不动。旧面为空=首跑，照常建面
    # ——记下读空的输入 ``empty_input``，首跑的资格到写事务里才复查（见
    # docstring「首跑的资格」与 ``_assert_first_run``）。
    empty_input = _first_reason(
        (not anchor, DEGRADED_BRONZE_MISSING),
        (not face, DEGRADED_JC_FACE_EMPTY),
        (not full_universe, DEGRADED_UNIVERSE_EMPTY),
    )
    if empty_input is not None and _face_has_rows(rconn, "jc_srct_catalog"):
        return _degraded(FACE_VERSION_V2, empty_input, built_at)
    fingerprint = _input_fingerprint(
        anchor,
        full_universe,
        _max_kickoff(duck_con, "day_catalog"),
        face_version=FACE_VERSION_V2,
        adjudication_anchor=_adjudication_anchor(rconn),
        manual_variants_anchor=manual_variants_anchor,
        uniform_finals_anchor=_uniform_finals_anchor(uniform_finals),
    )
    if not force:
        noop = _noop_report(
            rconn, fingerprint, built_at, state_table="jc_srct_catalog_state"
        )
        if noop is not None:
            return noop

    overrides = load_active_adjudications(rconn, kind=KIND_CATALOG_LINK)
    rulings = load_active_adjudications(rconn, kind=KIND_CATALOG_ORIENTATION)
    resolver = _Resolver(index, _jc_lexicon(face), JC_LEAGUE_FAMILIES)
    outcomes = _resolve_all(resolver, face)
    # 定向看匹配器实际用到的身份：人工变体 ∪ 本轮链接收获的变体对（按球队 ID 锚定）
    harvest = resolver.variants_snapshot()
    # 续修批 2：上一版每个官方 ID 的 (sid, strict, 确认时刻)——指向与 strict
    # 不变的链保留确认生效时刻，单纯重建不重置
    prior_confirmed: dict[str, tuple[str | None, int | None, str | None]] = {
        str(row["jc_match_id"]): (row["sid"], row["strict"], row["confirmed_at"])
        for row in rconn.execute(
            "SELECT jc_match_id, sid, strict, confirmed_at FROM jc_srct_catalog"
        )
    }

    payload: list[tuple[Any, ...]] = []
    adjudicated_ids: set[str] = set()  # 被生效裁决实际改动的官方 ID
    for match in face:
        row, strict, touched = _row_with_rulings(
            match,
            index,
            outcomes[match.match_id],
            built_at,
            harvest,
            ruling=rulings.get(match.match_id),
            adj=overrides.get(match.match_id),
        )
        if touched:
            adjudicated_ids.add(match.match_id)
        payload.append(
            (
                *row[:16],
                strict,
                *row[16:],
                _link_confirmed_at(
                    prior_confirmed.get(match.match_id), row, strict, built_at
                ),
            )
        )
    variants = resolver.variants_rows()
    try:
        with atomic(rconn):
            _assert_first_run(rconn, "jc_srct_catalog", empty_input)
            rconn.execute("DELETE FROM jc_srct_catalog")
            rconn.execute("DELETE FROM jc_srct_catalog_variants")
            rconn.executemany(
                """
                INSERT INTO jc_srct_catalog (
                    jc_match_id, sid, league_jc, league_srct, season,
                    home_jc, away_jc, home_srct, away_srct,
                    last_change_date, kickoff_date, method, tier, status, cause,
                    score_check, strict, meta, built_at, confirmed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
            rconn.executemany(
                """
                INSERT INTO jc_srct_catalog_variants (
                    jc_team_id, jc_name, srct_name, via_methods, built_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (team_id, jc_name, srct_name, via, built_at)
                    for team_id, jc_name, srct_name, via in variants
                ],
            )
            report = alignment_account(
                rconn, table="jc_srct_catalog", face_version=FACE_VERSION_V2
            )
            report.update(
                {
                    "face_version": FACE_VERSION_V2,
                    "mode": "build",
                    "jc_rows": {
                        "bronze_matches": load.bronze_sids,
                        "in_face": len(face),
                        "out_of_scope": load.out_of_scope,
                        "skipped": load.skipped,
                        "uniform_settled": sum(
                            1 for m in face if m.settle_evidence == "uniform"
                        ),
                    },
                    "universe_rows": len(full_universe),
                    "universe_scoped_rows": len(scoped_universe),
                    "variants": len(variants),
                    "adjudicated_rows": len(adjudicated_ids),
                    "built_at": built_at,
                }
            )
            stats_json = json.dumps(report, ensure_ascii=False)
            rconn.execute(
                """
                INSERT INTO jc_srct_catalog_state (
                    id, input_fingerprint, last_run_at, last_build_at, stats)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    input_fingerprint = excluded.input_fingerprint,
                    last_run_at = excluded.last_run_at,
                    last_build_at = excluded.last_build_at,
                    stats = excluded.stats
                """,
                (fingerprint, built_at, built_at, stats_json),
            )
    except _FirstRunOvertaken as exc:
        # 拿到写锁时旧面已非空——并发的另一次物化刚建好了面：回滚（零动作），
        # 不拿空输入清它，按首跑时记下的那条读空原因降级
        logger.warning("jc-srct-catalog 首跑让位：旧面已被并发物化建起（{}）", exc)
        return _degraded(FACE_VERSION_V2, str(exc), built_at)
    logger.info(
        "jc-srct-catalog 重建：{} 场（链 {} / strict {} / 挂 {}），universe {}",
        len(face),
        report["linked"],
        report.get("strict_linked"),
        report["miss"],
        len(full_universe),
    )
    return report


# ---------------------------------------------------------------------------
# 对平报告（批 1）：v2 面 × 冻结基线逐 ID 对账


#: 审计钉的日职三场（spec 验收面「可恢复的圈外身份」；sid 逐钉核对）
JLEAGUE_PINS: dict[str, str] = {
    "2033323": "2701852",
    "2033324": "2701847",
    "2033325": "2701849",
}


def catalog_face_sids(rconn: sqlite3.Connection) -> dict[str, str]:
    """
    v2 面 linked 读口（jc_match_id → sid）。

    运行面一致性对账用（ADR-0008：表 SQL 归本模块，mapping 侧不得直查）。
    """
    return {
        str(row["jc_match_id"]): str(row["sid"])
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid FROM jc_srct_catalog
            WHERE status = 'linked' AND sid IS NOT NULL
            """
        )
    }


def catalog_state(rconn: sqlite3.Connection) -> dict[str, Any]:
    """研究库身份面状态（面版本/最近构建与运行时刻）——供应链水位供入。"""
    row = rconn.execute(
        """
        SELECT last_build_at, last_run_at, stats FROM jc_srct_catalog_state WHERE id = 1
        """
    ).fetchone()
    if row is None:
        return {}
    stats = _as_dict(json.loads(str(row["stats"])) if row["stats"] else {})
    return {
        "face_version": str(stats.get("face_version") or ""),
        "built_at": str(row["last_build_at"]),
        "last_run_at": str(row["last_run_at"]),
    }


def catalog_rows(rconn: sqlite3.Connection) -> dict[str, tuple[Any, ...]]:
    """身份面逐 ID 结果：官方 ID → (sid, 状态, strict, 比分核对, 确认生效时刻)。"""
    return {
        str(row["jc_match_id"]): (
            row["sid"],
            row["status"],
            row["strict"],
            row["score_check"],
            row["confirmed_at"],
        )
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid, status, strict, score_check, confirmed_at
            FROM jc_srct_catalog
            """
        )
    }


@dataclass(frozen=True)
class CatalogEvidence:
    """v2 面一行的判定用字段（具名；取代按表列序的位置读法）。"""

    match_id: str
    sid: str | None
    league_jc: str
    league_srct: str
    last_change_date: str
    status: str | None
    cause: str | None
    score_check: str | None
    strict: int | None


@dataclass(frozen=True)
class OfficialFinal:
    """竞彩官方档案里一场的终态（整票结算只认它；源T 比分不顶替）。"""

    match_id: str
    home_goals: int | None
    away_goals: int | None
    void: bool
    settled: bool
    status: str | None  # sectionsNo999 原串（非数字比分时=官方状态词）


def official_finals(store: CorpusStore) -> dict[str, OfficialFinal]:
    """
    Bronze 竞彩档案逐场的官方终态（latest-per-matchId 后行胜出）。

    流式读，每场只留四个字段。

    ``settled``=官方开奖已发布（``matchResultList`` 有 combination）；未开奖时的
    数字比分是赛中动态截面，不给比分（home/away=None）——整票结算留 open，
    不拿截面当终场。无效/取消场 ``void=True``。
    """
    latest: dict[str, OfficialFinal] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        row = _as_dict(json.loads(line))
        payload = _as_dict(row.get("payload"))
        status = _get_str(payload, "sectionsNo999").strip() or None
        home = away = None
        if status is not None and ":" in status:
            left, _, right = status.partition(":")
            if left.strip().isdigit() and right.strip().isdigit():
                home, away = int(left), int(right)
        cancel = payload.get("isCancel")
        latest[str(row["sid"])] = OfficialFinal(
            match_id=str(row["sid"]),
            home_goals=home if jc_result_published(payload) else None,
            away_goals=away if jc_result_published(payload) else None,
            void=home is None or (isinstance(cancel, int) and cancel != 0),
            settled=jc_result_published(payload),
            status=status,
        )
    return latest


def catalog_evidence(rconn: sqlite3.Connection) -> dict[str, CatalogEvidence]:
    """v2 面逐官方 ID 的判定用字段（覆盖审计/漏斗用；SQL 归本模块）。"""
    out: dict[str, CatalogEvidence] = {}
    for row in rconn.execute(
        """
        SELECT jc_match_id, sid, league_jc, league_srct, last_change_date,
               status, cause, score_check, strict
        FROM jc_srct_catalog
        """
    ):
        out[str(row["jc_match_id"])] = CatalogEvidence(
            match_id=str(row["jc_match_id"]),
            sid=None if row["sid"] is None else str(row["sid"]),
            league_jc=str(row["league_jc"] or ""),
            league_srct=str(row["league_srct"] or ""),
            last_change_date=str(row["last_change_date"] or ""),
            status=None if row["status"] is None else str(row["status"]),
            cause=None if row["cause"] is None else str(row["cause"]),
            score_check=None if row["score_check"] is None else str(row["score_check"]),
            strict=None if row["strict"] is None else int(row["strict"]),
        )
    return out


def catalog_direct_pairs(
    conn: sqlite3.Connection, sids: list[str]
) -> list[tuple[str, str]]:
    """Exact development aliases in scope, excluding conflicts and reversed events."""
    rows = conn.execute(
        """
        SELECT jc_match_id,sid FROM jc_srct_catalog
        WHERE status='linked' AND strict=1 AND sid IN (SELECT value FROM json_each(?))
          AND NOT coalesce(json_extract(meta,'$.orientation_swap'),0)
          AND score_check!='mismatch'
    """,
        (json.dumps(sids),),
    )
    return [(str(mid), str(sid)) for mid, sid in rows]


def catalog_strict_links(rconn: sqlite3.Connection) -> dict[str, str]:
    """v2 面 strict 已链行（官方 ID → 源T sid）；严格消费面的单一出处之一。"""
    return {
        str(row["jc_match_id"]): str(row["sid"])
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid FROM jc_srct_catalog
            WHERE status = 'linked' AND strict = 1 AND sid IS NOT NULL
            """
        )
    }


def catalog_id_set(rconn: sqlite3.Connection) -> set[str]:
    """身份面全部官方 ID 集（日账按集合核对处置，不用总数相减）。"""
    return {
        str(row[0]) for row in rconn.execute("SELECT jc_match_id FROM jc_srct_catalog")
    }


def bronze_id_sets(store: CorpusStore) -> dict[str, Any]:
    """
    JC SP bronze（latest-per-matchId）的身份对账集合（日账输入，流式读）。

    ``ids``=全部官方 ID；``skipped``=面构建器合法跳过的行（无 oddsHistory /
    无玩法日期 / 无球队 ID——有处置账无面行，判据同 ``_face_eligible``）；
    ``by_play``=各玩法有清单的 ID 集（待同步核对的 bronze 侧）；
    ``first_seen``=各 ID 最早入库时刻（本机首见，正常待同步保留它）。
    """
    latest: dict[str, dict[str, Any]] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        parsed: object = json.loads(line)
        if not isinstance(parsed, dict):
            continue
        row = cast("dict[str, Any]", parsed)
        sid = _get_str(row, "sid")
        if not sid:
            continue
        payload = _as_dict(row.get("payload"))
        odds = _as_dict(payload.get("oddsHistory"))
        fetched = _get_str(row, "fetched_at")
        prior = latest.get(sid)
        first_seen = min(
            (t for t in (fetched, prior["first_seen"] if prior else "") if t),
            default="",
        )
        latest[sid] = {
            "first_seen": first_seen,
            "skip": _face_eligible(odds) is None,
            "plays": tuple(play for play in _PLAYTYPE_LISTS if odds.get(play)),
            "last_change": _last_change_date(odds) or "",
        }
    return {
        "last_change": {sid: r["last_change"] for sid, r in latest.items()},
        "ids": set(latest),
        "skipped": {sid for sid, r in latest.items() if r["skip"]},
        "by_play": {
            play: {sid for sid, r in latest.items() if f"{play}List" in r["plays"]}
            for play in (name.removesuffix("List") for name in _PLAYTYPE_LISTS)
        },
        "first_seen": {sid: r["first_seen"] for sid, r in latest.items()},
    }


def catalog_identity(
    rconn: sqlite3.Connection, jc_match_id: str, *, as_of: str | None = None
) -> str | None:
    """
    研究面已确认 sid 读口（strict=1），``as_of`` 判时点资格。

    锚前身份尚未确认的场在当时读口保持待核（返回 None）；事后同场查询
    （缺省）可用晚到的确认。
    """
    row = rconn.execute(
        " ".join(
            (
                "SELECT sid, confirmed_at FROM jc_srct_catalog",
                "WHERE jc_match_id = ? AND status = 'linked' AND strict = 1",
            )
        ),
        (jc_match_id,),
    ).fetchone()
    if row is None or not row["confirmed_at"]:
        return None
    if as_of is not None and str(row["confirmed_at"]) > as_of:
        return None
    return str(row["sid"]) if row["sid"] else None


def unaccounted_miss_rows(rconn: sqlite3.Connection) -> int:
    """
    未处置 miss/ambiguous 行数（票 15 预警门：100% 处置纪律）。

    每个未链官方 ID 必须有具名去向（裁决账 catalog_link 行——none-confirm
    的根因、withdraw 的撤链、force_link 的终链）；此数 >0 = 出现了无根因
    账面的缺口 → observe 日门红+晨检告警。新 miss 自然从此门进来。

    两类不计（勿虚警）：(a) 待源窗——anchor（kickoff 否则 last_change）晚
    于今日 ``PENDING_SOURCE_DAYS`` 前的行，源侧日页（赛后归档制 + 采集
    LAG）物理上还不可能到，是待收编非缺口；过窗仍 miss 即计入。(b) 生效
    裁决=defer——待定账（早误处置的撤回落点），过窗仍 miss 重新计数入红。
    """
    return int(
        rconn.execute(
            """
            SELECT count(*) FROM jc_srct_catalog c
            WHERE c.status IN ('miss', 'ambiguous')
              AND date(coalesce(c.kickoff_date, c.last_change_date))
                  <= date('now', ?)
              AND NOT EXISTS (
                  SELECT 1 FROM jc_identity_adjudications a
                  WHERE a.subject = c.jc_match_id AND a.kind = 'catalog_link'
                    AND a.decision <> 'defer'
                    AND NOT EXISTS (
                        SELECT 1 FROM jc_identity_adjudications b
                        WHERE b.supersedes = a.id))
            """,
            (f"-{PENDING_SOURCE_DAYS} days",),
        ).fetchone()[0]
    )


def catalog_disposal_counts(rconn: sqlite3.Connection) -> dict[str, int]:
    """
    面处置账（批 5 观测面日门分母）：面行数 + 构建账 skipped。

    skipped=装载器合法跳过行（无 oddsHistory 等的空响应——有处置账、无
    面行）；新 ID 处置差额 = bronze 场数 − face − skipped。
    """
    face = int(rconn.execute("SELECT count(*) FROM jc_srct_catalog").fetchone()[0])
    skipped = 0
    row = rconn.execute(
        "SELECT stats FROM jc_srct_catalog_state WHERE id = 1"
    ).fetchone()
    if row is not None:
        try:
            stats = json.loads(str(row["stats"]) or "{}")
            skipped = int(stats.get("jc_rows", {}).get("skipped", 0))
        except ValueError:
            skipped = 0
    return {"face_mids": face, "skipped_mids": skipped}


def adjudication_row(rconn: sqlite3.Connection, adj_id: int) -> dict[str, Any]:
    """单条裁决账回读（CLI 落账回显；ADR-0008 SQL 归属）。"""
    row = rconn.execute(
        "SELECT * FROM jc_identity_adjudications WHERE id = ?", (adj_id,)
    ).fetchone()
    return dict(row) if row is not None else {}


def catalog_detail_rows(
    rconn: sqlite3.Connection,
) -> Iterator[sqlite3.Row]:
    """v2 面逐 ID 明细读口（对平报告 detail 导出用；列序=表列序）。"""
    return rconn.execute(
        """
        SELECT jc_match_id, sid, league_jc, league_srct, season,
               home_jc, away_jc, home_srct, away_srct, last_change_date,
               kickoff_date, method, tier, status, cause, score_check, strict
        FROM jc_srct_catalog ORDER BY jc_match_id
        """
    )


_LINKED_CHECK_GROUPS = {
    "mismatch": "linked_score_mismatch_88",
    "unavailable": "linked_score_unavailable_17",
}
_MISS_CAUSE_GROUPS = {
    CAUSE_LEAGUE_ABSENT: "league_absent_2053",
    CAUSE_LEAGUE_DAY_EMPTY: "league_day_empty_314",
    CAUSE_NAME_UNRESOLVED: "name_unresolved_338",
}


def _old_group(baseline: list[object], league_jc: str | None) -> str | None:
    """基线行 → 旧组名（spec 七项圈内去向 + 圈外；None=不可归类）。"""
    status = baseline[3]
    if status == STATUS_LINKED:
        return _LINKED_CHECK_GROUPS.get(str(baseline[5]), "linked_ok")
    if status == STATUS_MISS:
        return _MISS_CAUSE_GROUPS.get(str(baseline[6]), "miss_other")
    if status is None:
        if league_jc is None:
            return None  # face 缺席（bronze 收缩防御路径），不进交叉账
        return (  # 圈内 34 vs 旧圈外 39,514
            "not_in_bridge_in_scope"
            if league_jc in JC_LEAGUE_TO_SCOPE
            else "out_of_v1_scope"
        )
    return "ambiguous_other"


def _bump_sweden(
    row: sqlite3.Row, sweden: dict[str, Any], sweden_sids: set[str]
) -> None:
    """瑞典超交集段：league_jc=瑞超 的逐 ID 去向 + 逐项清单（spec 证据面）。"""
    sweden["jc_ids"] += 1
    status = str(row["status"])
    entry: dict[str, object] = {"jc_match_id": str(row["jc_match_id"])}
    if status == STATUS_LINKED and row["sid"]:
        sweden["linked"] += 1
        sweden_sids.add(str(row["sid"]))
        if row["tier"] in sweden["by_tier"]:
            sweden["by_tier"][str(row["tier"])] += 1
        entry.update(
            sid=str(row["sid"]),
            tier=row["tier"],
            score_check=row["score_check"],
            strict=row["strict"],
        )
    else:
        entry.update(sid=None, cause=row["cause"])
        if row["cause"]:
            cause = str(row["cause"])
            sweden["remaining_causes"][cause] = (
                sweden["remaining_causes"].get(cause, 0) + 1
            )
    sweden["pairs"].append(entry)


def _bump_aug(row: sqlite3.Row, aug: dict[str, int]) -> None:
    """
    2025-08 圈外复现窗段。

    双名唯一（tier1/2）×比分 = 审计 65 口径；推导链（tier3+）审计窗内
    不认，单列。
    """
    aug["total"] += 1
    status = str(row["status"])
    tier_value = str(row["tier"])
    score = row["score_check"]
    if status != STATUS_LINKED:
        aug["not_linked"] += 1
    elif tier_value in ("tier1", "tier2"):
        key = f"both_name_unique_score_{score}" if score in ("ok", "mismatch") else None
        if key is not None:
            aug[key] += 1
        else:
            aug["both_name_unique_score_unavailable"] += 1
    else:
        aug["derived_not_in_audit_scope"] += 1


def _bump_group(
    row: sqlite3.Row, group: str, groups: dict[str, dict[str, Any]]
) -> None:
    """旧组 × 新去向交叉账段。"""
    bucket = groups.setdefault(
        group,
        {
            "count": 0,
            "new_linked": 0,
            "new_strict": 0,
            "new_candidate": 0,
            "new_miss": 0,
            "new_ambiguous": 0,
        },
    )
    bucket["count"] += 1
    status = str(row["status"])
    if status == STATUS_LINKED:
        bucket["new_linked"] += 1
        bucket["new_strict" if row["strict"] else "new_candidate"] += 1
    elif status == STATUS_AMBIGUOUS:
        bucket["new_ambiguous"] += 1
    else:
        bucket["new_miss"] += 1


def _bump_diff(
    match_id: str, row: sqlite3.Row, old: list[object], old_vs_new: dict[str, Any]
) -> None:
    """新旧对照段：撤回/sid 漂移/理由变化/新增确认。"""
    status = str(row["status"])
    old_status = old[3]
    if old_status == STATUS_LINKED:
        if status == STATUS_LINKED:
            if str(row["sid"]) != str(old[2]):
                old_vs_new["sid_changed"].append(
                    {
                        "jc_match_id": match_id,
                        "old_sid": old[2],
                        "new_sid": row["sid"],
                        "old_tier": old[4],
                        "new_tier": row["tier"],
                    }
                )
            else:
                old_vs_new["unchanged_linked"] += 1
        else:
            old_vs_new["withdrawn"].append(
                {
                    "jc_match_id": match_id,
                    "old_sid": old[2],
                    "new_status": status,
                    "new_cause": row["cause"],
                }
            )
    elif status == STATUS_LINKED:
        old_vs_new["newly_confirmed"] += 1
    elif old_status == STATUS_MISS and status == STATUS_MISS:
        if str(old[6]) != str(row["cause"]):
            old_vs_new["reason_changed"] += 1
        else:
            old_vs_new["unchanged_miss"] += 1


def catalog_reconcile_report(
    rconn: sqlite3.Connection,
    *,
    baseline_rows: list[list[object]],
) -> dict[str, Any]:
    """
    批 1 对平报告：全部官方 ID 按原因对平 + 新旧对照（spec 验收面）。

    ``baseline_rows`` = 冻结底稿 ``official-identity-baseline.jsonl.gz`` 的
    逐行（位置列：官方ID、是否在旧Silver、sid、旧桥状态、tier、比分核验、
    未连原因）。生产 bronze 继续增长时：新增 ID 单列（new_since_baseline），
    消失 ID 单列（gone_from_face，防御账）不混入对照。
    """
    face = {
        str(row["jc_match_id"]): row
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid, league_jc, last_change_date, status, cause,
                   tier, score_check, strict
            FROM jc_srct_catalog
            """
        )
    }
    baseline: dict[str, list[object]] = {str(row[0]): row for row in baseline_rows}
    totals = {
        "baseline_ids": len(baseline),
        "face_ids": len(face),
        "new_since_baseline": len(set(face) - set(baseline)),
        "gone_from_face": len(set(baseline) - set(face)),
    }
    old_vs_new: dict[str, Any] = {
        "newly_confirmed": 0,
        "withdrawn": [],
        "sid_changed": [],
        "reason_changed": 0,
        "unchanged_linked": 0,
        "unchanged_miss": 0,
    }
    groups: dict[str, dict[str, Any]] = {}
    sweden: dict[str, Any] = {
        "jc_ids": 0,
        "linked": 0,
        "distinct_sids": 0,
        "by_tier": dict.fromkeys(_TIER_ORDER, 0),
        "remaining_causes": {},
        "pairs": [],  # 逐项交集清单（spec 批 1 证据面）
    }
    sweden_sids: set[str] = set()
    aug = {
        "total": 0,
        "both_name_unique_score_ok": 0,
        "both_name_unique_score_mismatch": 0,
        "both_name_unique_score_unavailable": 0,
        "derived_not_in_audit_scope": 0,
        "not_linked": 0,
    }
    for match_id, row in face.items():
        league_jc = str(row["league_jc"])
        if league_jc == "瑞超":
            _bump_sweden(row, sweden, sweden_sids)
        if (
            league_jc not in JC_LEAGUE_TO_SCOPE
            and str(row["last_change_date"])[:7] == "2025-08"
        ):
            _bump_aug(row, aug)
        old = baseline.get(match_id)
        if old is None:
            continue
        group = _old_group(old, league_jc)
        if group is not None:
            _bump_group(row, group, groups)
        _bump_diff(match_id, row, old, old_vs_new)
    sweden["distinct_sids"] = len(sweden_sids)
    pins: dict[str, dict[str, object]] = {}
    for match_id, expected_sid in JLEAGUE_PINS.items():
        row = face.get(match_id)
        sid = str(row["sid"]) if row is not None and row["sid"] else None
        pins[match_id] = {
            "sid": sid,
            "matches_expected": sid == expected_sid,
            "expected_sid": expected_sid,
        }
    return {
        "totals": totals,
        "old_vs_new": old_vs_new,
        "old_groups": groups,
        "sweden": sweden,
        "aug2025": aug,
        "jleague_pins": pins,
    }


# ---------------------------------------------------------------------------
# 跨赛事兜底普查（v9，spec 票 02）：高风险官方 ID 的只读读口
#

#: 普查 verdict（每行一个）
CENSUS_SAME_COMPETITION_LABEL = "same_competition_label"
#: v10：跨标签、(竞彩标签, 源T 标签) 对在赛事族登记表内（取代 v9 的 stage_or_family
#: ——「待阶段证据」现在有了数据源，分落两类）
CENSUS_REGISTERED_FAMILY = "registered_family"
#: v10：跨标签、对不在登记表——只有人工强制链还能以这种形态留在已链行里
CENSUS_CROSS_LABEL_UNVERIFIED = "cross_label_unverified"
CENSUS_EPOCH_CONFLICT = "epoch_conflict"
CENSUS_REVERSED_NEUTRAL = "reversed_neutral"
CENSUS_VERDICTS: tuple[str, ...] = (
    CENSUS_SAME_COMPETITION_LABEL,
    CENSUS_REGISTERED_FAMILY,
    CENSUS_CROSS_LABEL_UNVERIFIED,
    CENSUS_EPOCH_CONFLICT,
    CENSUS_REVERSED_NEUTRAL,
)

#: 普查 risks（可叠加）
CENSUS_RISK_DUAL_CLAIM = "dual_claim"
CENSUS_RISK_SCORE_CONFLICT = "score_conflict"
#: 跨标签链来自人工强制（force_link），未经登记表核对
CENSUS_RISK_ADJUDICATED = "adjudicated"
CENSUS_RISKS: tuple[str, ...] = (
    CENSUS_RISK_DUAL_CLAIM,
    CENSUS_RISK_SCORE_CONFLICT,
    CENSUS_RISK_ADJUDICATED,
)

_CENSUS_LINKED_SQL = """
SELECT jc_match_id, sid, league_jc, league_srct, season, method, tier, status,
       strict, score_check, last_change_date, kickoff_date, meta
FROM jc_srct_catalog
WHERE status = 'linked' AND sid IS NOT NULL
ORDER BY jc_match_id
"""


def same_competition_label(league_jc: str, league_srct: str) -> bool:
    """
    源T 联赛标签是否就是 JC 联赛的目标标签。

    先看 ``league_targets``，再看 ``leagues.SCOPE_RAW_LABELS`` 的同义归一
    （日页原始标签 ↔ scope 名，如 瑞典超 ↔ 瑞超）——归一后同名算同赛事。
    """
    targets = league_targets(league_jc)
    if league_srct in targets:
        return True
    folded = {RAW_LABEL_TO_SCOPE.get(label, label) for label in (*targets, league_jc)}
    return RAW_LABEL_TO_SCOPE.get(league_srct, league_srct) in folded


def _census_verdict(
    *,
    league_free: bool,
    reversed_neutral: bool,
    drift_days: int | None,
    league_jc: str,
    league_srct: str,
) -> str:
    """
    普查行的 verdict。

    归类序：反向探针链 → 纪元冲突（仅 league_free 行：联赛门内的窗内位移
    合法，``WINDOW_MAX_DRIFT_DAYS`` 本就到 7 天）→ 同赛事标签 → 登记表内
    （v10：阶段证据已核）/ 登记表外（v10：待裁决）。
    """
    if reversed_neutral:
        return CENSUS_REVERSED_NEUTRAL
    if (
        league_free
        and drift_days is not None
        and drift_days > LEAGUE_FREE_MAX_DRIFT_DAYS
    ):
        return CENSUS_EPOCH_CONFLICT
    if same_competition_label(league_jc, league_srct):
        return CENSUS_SAME_COMPETITION_LABEL
    if league_family(league_jc, league_srct) is not None:
        return CENSUS_REGISTERED_FAMILY
    return CENSUS_CROSS_LABEL_UNVERIFIED


def league_free_census(rconn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    高风险官方 ID 普查（只读；每个官方 ID 一行，按 jc_match_id 定序）。

    来源的并集：``meta.league_free`` 已链（跨赛事兜底）/ ``meta.reversed_neutral``
    已链（v9 反向探针——新机制，全量可复核）/ 同一 sid 被多个官方 ID 认领 /
    ``strict=1`` 且 ``score_check='mismatch'`` / **跨标签**已链（v10：归一后
    不同标签——含没有 league_free 旗的变体回放与人工强制链）。行带位移天数
    （开球日 − 末次变价日）、方向旗、叠加的 risks 与一个 verdict
    （:func:`_census_verdict`）；跨标签的人工强制链带 ``adjudicated`` 风险。
    开球纪元门拦下的行是 ambiguous、不带 sid，不在本读口——它们在裁决队列
    ``league_free_epoch_review`` 族出证。
    """
    linked = rconn.execute(_CENSUS_LINKED_SQL).fetchall()
    claims: dict[str, int] = {}
    for row in linked:
        sid = str(row["sid"])
        claims[sid] = claims.get(sid, 0) + 1
    census: list[dict[str, Any]] = []
    for row in linked:
        meta = _as_dict(json.loads(str(row["meta"]) or "{}"))
        league_free = bool(meta.get("league_free"))
        reversed_neutral = bool(meta.get(META_REVERSED_NEUTRAL))
        dual_claim = claims[str(row["sid"])] > 1
        score_conflict = row["strict"] == 1 and row["score_check"] == "mismatch"
        league_jc, league_srct = str(row["league_jc"]), str(row["league_srct"])
        cross_label = not same_competition_label(league_jc, league_srct)
        adjudicated = cross_label and row["method"] == "manual_adjudicated"
        if not (
            league_free
            or reversed_neutral
            or dual_claim
            or score_conflict
            or cross_label
        ):
            continue
        drift_days: int | None = None
        if row["kickoff_date"] and row["last_change_date"]:
            drift_days = (
                date.fromisoformat(str(row["kickoff_date"]))
                - date.fromisoformat(str(row["last_change_date"]))
            ).days
        census.append(
            {
                "jc_match_id": str(row["jc_match_id"]),
                "sid": str(row["sid"]),
                "league_jc": league_jc,
                "league_srct": league_srct,
                "season": row["season"],
                "method": row["method"],
                "tier": row["tier"],
                "status": row["status"],
                "strict": row["strict"],
                "score_check": row["score_check"],
                "last_change_date": row["last_change_date"],
                "kickoff_date": row["kickoff_date"],
                "drift_days": drift_days,
                "orientation": {
                    "swap": bool(meta.get("orientation_swap")),
                    "unknown": bool(meta.get("orientation_unknown")),
                },
                "risks": tuple(
                    tag
                    for tag, flagged in (
                        (CENSUS_RISK_DUAL_CLAIM, dual_claim),
                        (CENSUS_RISK_SCORE_CONFLICT, score_conflict),
                        (CENSUS_RISK_ADJUDICATED, adjudicated),
                    )
                    if flagged
                ),
                "verdict": _census_verdict(
                    league_free=league_free,
                    reversed_neutral=reversed_neutral,
                    drift_days=drift_days,
                    league_jc=league_jc,
                    league_srct=league_srct,
                ),
            }
        )
    return census


def league_free_census_summary(census: list[dict[str, Any]]) -> dict[str, Any]:
    """普查计数：行数 + 按 verdict + 按 risks（带多个 risks 的行各计一次）。"""
    by_verdict: dict[str, int] = dict.fromkeys(CENSUS_VERDICTS, 0)
    by_risks: dict[str, int] = dict.fromkeys(CENSUS_RISKS, 0)
    for row in census:
        by_verdict[str(row["verdict"])] += 1
        for tag in row["risks"]:
            by_risks[str(tag)] += 1
    return {"rows": len(census), "by_verdict": by_verdict, "by_risks": by_risks}


def adjudication_watermark(research_db_path: Path) -> str:
    """Read-only watermark across `jc_identity_adjudications` in research DB."""
    if not research_db_path.exists():
        return "missing"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{research_db_path.resolve().as_uri()}?mode=ro",
            uri=True,
            timeout=5.0,
        )
        if not table_exists(conn, "jc_identity_adjudications"):
            return "missing"
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM jc_identity_adjudications"
        ).fetchone()
        return f"adj:{r[0]}:{r[1]}"
    except sqlite3.Error:
        return "unavailable"
    finally:
        if conn is not None:
            conn.close()


__all__ = [
    "CAUSE_CROSS_LABEL_UNVERIFIED",
    "CAUSE_LEAGUE_FREE_EPOCH_CONFLICT",
    "CENSUS_CROSS_LABEL_UNVERIFIED",
    "CENSUS_EPOCH_CONFLICT",
    "CENSUS_REGISTERED_FAMILY",
    "CENSUS_REVERSED_NEUTRAL",
    "CENSUS_RISKS",
    "CENSUS_RISK_ADJUDICATED",
    "CENSUS_RISK_DUAL_CLAIM",
    "CENSUS_RISK_SCORE_CONFLICT",
    "CENSUS_SAME_COMPETITION_LABEL",
    "CENSUS_VERDICTS",
    "FACE_VERSION",
    "FACE_VERSION_V2",
    "FAMILY_RELATIONS",
    "JC_LEAGUE_FAMILIES",
    "JC_LEAGUE_TO_CATALOG",
    "JC_LEAGUE_TO_SCOPE",
    "JLEAGUE_PINS",
    "LEAGUE_FREE_MAX_DRIFT_DAYS",
    "META_LEAGUE_FAMILY",
    "META_REVERSED_NEUTRAL",
    "META_STAGE_FAMILY",
    "REVERSED_PROBE_MAX_DRIFT_DAYS",
    "WINDOW_MAX_DRIFT_DAYS",
    "JcMatch",
    "LinkOutcome",
    "UniverseIndex",
    "UniverseMatch",
    "alignment_account",
    "catalog_detail_rows",
    "catalog_face_sids",
    "catalog_reconcile_report",
    "cross_label_verified",
    "league_family",
    "league_free_census",
    "league_free_census_summary",
    "league_targets",
    "load_catalog_universe",
    "load_jc_catalog_face",
    "load_jc_face",
    "load_universe",
    "materialize_jc_srct_catalog",
    "materialize_jc_srct_identity",
    "same_competition_label",
    "season_of",
]
