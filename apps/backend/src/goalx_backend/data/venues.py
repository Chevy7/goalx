"""
Unified canonical venue master registry and DB repository (v4 Ex-C9).

Single source of truth consolidating ``weather.STADIUM_REGISTRY`` and
``endogenous_features.VENUE_COORDS`` across CorpusScope 15 + APAC 5 leagues.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol


class _BronzeReader(Protocol):
    """Minimal structural protocol for zero-network archive venue scans."""

    def iter_bronze_lines(
        self, provider: str, dataset: str, *, limit_bytes: int | None = None
    ) -> Iterator[str]: ...


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM pragma_table_list "
            "WHERE schema != 'temp' AND type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        is not None
    )


@dataclass(frozen=True)
class VenueRecord:
    """Canonical venue geographic, surface, roof, and weather-cluster metadata."""

    venue_id: str
    name: str
    lat: float
    lon: float
    elevation_m: float = 0.0
    roof_type: str = "open"
    stadium_cluster: str = ""
    aliases: tuple[str, ...] = ()
    competition: str | None = None
    timezone: str = "UTC"
    surface: str = "grass"
    home_team_canonical: str | None = None

    @property
    def stadium_id(self) -> str:
        """Compatibility alias for ``weather.StadiumInfo.stadium_id``."""
        return self.venue_id


CANONICAL_VENUES: tuple[VenueRecord, ...] = (
    VenueRecord(
        "emirates",
        "Emirates Stadium",
        51.5549,
        -0.1084,
        30.0,
        "open",
        "51.55:-0.11",
        ("arsenal", "阿森纳"),
    ),
    VenueRecord(
        "anfield",
        "Anfield",
        53.4308,
        -2.9608,
        45.0,
        "open",
        "53.43:-2.96",
        ("liverpool", "利物浦"),
    ),
    VenueRecord(
        "etihad",
        "Etihad Stadium",
        53.4831,
        -2.2004,
        55.0,
        "open",
        "53.48:-2.2",
        ("manchester city", "曼彻斯特城", "曼城"),
    ),
    VenueRecord(
        "bernabeu",
        "Santiago Bernabéu",
        40.4531,
        -3.6883,
        667.0,
        "retractable",
        "40.45:-3.69",
        ("bernabeu", "real madrid", "皇家马德里", "皇马"),
    ),
    VenueRecord(
        "allianz_arena",
        "Allianz Arena",
        48.2188,
        11.6247,
        513.0,
        "open",
        "48.22:11.62",
        ("bayern munich", "拜仁慕尼黑", "拜仁"),
    ),
    VenueRecord(
        "san_siro",
        "San Siro",
        45.4781,
        9.124,
        122.0,
        "open",
        "45.48:9.12",
        ("giuseppe meazza", "ac milan", "inter milan", "AC米兰", "国际米兰"),
    ),
    VenueRecord(
        "parc_des_princes",
        "Parc des Princes",
        48.8414,
        2.253,
        35.0,
        "open",
        "48.84:2.25",
        ("psg", "paris saint-germain", "巴黎圣日耳曼"),
    ),
    VenueRecord(
        "johan_cruijff",
        "Johan Cruijff ArenA",
        52.3144,
        4.9419,
        1.0,
        "retractable",
        "52.31:4.94",
        ("amsterdam arena", "ajax", "阿贾克斯"),
    ),
    VenueRecord(
        "veltins_arena",
        "Veltins-Arena",
        51.5545,
        7.0676,
        55.0,
        "retractable",
        "51.55:7.07",
        ("schalke", "沙尔克04"),
    ),
    VenueRecord(
        "azteca",
        "Estadio Azteca",
        19.3029,
        -99.1505,
        2200.0,
        "open",
        "19.3:-99.15",
        ("estadio azteca",),
    ),
    VenueRecord(
        "mercedes_benz",
        "Mercedes-Benz Stadium",
        33.7554,
        -84.401,
        320.0,
        "retractable",
        "33.76:-84.4",
        ("atlanta united",),
    ),
    VenueRecord(
        "sapporo_dome",
        "Sapporo Dome",
        43.0151,
        141.4098,
        60.0,
        "closed",
        "43.02:141.41",
        ("daiwa house premist dome",),
    ),
    VenueRecord(
        "saitama",
        "Saitama Stadium 2002",
        35.9031,
        139.7176,
        15.0,
        "open",
        "35.9:139.72",
        ("urawa reds", "浦和红钻"),
    ),
    VenueRecord(
        "maracana",
        "Maracanã",
        -22.9121,
        -43.2302,
        10.0,
        "open",
        "-22.91:-43.23",
        ("maracana", "flamengo", "弗拉门戈"),
    ),
    VenueRecord(
        "villa_park",
        "Villa Park",
        52.5092,
        -1.8848,
        100.0,
        "open",
        "52.51:-1.88",
        ("aston villa", "阿斯顿维拉"),
    ),
    VenueRecord(
        "old_trafford",
        "Old Trafford",
        53.4631,
        -2.2913,
        30.0,
        "open",
        "53.46:-2.29",
        ("manchester united", "曼彻斯特联", "曼联"),
    ),
    VenueRecord(
        "st_james_park",
        "St James' Park",
        54.9756,
        -1.6217,
        65.0,
        "open",
        "54.98:-1.62",
        ("newcastle united", "纽卡斯尔联"),
    ),
    VenueRecord(
        "tottenham_hotspur_stadium",
        "Tottenham Hotspur Stadium",
        51.6042,
        -0.0662,
        20.0,
        "open",
        "51.6:-0.07",
        ("tottenham", "spurs", "托特纳姆热刺", "热刺"),
    ),
    VenueRecord(
        "stamford_bridge",
        "Stamford Bridge",
        51.4817,
        -0.191,
        10.0,
        "open",
        "51.48:-0.19",
        ("chelsea", "切尔西"),
    ),
    VenueRecord(
        "goodison_park",
        "Hill Dickinson Stadium",
        53.4279,
        -3.004,
        10.0,
        "open",
        "53.43:-3.0",
        ("everton", "埃弗顿", "goodison park"),
    ),
    VenueRecord(
        "selhurst_park",
        "Selhurst Park",
        51.3983,
        -0.0855,
        60.0,
        "open",
        "51.4:-0.09",
        ("crystal palace", "水晶宫"),
    ),
    VenueRecord(
        "london_stadium",
        "London Stadium",
        51.5387,
        -0.0166,
        10.0,
        "open",
        "51.54:-0.02",
        ("west ham", "west ham united", "西汉姆联"),
    ),
    VenueRecord(
        "molineux",
        "Molineux Stadium",
        52.5902,
        -2.1304,
        140.0,
        "open",
        "52.59:-2.13",
        ("wolves", "wolverhampton", "伍尔弗汉普顿", "狼队"),
    ),
    VenueRecord(
        "portman_road",
        "Portman Road",
        52.0551,
        1.1449,
        10.0,
        "open",
        "52.06:1.14",
        ("ipswich", "ipswich town", "伊普斯维奇"),
    ),
    VenueRecord(
        "mk_stadium",
        "MKM Stadium",
        53.7461,
        -0.3676,
        5.0,
        "open",
        "53.75:-0.37",
        ("hull city", "赫尔城"),
    ),
    VenueRecord(
        "amex",
        "Amex Stadium",
        50.8618,
        -0.0837,
        50.0,
        "open",
        "50.86:-0.08",
        ("brighton", "布莱顿"),
    ),
    VenueRecord(
        "vitality",
        "Vitality Stadium",
        50.7352,
        -1.8383,
        30.0,
        "open",
        "50.74:-1.84",
        ("bournemouth", "伯恩茅斯"),
    ),
    VenueRecord(
        "gtech",
        "Gtech Community Stadium",
        51.4907,
        -0.2886,
        15.0,
        "open",
        "51.49:-0.29",
        ("brentford", "布伦特福德"),
    ),
    VenueRecord(
        "craven_cottage",
        "Craven Cottage",
        51.4749,
        -0.2217,
        8.0,
        "open",
        "51.47:-0.22",
        ("fulham", "富勒姆"),
    ),
    VenueRecord(
        "city_ground",
        "City Ground",
        52.94,
        -1.1329,
        25.0,
        "open",
        "52.94:-1.13",
        ("nottingham forest", "诺丁汉森林"),
    ),
    VenueRecord(
        "elland_road",
        "Elland Road",
        53.7778,
        -1.5722,
        65.0,
        "open",
        "53.78:-1.57",
        ("leeds united", "利兹联"),
    ),
    VenueRecord(
        "stadium_of_light",
        "Stadium of Light",
        54.9144,
        -1.3883,
        40.0,
        "open",
        "54.91:-1.39",
        ("sunderland", "桑德兰"),
    ),
    VenueRecord(
        "turf_moor",
        "Turf Moor",
        53.789,
        -2.2302,
        130.0,
        "open",
        "53.79:-2.23",
        ("burnley", "伯恩利"),
    ),
    VenueRecord(
        "st_marys",
        "St Mary's Stadium",
        50.9058,
        -1.391,
        5.0,
        "open",
        "50.91:-1.39",
        ("southampton", "南安普敦"),
    ),
    VenueRecord(
        "king_power",
        "King Power Stadium",
        52.6204,
        -1.1422,
        60.0,
        "open",
        "52.62:-1.14",
        ("leicester city", "莱斯特城"),
    ),
    VenueRecord(
        "bramall_lane",
        "Bramall Lane",
        53.3703,
        -1.4708,
        80.0,
        "open",
        "53.37:-1.47",
        ("sheffield united", "谢菲尔德联"),
    ),
    VenueRecord(
        "toughsheet",
        "Toughsheet Community Stadium",
        53.5806,
        -2.5356,
        125.0,
        "open",
        "53.58:-2.54",
        ("bolton", "bolton wanderers", "博尔顿"),
    ),
    VenueRecord(
        "deepdale",
        "Deepdale",
        53.772,
        -2.6881,
        45.0,
        "open",
        "53.77:-2.69",
        ("preston", "preston north end", "普雷斯顿"),
    ),
    VenueRecord(
        "bet365_stadium",
        "bet365 Stadium",
        52.9884,
        -2.1754,
        130.0,
        "open",
        "52.99:-2.18",
        ("stoke city", "斯托克城"),
    ),
    VenueRecord(
        "cardiff_city_stadium",
        "Cardiff City Stadium",
        51.4728,
        -3.2031,
        15.0,
        "open",
        "51.47:-3.2",
        ("cardiff city", "加的夫城"),
    ),
    VenueRecord(
        "ewood_park",
        "Ewood Park",
        53.7286,
        -2.4892,
        105.0,
        "open",
        "53.73:-2.49",
        ("blackburn", "blackburn rovers", "布莱克本"),
    ),
    VenueRecord(
        "sincil_bank",
        "LNER Stadium",
        53.2182,
        -0.5408,
        15.0,
        "open",
        "53.22:-0.54",
        ("lincoln city", "林肯城", "sincil bank"),
    ),
    VenueRecord(
        "the_valley",
        "The Valley",
        51.4865,
        0.0366,
        20.0,
        "open",
        "51.49:0.04",
        ("charlton", "charlton athletic", "查尔顿"),
    ),
    VenueRecord(
        "cbs_arena",
        "Coventry Building Society Arena",
        52.4481,
        -1.4956,
        85.0,
        "open",
        "52.45:-1.5",
        ("coventry", "coventry city", "考文垂"),
    ),
    VenueRecord(
        "riverside",
        "Riverside Stadium",
        54.5783,
        -1.2169,
        10.0,
        "open",
        "54.58:-1.22",
        ("middlesbrough", "米德尔斯堡"),
    ),
    VenueRecord(
        "carrow_road",
        "Carrow Road",
        52.6221,
        1.3091,
        10.0,
        "open",
        "52.62:1.31",
        ("norwich", "norwich city", "诺维奇"),
    ),
    VenueRecord(
        "pride_park",
        "Pride Park Stadium",
        52.915,
        -1.4472,
        50.0,
        "open",
        "52.91:-1.45",
        ("derby county", "德比郡"),
    ),
    VenueRecord(
        "hawthorns",
        "The Hawthorns",
        52.509,
        -1.9639,
        168.0,
        "open",
        "52.51:-1.96",
        ("west brom", "west bromwich", "西布罗姆维奇"),
    ),
    VenueRecord(
        "swansea_stadium",
        "Swansea.com Stadium",
        51.6428,
        -3.9346,
        10.0,
        "open",
        "51.64:-3.93",
        ("swansea", "swansea city", "斯旺西"),
    ),
    VenueRecord(
        "the_den",
        "The Den",
        51.4859,
        -0.0509,
        10.0,
        "open",
        "51.49:-0.05",
        ("millwall", "米尔沃尔"),
    ),
    VenueRecord(
        "st_andrews",
        "St Andrew's",
        52.4757,
        -1.8682,
        125.0,
        "open",
        "52.48:-1.87",
        ("birmingham", "birmingham city", "伯明翰"),
    ),
    VenueRecord(
        "stok_c_ras",
        "STōK Cae Ras",
        53.052,
        -3.0038,
        85.0,
        "open",
        "53.05:-3.0",
        ("wrexham", "雷克斯汉姆"),
    ),
    VenueRecord(
        "aami_park",
        "AAMI Park",
        -37.8251,
        144.9838,
        15.0,
        "open",
        "-37.83:144.98",
        ("melbourne city", "墨尔本城", "melbourne victory", "墨尔本胜利"),
    ),
    VenueRecord(
        "coopers_stadium",
        "Coopers Stadium",
        -34.9073,
        138.5692,
        25.0,
        "open",
        "-34.91:138.57",
        ("adelaide united", "阿德莱德联"),
    ),
    VenueRecord(
        "allianz_sydney",
        "Allianz Stadium Sydney",
        -33.8891,
        151.2254,
        35.0,
        "open",
        "-33.89:151.23",
        ("sydney fc", "悉尼FC"),
    ),
    VenueRecord(
        "suncorp",
        "Suncorp Stadium",
        -27.4648,
        153.0096,
        15.0,
        "open",
        "-27.46:153.01",
        ("brisbane roar", "布里斯班狮吼"),
    ),
    VenueRecord(
        "commbank",
        "CommBank Stadium",
        -33.808,
        150.9999,
        20.0,
        "open",
        "-33.81:151.0",
        ("western sydney", "西悉尼漫步者"),
    ),
    VenueRecord(
        "polytec_gosford",
        "Central Coast Stadium",
        -33.4281,
        151.3374,
        5.0,
        "open",
        "-33.43:151.34",
        ("central coast mariners", "中央海岸水手"),
    ),
    VenueRecord(
        "hbf_park",
        "HBF Park",
        -31.9457,
        115.87,
        20.0,
        "open",
        "-31.95:115.87",
        ("perth glory", "珀斯光荣"),
    ),
    VenueRecord(
        "go_media",
        "Go Media Stadium",
        -36.9182,
        174.8127,
        30.0,
        "open",
        "-36.92:174.81",
        ("auckland fc", "奥克兰FC"),
    ),
    VenueRecord(
        "sao_miguel",
        "Estádio de São Miguel",
        37.7453,
        -25.6762,
        30.0,
        "open",
        "37.75:-25.68",
        ("santa clara", "圣克拉拉"),
    ),
    VenueRecord(
        "da_luz",
        "Estádio da Luz",
        38.7527,
        -9.1847,
        90.0,
        "open",
        "38.75:-9.18",
        ("benfica", "本菲卡"),
    ),
    VenueRecord(
        "alvalade",
        "Estádio José Alvalade",
        38.7613,
        -9.1608,
        95.0,
        "open",
        "38.76:-9.16",
        ("sporting cp", "里斯本竞技", "葡萄牙体育"),
    ),
    VenueRecord(
        "do_dragao",
        "Estádio do Dragão",
        41.1618,
        -8.5836,
        105.0,
        "open",
        "41.16:-8.58",
        ("porto", "fc porto", "波尔图"),
    ),
    VenueRecord(
        "braga_municipal",
        "Estádio Municipal de Braga",
        41.5624,
        -8.431,
        180.0,
        "open",
        "41.56:-8.43",
        ("braga", "布拉加"),
    ),
    VenueRecord(
        "camp_nou",
        "Camp Nou",
        41.3809,
        2.1228,
        45.0,
        "open",
        "41.38:2.12",
        ("barcelona", "巴塞罗那"),
    ),
    VenueRecord(
        "metropolitano",
        "Riyadh Air Metropolitano",
        40.4362,
        -3.5995,
        665.0,
        "open",
        "40.44:-3.6",
        ("atletico madrid", "马德里竞技"),
    ),
    VenueRecord(
        "signal_iduna",
        "Signal Iduna Park",
        51.4926,
        7.4518,
        85.0,
        "open",
        "51.49:7.45",
        ("borussia dortmund", "多特蒙德"),
    ),
    VenueRecord(
        "bayarena",
        "BayArena",
        51.0383,
        7.0022,
        45.0,
        "open",
        "51.04:7.0",
        ("leverkusen", "勒沃库森"),
    ),
    VenueRecord(
        "red_bull_leipzig",
        "Red Bull Arena Leipzig",
        51.3458,
        12.3482,
        110.0,
        "open",
        "51.35:12.35",
        ("rb leipzig", "莱比锡红牛"),
    ),
    VenueRecord(
        "allianz_turin",
        "Allianz Stadium Turin",
        45.1096,
        7.6413,
        260.0,
        "open",
        "45.11:7.64",
        ("juventus", "尤文图斯"),
    ),
    VenueRecord(
        "olimpico_roma",
        "Stadio Olimpico",
        41.9341,
        12.4547,
        20.0,
        "open",
        "41.93:12.45",
        ("roma", "lazio", "罗马", "拉齐奥"),
    ),
    VenueRecord(
        "diego_maradona",
        "Stadio Diego Armando Maradona",
        40.828,
        14.193,
        45.0,
        "open",
        "40.83:14.19",
        ("napoli", "那不勒斯"),
    ),
    VenueRecord(
        "de_kuip",
        "De Kuip",
        51.8939,
        4.5232,
        1.0,
        "open",
        "51.89:4.52",
        ("feyenoord", "费耶诺德"),
    ),
    VenueRecord(
        "philips_stadion",
        "Philips Stadion",
        51.4417,
        5.4675,
        18.0,
        "open",
        "51.44:5.47",
        ("psv", "埃因霍温"),
    ),
    VenueRecord(
        "velodrome",
        "Orange Vélodrome",
        43.2698,
        5.3959,
        20.0,
        "open",
        "43.27:5.4",
        ("marseille", "马赛"),
    ),
    VenueRecord(
        "groupama",
        "Groupama Stadium",
        45.7652,
        4.9821,
        195.0,
        "open",
        "45.77:4.98",
        ("lyon", "里昂"),
    ),
    VenueRecord(
        "club_kawasaki_frontale",
        "kawasaki frontale",
        35.5858,
        139.6527,
        0.0,
        "open",
        "35.59:139.65",
        ("kawasaki frontale", "川崎前锋"),
    ),
    VenueRecord(
        "club_yokohama_f._marinos",
        "yokohama f. marinos",
        35.51,
        139.6064,
        0.0,
        "open",
        "35.51:139.61",
        ("yokohama f. marinos", "横滨水手"),
    ),
    VenueRecord(
        "club_fc_tokyo",
        "fc tokyo",
        35.6642,
        139.5272,
        0.0,
        "open",
        "35.66:139.53",
        ("fc tokyo", "fc东京", "东京fc"),
    ),
    VenueRecord(
        "club_kashima_antlers",
        "kashima antlers",
        35.9919,
        140.6404,
        0.0,
        "open",
        "35.99:140.64",
        ("kashima antlers", "鹿岛鹿角"),
    ),
    VenueRecord(
        "club_kashiwa_reysol",
        "kashiwa reysol",
        35.8486,
        139.9756,
        0.0,
        "open",
        "35.85:139.98",
        ("kashiwa reysol", "柏太阳神"),
    ),
    VenueRecord(
        "club_gamba_osaka",
        "gamba osaka",
        34.8026,
        135.5382,
        0.0,
        "open",
        "34.8:135.54",
        ("gamba osaka", "大阪钢巴"),
    ),
    VenueRecord(
        "club_cerezo_osaka",
        "cerezo osaka",
        34.6143,
        135.5186,
        0.0,
        "open",
        "34.61:135.52",
        ("cerezo osaka", "大阪樱花"),
    ),
    VenueRecord(
        "club_vissel_kobe",
        "vissel kobe",
        34.6567,
        135.1695,
        0.0,
        "open",
        "34.66:135.17",
        ("vissel kobe", "神户胜利船"),
    ),
    VenueRecord(
        "club_sanfrecce_hiroshima",
        "sanfrecce hiroshima",
        34.4008,
        132.4547,
        0.0,
        "open",
        "34.4:132.45",
        ("sanfrecce hiroshima", "广岛三箭"),
    ),
    VenueRecord(
        "club_nagoya_grampus",
        "nagoya grampus",
        35.0844,
        137.1709,
        0.0,
        "open",
        "35.08:137.17",
        ("nagoya grampus", "名古屋鲸鱼", "名古屋鲸八"),
    ),
    VenueRecord(
        "club_machida_zelvia",
        "machida zelvia",
        35.5924,
        139.4385,
        0.0,
        "open",
        "35.59:139.44",
        ("machida zelvia", "町田泽维亚"),
    ),
    VenueRecord(
        "club_tokyo_verdy",
        "tokyo verdy",
        35.6642,
        139.5272,
        0.0,
        "open",
        "35.66:139.53",
        ("tokyo verdy", "东京绿茵"),
    ),
    VenueRecord(
        "club_avispa_fukuoka",
        "avispa fukuoka",
        33.5859,
        130.4608,
        0.0,
        "open",
        "33.59:130.46",
        ("avispa fukuoka", "福冈黄蜂"),
    ),
    VenueRecord(
        "club_shimizu_s_pulse",
        "shimizu s-pulse",
        34.9847,
        138.4813,
        0.0,
        "open",
        "34.98:138.48",
        ("shimizu s-pulse", "清水心跳"),
    ),
    VenueRecord(
        "club_jubilo_iwata",
        "jubilo iwata",
        34.7253,
        137.8787,
        0.0,
        "open",
        "34.73:137.88",
        ("jubilo iwata", "磐田喜悦"),
    ),
    VenueRecord(
        "club_hokkaido_consadole_sapporo",
        "hokkaido consadole sapporo",
        43.0151,
        141.4098,
        0.0,
        "open",
        "43.02:141.41",
        ("hokkaido consadole sapporo", "札幌冈萨多"),
    ),
    VenueRecord(
        "club_albirex_niigata",
        "albirex niigata",
        37.8825,
        139.0592,
        0.0,
        "open",
        "37.88:139.06",
        ("albirex niigata", "新泻天鹅"),
    ),
    VenueRecord(
        "club_kyoto_sanga",
        "kyoto sanga",
        35.0169,
        135.5853,
        0.0,
        "open",
        "35.02:135.59",
        ("kyoto sanga", "京都不死鸟"),
    ),
    VenueRecord(
        "club_shonan_bellmare",
        "shonan bellmare",
        35.3436,
        139.3413,
        0.0,
        "open",
        "35.34:139.34",
        ("shonan bellmare", "湘南海洋"),
    ),
    VenueRecord(
        "club_sagan_tosu",
        "sagan tosu",
        33.3717,
        130.52,
        0.0,
        "open",
        "33.37:130.52",
        ("sagan tosu", "鸟栖砂岩"),
    ),
    VenueRecord(
        "club_vegalta_sendai",
        "vegalta sendai",
        38.3191,
        140.8819,
        0.0,
        "open",
        "38.32:140.88",
        ("vegalta sendai", "仙台七夕"),
    ),
    VenueRecord(
        "club_fagiano_okayama",
        "fagiano okayama",
        34.6806,
        133.9178,
        0.0,
        "open",
        "34.68:133.92",
        ("fagiano okayama", "冈山绿雉"),
    ),
    VenueRecord(
        "club_jeonbuk_hyundai",
        "jeonbuk hyundai",
        35.8682,
        127.0644,
        0.0,
        "open",
        "35.87:127.06",
        ("jeonbuk hyundai", "jeonbuk", "全北现代"),
    ),
    VenueRecord(
        "club_ulsan_hd",
        "ulsan hd",
        35.5353,
        129.2597,
        0.0,
        "open",
        "35.54:129.26",
        ("ulsan hd", "ulsan", "蔚山现代", "蔚山hd"),
    ),
    VenueRecord(
        "club_fc_seoul",
        "fc seoul",
        37.5683,
        126.8973,
        0.0,
        "open",
        "37.57:126.9",
        ("fc seoul", "首尔fc", "fc首尔"),
    ),
    VenueRecord(
        "club_pohang_steelers",
        "pohang steelers",
        35.9977,
        129.3844,
        0.0,
        "open",
        "36.0:129.38",
        ("pohang steelers", "浦项制铁"),
    ),
    VenueRecord(
        "club_incheon_united",
        "incheon united",
        37.4662,
        126.6431,
        0.0,
        "open",
        "37.47:126.64",
        ("incheon united", "仁川联"),
    ),
    VenueRecord(
        "club_daegu_fc",
        "daegu fc",
        35.8813,
        128.5882,
        0.0,
        "open",
        "35.88:128.59",
        ("daegu fc", "大邱fc"),
    ),
    VenueRecord(
        "club_gangwon_fc",
        "gangwon fc",
        37.8856,
        127.6908,
        0.0,
        "open",
        "37.89:127.69",
        ("gangwon fc", "江原fc"),
    ),
    VenueRecord(
        "club_gwangju_fc",
        "gwangju fc",
        35.131,
        126.8749,
        0.0,
        "open",
        "35.13:126.87",
        ("gwangju fc", "光州fc"),
    ),
    VenueRecord(
        "club_suwon_fc",
        "suwon fc",
        37.2977,
        127.0113,
        0.0,
        "open",
        "37.3:127.01",
        ("suwon fc", "水原fc"),
    ),
    VenueRecord(
        "club_jeju_united",
        "jeju united",
        33.2462,
        126.5094,
        0.0,
        "open",
        "33.25:126.51",
        ("jeju united", "jeju sk", "济州联", "济州sk"),
    ),
    VenueRecord(
        "club_daejeon_hana_citizen",
        "daejeon hana citizen",
        36.3652,
        127.3249,
        0.0,
        "open",
        "36.37:127.32",
        ("daejeon hana citizen", "大田市民", "大田韩亚市民"),
    ),
    VenueRecord(
        "club_wellington_phoenix",
        "wellington phoenix",
        -41.2731,
        174.7859,
        0.0,
        "open",
        "-41.27:174.79",
        ("wellington phoenix", "惠灵顿凤凰"),
    ),
    VenueRecord(
        "club_macarthur_fc",
        "macarthur fc",
        -34.0517,
        150.8342,
        0.0,
        "open",
        "-34.05:150.83",
        ("macarthur fc", "麦克阿瑟fc"),
    ),
    VenueRecord(
        "club_newcastle_jets",
        "newcastle jets",
        -32.9189,
        151.7266,
        0.0,
        "open",
        "-32.92:151.73",
        ("newcastle jets", "纽卡斯尔喷气机"),
    ),
    VenueRecord(
        "club_shanghai_port",
        "shanghai port",
        31.2397,
        121.6085,
        0.0,
        "open",
        "31.24:121.61",
        ("shanghai port", "上海海港"),
    ),
    VenueRecord(
        "club_shanghai_shenhua",
        "shanghai shenhua",
        31.1833,
        121.4375,
        0.0,
        "open",
        "31.18:121.44",
        ("shanghai shenhua", "上海申花"),
    ),
    VenueRecord(
        "club_shandong_taishan",
        "shandong taishan",
        36.6476,
        117.1072,
        0.0,
        "open",
        "36.65:117.11",
        ("shandong taishan", "山东泰山"),
    ),
    VenueRecord(
        "club_buriram_united",
        "buriram united",
        14.966,
        103.0942,
        0.0,
        "open",
        "14.97:103.09",
        ("buriram united", "武里南联"),
    ),
    VenueRecord(
        "club_johor_darul_tazim",
        "johor darul ta'zim",
        1.4936,
        103.6194,
        0.0,
        "open",
        "1.49:103.62",
        ("johor darul ta'zim", "柔佛新山", "柔佛dt"),
    ),
)


def build_venue_index(venues: Sequence[VenueRecord]) -> dict[str, VenueRecord]:
    """Build case-insensitive lookup index keyed by id, name, and all aliases."""
    index: dict[str, VenueRecord] = {}
    for item in venues:
        for key in (item.venue_id, item.name, *item.aliases):
            norm = key.strip().lower()
            if norm:
                index[norm] = item
    return index


DEFAULT_VENUE_INDEX: dict[str, VenueRecord] = build_venue_index(CANONICAL_VENUES)
DEFAULT_VENUE_COORDS: dict[str, tuple[float, float]] = {
    alias.strip().lower(): (v.lat, v.lon)
    for v in CANONICAL_VENUES
    for alias in (v.name, *v.aliases)
    if alias.strip()
}


def seed_canonical_venues(conn: sqlite3.Connection) -> int:
    """Idempotently seed ``reference.venues`` from ``CANONICAL_VENUES``."""
    if not _table_exists(conn, "venues"):
        return 0
    now = datetime.now(UTC).isoformat(timespec="seconds")
    rows = [
        (
            v.venue_id,
            v.name,
            v.home_team_canonical,
            v.competition,
            None,
            v.lat,
            v.lon,
            v.elevation_m,
            v.timezone,
            v.roof_type,
            v.surface,
            v.stadium_cluster or f"{round(v.lat, 2)}:{round(v.lon, 2)}",
            json.dumps(list(v.aliases), ensure_ascii=False),
            "registry",
            now,
        )
        for v in CANONICAL_VENUES
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO venues (
            venue_id, canonical_name, home_team_canonical, competition, city,
            latitude, longitude, altitude_m, timezone, roof_type, surface,
            stadium_cluster, aliases_json, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    return len(rows)


def resolve_venue(
    query: str,
    *,
    conn: sqlite3.Connection | None = None,
    overrides: Mapping[str, VenueRecord] | None = None,
) -> VenueRecord | None:
    """Resolve venue by id, canonical name, or alias (DB-first, fallback)."""
    norm = query.strip().lower()
    if not norm:
        return None
    if overrides:
        hit = build_venue_index(tuple(overrides.values())).get(norm)
        if hit is not None:
            return hit
    if conn is not None and _table_exists(conn, "venues"):
        for row in conn.execute(
            "SELECT venue_id, canonical_name, latitude, longitude, altitude_m, "
            "roof_type, stadium_cluster, aliases_json, competition, timezone, "
            "surface, home_team_canonical FROM venues"
        ).fetchall():
            aliases_raw = json.loads(row[7] or "[]")
            aliases = tuple(str(a) for a in aliases_raw)
            keys = {str(row[0]).lower(), str(row[1]).lower()}
            keys.update(a.strip().lower() for a in aliases)
            if row[11]:
                keys.add(str(row[11]).strip().lower())
            if norm in keys:
                return VenueRecord(
                    venue_id=str(row[0]),
                    name=str(row[1]),
                    lat=float(row[2]),
                    lon=float(row[3]),
                    elevation_m=float(row[4]),
                    roof_type=str(row[5]),
                    stadium_cluster=str(row[6]),
                    aliases=aliases,
                    competition=str(row[8]) if row[8] is not None else None,
                    timezone=str(row[9]),
                    surface=str(row[10]),
                    home_team_canonical=str(row[11]) if row[11] is not None else None,
                )
    return DEFAULT_VENUE_INDEX.get(norm)


def resolve_fixture_stadium_cluster(
    conn: sqlite3.Connection, fixture_id: int
) -> str | None:
    """Resolve ``stadium_cluster`` for ``fixture_id`` via home team venue lookup."""
    if not _table_exists(conn, "fixtures") or not _table_exists(conn, "teams"):
        return None
    row = conn.execute(
        "SELECT t.canonical_name FROM fixtures f "
        "JOIN teams t ON t.id = f.home_team_id WHERE f.id = ?",
        (fixture_id,),
    ).fetchone()
    if row is None:
        return None
    venue = resolve_venue(str(row[0]), conn=conn)
    return venue.stadium_cluster if venue is not None else None


def extract_venues_from_srct_archive(
    store: _BronzeReader, conn: sqlite3.Connection
) -> dict[str, int]:
    """Zero-network scan of archived Source T detail bronze venue labels."""
    seen_names: set[str] = set()
    matched = 0
    for line in store.iter_bronze_lines("srct", "match_detail"):
        try:
            env = json.loads(line)
        except ValueError:
            continue
        payload = env.get("payload")
        if not isinstance(payload, dict):
            continue
        meta = payload.get("meta")
        meta_venue = meta.get("venue") if isinstance(meta, dict) else None
        raw_venue = (
            meta_venue
            if isinstance(meta_venue, str) and meta_venue.strip()
            else payload.get("venue")
        )
        if not isinstance(raw_venue, str) or not raw_venue.strip():
            continue
        label = raw_venue.strip()
        if label in seen_names:
            continue
        seen_names.add(label)
        if resolve_venue(label, conn=conn) is not None:
            matched += 1
    return {
        "unique_labels": len(seen_names),
        "matched": matched,
        "unmatched": len(seen_names) - matched,
    }
