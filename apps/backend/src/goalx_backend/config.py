"""
Application settings loaded from environment variables.

All runtime knobs live here so configuration has exactly one source of truth.
Environment variables use the ``GOALX_`` prefix (``GOALX_ENVIRONMENT`` etc.).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """Deployment environments the backend understands."""

    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """GoalX backend runtime settings."""

    model_config = SettingsConfigDict(
        env_prefix="GOALX_",
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )

    app_name: str = "goalx-backend"
    app_version: str = "0.1.0"
    environment: Environment = Environment.DEVELOPMENT

    # --- 存储（ADR 0003：SQLite WAL 单机） ---
    db_path: Path = Path("data/goalx.db")
    # 研究回测独立库（票 07②人裁决①）：backtest_runs/predictions/bets/
    # metrics 物理迁出运行面库——研究长跑与运营写入(纸面建注等)分文件,
    # 互不占写锁。历史 run 由 `goalx-backend research-backfill` 一次性搬入。
    research_db_path: Path = Path("data/goalx-research.db")
    observations_dir: Path = Path("data/observations")  # 原始响应 gzip 存档（票 35）
    # CorpusStore 语料树根（ADR-0011）：repo 外独立数据资产，换机/外置盘改这里
    corpus_root: Path = Path.home() / "goalx-data"
    # 五域存储根与备份策略（D-6；与 legacy db_path / research_db_path 并存兼容）
    state_root: Path = Path("data")
    storage_mode: Literal["auto", "legacy", "v2"] = "auto"
    backup_dir: Path | None = None
    backup_enabled_dbs: str = ""
    backup_max_dir_bytes: int = 500 * 1024 * 1024  # 500 MiB
    backup_min_free_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GiB
    backup_gfs_daily_keep: int = 7
    backup_gfs_weekly_keep: int = 4

    # 源T（srct）端点模板（票 55 切片 11）：代称红线——实名/接口路径不落码库，
    # 真值进本地 .env（事实源 research/20 §二/§九）；{date}=YYYYMMDD、{sid}=场次 id
    srct_day_url: str = ""
    srct_odds_url: str = ""
    srct_odds_referer: str = ""
    # 亚盘多庄页（UTF-8，规格 v2 端点 3）、大小球多庄页（UTF-8，端点 4）与
    # 47 键统计页（UTF-8；票 66 撤切 detail）。changeDetail 单书亚盘已撤采
    # （票 59）——不再配置
    srct_asianodds_url: str = ""
    srct_overdown_url: str = ""
    srct_detail_url: str = ""
    # Ticket 12 (D-3 / R2): 统计页 15 键 JSON 覆盖对账达标后默认停采冗余 HTML 详情页
    # （保留历史 raw 与只读 match_detail 视图不动；仅显式 True 时才再抓旧详情页）。
    srct_fetch_legacy_detail: bool = False
    srct_analysis_url: str = ""
    srct_stats_url: str = ""
    # Ticket 13 (D-2 / R2): 平博 cid47 尖锐亚盘轨迹与半场盘口 URL（{sid}/{cid}）
    srct_sharp_ah_detail_url: str = ""
    # 当期班在售清单（票 65 实测票 d）：live 主机当日场次 ID 表（var Ba_Soccer）
    srct_basid_url: str = ""
    # 当日全量场次数据文件（票 05 发现面补缺）：行内嵌竞彩编号 → sid 直连
    srct_bfdata_url: str = ""
    # 教练任期/队籍面（票 08，srct_tenure）：matchResult 逐季 / tdl 球队详情 /
    # 教练档案页 / 履历 jsData——四端点代称同前，真值只进本地 .env
    srct_league_season_url: str = ""
    srct_team_detail_url: str = ""
    srct_coach_page_url: str = ""
    srct_coach_career_url: str = ""

    # --- ML 线（票 26/27：DC 工件与训练参数） ---
    models_dir: Path = Path("data/models")
    dc_half_life_days: float = 365.0  # 时间衰减半衰期（约 1 年起步）
    bootstrap_samples: int = 50  # bootstrap CI 重采样数（0 关闭）
    bootstrap_seed: int = 20260913
    # 票 07：challenger 影子重训工件独立目录——生产 ml 轨 latest 工件不被
    # 重训顶替（champion 不动的工件层保证），影子双算从该目录取 challenger
    shadow_models_dir: Path = Path("data/models-shadow")
    # Ticket 06 (Ex-V4-5): immutable SHA-256 signed OOF calibration artifact path.
    # Defaults to None so production remains fail-closed.
    calibration_artifact_path: Path | None = None

    # --- 数据源（票 02/07 选型；key 与 .env 模板的无前缀名兼容） ---
    sporttery_calculator_url: str = (
        "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry"
    )
    sporttery_referer: str = "https://www.sporttery.cn/"
    odds_api_base_url: str = "https://api.the-odds-api.com/v4"
    odds_api_key: str = Field(
        default="", validation_alias=AliasChoices("GOALX_ODDS_API_KEY", "ODDS_API_KEY")
    )
    fd_base_url: str = "https://www.football-data.co.uk/mmz4281"
    # Ticket 14 (D-3): 零成本补充源（10 年 CSV / FotMob / Open-Meteo 赛前预报）
    fd_extra_base_url: str = "https://www.football-data.co.uk/new"
    fotmob_base_url: str = "https://www.fotmob.com/api"
    fotmob_enabled: bool = True
    open_meteo_forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    # Read-only public Polymarket shadow tape (zero wallet, zero signing, GET only)
    polymarket_enabled: bool = True
    polymarket_gamma_url: str = "https://gamma-api.polymarket.com"
    polymarket_clob_url: str = "https://clob.polymarket.com"
    # Retired / noisy optional scrapers default off (can be toggled on via env)
    news_pit_daily_enabled: bool = False
    okooo_formation_enabled: bool = False
    # clubelo 免费 Elo API（票 74；https 可用，http 为站点故障期备路）
    clubelo_base_url: str = "https://api.clubelo.com"
    # 卫报 open platform（票 79）：免费 developer 档 ~500 请求/日、~1 rps
    guardian_base_url: str = "https://content.guardianapis.com"
    guardian_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GOALX_GUARDIAN_API_KEY", "GUARDIAN_API_KEY"),
    )
    guardian_daily_request_budget: int = 500  # 免费层上限，404 也记 1（propline 同型）
    # 源D 结果页（票 42 实证：访问限制仅要求浏览器 UA；?e=业务日）
    caiguo_base_url: str = "https://live.500.com/jczq.php"
    # uniform 族官方赛果（票 44 实测直通：jc 族 403 是端点级，本端点同域同头可用）
    sporttery_uniform_url: str = "https://webapi.sporttery.cn/gateway/uniform/football/getUniformMatchResultV1.qry"
    # openfootball/football.json raw（票 44 对账源：CC0 静态文件，无 key 无 WAF）
    openfootball_base_url: str = (
        "https://raw.githubusercontent.com/openfootball/football.json/master"
    )
    # Understat xG（票 45）：robots.txt 全站 Disallow——个人研究低频使用
    # （默认每日 1 首页 + 5 联赛文件 = 6 请求 ≤10 上限，见 schedules）
    understat_base_url: str = "https://understat.com"
    # Transfermarkt 教练任职层（autoresearch 票 18）：免费页直爬，周拍低频
    # （联赛页+staff 页 ≈ 数百请求/周，2s 礼貌间距；2026-11-10 实测直通）
    transfermarkt_base_url: str = "https://www.transfermarkt.com"
    # 竞彩官方 SP 历史（票 70，uniform 族固定奖金端点；官方域可直书）
    jc_fixed_bonus_url: str = (
        "https://webapi.sporttery.cn/gateway/uniform/football/getFixedBonusV1.qry"
    )
    # 传统足彩官方（票 68，lottery 族；官方域可直书）——当期+历史两端点
    zucai_official_current_url: str = (
        "https://webapi.sporttery.cn/gateway/lottery/getFootBallMatchV1.qry"
    )
    zucai_official_draw_url: str = (
        "https://webapi.sporttery.cn/gateway/lottery/getFootBallDrawInfoByDrawNumV2.qry"
    )
    # 源B（票 43 代称表）：传统足彩期次/对阵/人气分布（官方销量无源，走 AI 代采）
    zucai_base_url: str = "https://www.okooo.com"
    # 源B 移动端（票 49 采集先行）：欧指变化时序（三步预热 Referer 链）
    srcb_mobile_base: str = "https://m.okooo.com"

    # --- The Odds API credit 预算护栏（票 20：免费档 500/月） ---
    odds_api_daily_credit_budget: float = 40.0
    odds_api_monthly_credit_budget: float = 480.0
    # 冻结采集范围（票 37 运行协议）：逗号分隔 sport key；空=动态发现全部足球
    odds_api_sport_scope: str | None = None
    # 轨二定向锚拉取闸（srct-identity-repair 批 3 主源职责）：默认关——
    # 常态零 Odds API 外呼（corpus 链场证据直读源T），旧事件绑定的定向拉取
    # 属显式备用口径，开启时以任务统计 anchor_pulls>0 留审计痕迹
    track2_odds_api_pull: bool = False

    # --- PropLine 免费层（票 50 互备源）：按请求数/天计费，非 credit ---
    propline_base_url: str = "https://api.prop-line.com/v1"
    propline_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GOALX_PROPLINE_API_KEY", "PROPLINE_API_KEY"),
    )
    propline_daily_request_budget: int = 900  # 免费层 1000，留 10% 余量（404 也记 1）
    # X-Daily-Remaining 低于此值停止后续 sport（省出安全边际，票 50）
    propline_remaining_floor: int = 20
    # 冻结采集范围：逗号分隔 sport key；空=取库内 competitions 的 sport key
    propline_sport_scope: str | None = None

    # --- GLM 线（票 08：Coding Plan key 实测定案） ---
    glm_api_key: str = Field(
        default="", validation_alias=AliasChoices("GOALX_GLM_API_KEY", "GLM_API_KEY")
    )
    # 默认 Coding Plan 端面（订阅额度内零边际成本），配额耗尽降级按量端面
    glm_base_url: str = Field(
        default="https://open.bigmodel.cn/api/coding/paas/v4",
        validation_alias=AliasChoices("GOALX_GLM_BASE_URL", "GLM_BASE_URL"),
    )
    glm_payg_base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    glm_scout_model: str = "glm-5.3-flash"
    glm_analyst_model: str = "glm-5.3"
    glm_fallback_model: str = "glm-4.7-flash"
    glm_monthly_budget_cny: float = 360.0  # $50 硬上限（票 02）
    fusion_ml_weight: float = 0.5  # LEAP log-pool 的 ML 权重（票 12）
    # M3 证伪开关（票 13：证伪=停 analyst/停 fused，scout 与存证保留）
    m3_analyst_enabled: bool = True
    m3_fusion_enabled: bool = True
    glm_request_timeout: float = 90.0

    # --- 常开单机双通道运维告警（W0-2 裁决 D-1；凭据仅从环境变量读取） ---
    alert_macos_enabled: bool = True
    alert_smtp_host: str = ""
    alert_smtp_port: int = 465
    alert_smtp_user: str = ""
    alert_smtp_password: str = ""
    alert_smtp_from: str = ""
    alert_smtp_to: str = ""
    alert_smtp_timeout_seconds: float = 5.0
    alert_cooldown_seconds: int = 14400  # 同指纹 4h 冷却去重
    alert_min_free_disk_gib: float = 25.0
    alert_min_anchor_coverage: float = 0.25

    # --- D-5 单进程内嵌调度（APScheduler 3.11 + Granian --workers 1） ---
    enable_embedded_scheduler: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "GOALX_ENABLE_EMBEDDED_SCHEDULER", "GOALX_EMBEDDED_SCHEDULER"
        ),
    )
    scheduler_only: str | None = None
    repo_serve_lock_path: Path | None = None
    # 静态前端构建产物目录（同源托管 apps/web/dist；None 时仅提供 API）
    web_dist_dir: Path | None = None

    @property
    def is_production(self) -> bool:
        """Whether the process runs with production posture."""
        return self.environment is Environment.PRODUCTION


def get_settings() -> Settings:
    """Load settings from the process environment (or ``.env``)."""
    return Settings()
