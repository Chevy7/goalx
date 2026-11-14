from e45_lib import *
basket, residual = replication_map()
print("完备格:", sorted(basket))
print("完备数:", len(basket), " 残差数:", len(residual))
for k in sorted(residual):
    print(f"  残差 {k}: 兄弟={residual[k]}")
# 结算自检
assert crs_cell_key(0,0)=="s00s00" and crs_cell_key(1,1)=="s01s01"
assert crs_cell_key(4,3)=="s-1sh" and crs_cell_key(3,4)=="s-1sa" and crs_cell_key(4,4)=="s-1sd"
assert crs_cell_key(5,2)=="s05s02" and crs_cell_key(2,5)=="s02s05" and crs_cell_key(6,1)=="s-1sh"
assert had_dir(2,1)=="h" and had_dir(1,1)=="d" and had_dir(0,3)=="a"
assert ttg_band(5)==5 and ttg_band(9)==7
assert hhad_dir(2,0,-1.0)=="h" and hhad_dir(1,0,-1.0)=="d" and hhad_dir(1,0,-1.0)=="d"
assert hhad_dir(1,0,-1.0)=="d" and hhad_dir(0,0,-1.0)=="a" and hhad_dir(0,0,1.0)=="h"
# 粗格比分集抽查
assert set(coarse_scores("H",1))=={(1,0)}
assert set(coarse_scores("D",2))=={(1,1)}
assert set(coarse_scores("H",3))=={(3,0),(2,1)}
assert {crs_cell_key(h,a) for h,a in coarse_scores("D",7)}=={"s-1sd"}
assert {crs_cell_key(h,a) for h,a in coarse_scores("H",7)}=={"s05s02","s-1sh"}
assert residual.get("s-1sh")==["s05s02"] and residual.get("s-1sa")==["s02s05"]
assert len(residual)==22 and len(basket)+len(residual)==31
assert (5,2) in coarse_scores("H",7) and (4,3) in coarse_scores("H",7)
# 窗/季
assert season_y0("2016-06-15")==2015 and season_y0("2016-07-01")==2016
assert window_of_season(2021)=="search" and window_of_season(2023)=="validation" and window_of_season(2025)=="confirmation" and window_of_season(2026) is None
assert heat_band(1.9)=="<2" and heat_band(4.0)=="4-8" and heat_band(8.0)=="4-8" and heat_band(8.01)==">8"
assert major_window("2018-06-20")=="世界杯2018" and major_window("2018-08-20") is None
# Shin 抽查
import numpy as np
p = shin_probs(np.array([2.5,3.2,3.0]))
assert abs(sum(p)-1)<1e-9, p
# round_stakes 抽查（票 22 行为）
s = round_stakes([0.7,0.3], 600); assert sum(s)==600 and all(x>0 and x%2==0 for x in s), s
print("lib 自检全过")
