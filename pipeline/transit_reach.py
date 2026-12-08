"""起点から、時刻ごとに「行って、過ごして、帰ってこられる」施設の数を、移動手段別に求める。

移動手段:
  walk  徒歩のみ
  bus   徒歩 + バス（時刻表どおりの乗り継ぎ）
  bike  自転車（シェアサイクルを想定。時刻に左右されない）

指標（起点を各時刻に出発、所要 budget 分以内）:
  reach      その時刻に出て budget 分以内に着ける施設の数
  roundtrip  さらに stay 分過ごしてから、起点へ戻れる施設の数（徒歩・自転車は常に戻れる）

出力（results/<地域id>/）:
  transit_<日付>.csv         起点 × 時刻 × 手段 × 分類 の施設数
  last_return_<日付>.csv     12時にバスで行ける施設ごとの「起点へ戻れる最終出発時刻」
  transit_summary_<日付>.md  要約
  app/<地域id>/*.json        アプリ用の到達時間データ（150m 四方の格子）

使い方:
    python pipeline/transit_reach.py --region <地域id> --date 2026-12-08
"""

from __future__ import annotations

import argparse
import json
from datetime import date

import numpy as np
import osmnx as ox
import pandas as pd
from pyproj import Transformer
from scipy.spatial import cKDTree

from hub_walk import SNAP_K, SOURCE_RADIUS_M, hub_stops, project_points, walk_times
from pois import fetch_pois, load_categories
from region import ROOT, load_region
from transit import (INF, StopWalks, earliest_arrival, fmt_hm, latest_departure, load_timetable,
                     node_latest_from_stops, node_times_from_stops)
from walk_network import add_bike_times, build_walk_graph

TRANSFER_WALK_S = 600   # 乗り換え・バス停から目的地までの徒歩の上限 [秒]
HOME_WALK_S = 900       # 起点まで歩いて帰れるとみなす上限 [秒]
STOP_SNAP_MAX_M = 300   # 道路から離れすぎた停留所は使わない
GRID_M = 150            # アプリ用の格子の大きさ [m]
APP_HOURS = [7, 9, 12, 15, 18, 19, 20, 21, 22]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True)
    ap.add_argument("--date", type=date.fromisoformat, required=True)
    ap.add_argument("--budget", type=int, default=30, help="片道の所要時間の上限 [分]")
    ap.add_argument("--stay", type=int, default=60, help="目的地で過ごす時間 [分]")
    ap.add_argument("--hours", default="6-23", help="出発時刻（時）の範囲")
    ap.add_argument("--bike-speed", type=float, default=250.0, help="平坦な道での自転車の速さ [m/分]")
    args = ap.parse_args()

    region = load_region(args.region)
    budget, stay = args.budget * 60, args.stay * 60
    h0, h1 = (int(x) for x in args.hours.split("-"))
    hours = list(range(h0, h1 + 1))
    v0 = region.walk.speed_m_per_min * region.walk.weather_factor / 60.0

    print("道路網を準備しています…")
    G, _ = build_walk_graph(region)
    add_bike_times(G, args.bike_speed)
    R = G.reverse(copy=True)
    pois = fetch_pois(region)

    Gp = ox.project_graph(G)
    crs = Gp.graph["crs"]
    node_ids = np.array(list(Gp.nodes))
    node_index = {n: i for i, n in enumerate(node_ids)}
    node_xy = np.array([[Gp.nodes[n]["x"], Gp.nodes[n]["y"]] for n in node_ids])
    tree = cKDTree(node_xy)

    poi_xy = project_points(pois["lon"].values, pois["lat"].values, crs)
    k = min(SNAP_K, len(node_ids))
    pd_, pi_ = tree.query(poi_xy, k=k)
    poi_cand, poi_snap_s = pi_.reshape(len(pois), k), pd_.reshape(len(pois), k) / v0

    print("時刻表を読み込んでいます…")
    tt = load_timetable([(f.id, f.zip_path) for f in region.feeds], args.date)
    stop_xy = project_points(tt.stops["lon"].values, tt.stops["lat"].values, crs)
    sd, si = tree.query(stop_xy)
    usable = sd <= STOP_SNAP_MAX_M
    print(f"停留所 {len(tt.stops)}（道路網に結び付けたもの {usable.sum()}）、区間 {len(tt.dep_t):,}")
    walks = StopWalks(G, node_index, si, sd / v0, "walk_s", TRANSFER_WALK_S, usable=usable)

    cats = load_categories()
    global TO_LONLAT
    TO_LONLAT = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    rows, last_rows, app = [], [], {"region": region.name, "date": str(args.date), "budget_min": args.budget,
                                     "stay_min": args.stay, "grid_m": GRID_M, "hours": APP_HOURS,
                                     "categories": [{"id": c["id"], "name": c["name"]} for c in cats], "hubs": {}}
    for hub in region.hubs:
        print(f"[{hub}]")
        hs = hub_stops(region, hub)
        hxy = project_points(hs["stop_lon"].values, hs["stop_lat"].values, crs)
        start = {}
        for xy in hxy:
            for i in set(tree.query_ball_point(xy, SOURCE_RADIUS_M)) | {int(tree.query(xy)[1])}:
                start[node_ids[i]] = min(start.get(node_ids[i], INF), float(np.hypot(*(node_xy[i] - xy))) / v0)

        def to_array(dist: dict) -> np.ndarray:
            a = np.full(len(node_ids), INF)
            for n, t in dist.items():
                a[node_index[n]] = t
            return a

        T_walk = to_array(walk_times(G, start, "walk_s", budget))
        T_bike = to_array(walk_times(G, start, "bike_s", budget))
        T_home = to_array(walk_times(R, start, "walk_s", HOME_WALK_S))  # 各点から起点まで歩く時間

        stop_walk = T_walk[si] + sd / v0
        access = {int(s): float(t) for s, t in enumerate(stop_walk) if usable[s] and t <= budget}
        home_stops = {int(s): float(t) for s, t in enumerate(T_home[si] + sd / v0) if usable[s] and t <= HOME_WALK_S}
        latest = latest_departure(tt, walks, home_stops)
        L = node_latest_from_stops(walks, latest, home=np.where(np.isfinite(T_home), INF, -INF))

        poi_tw = np.min(T_walk[poi_cand] + poi_snap_s, axis=1)
        poi_tb = np.min(T_bike[poi_cand] + poi_snap_s * v0 / (args.bike_speed / 60.0), axis=1)
        poi_L = np.max(L[poi_cand] - poi_snap_s, axis=1)

        hlon, hlat = float(hs["stop_lon"].mean()), float(hs["stop_lat"].mean())
        app_hub = {"lon": round(hlon, 6), "lat": round(hlat, 6), "walk": grid(node_xy, T_walk), "bike": grid(node_xy, T_bike), "bus": {}, "latest": grid_latest(node_xy, L)}
        for h in hours:
            t0 = h * 3600
            arr = earliest_arrival(tt, walks, access, t0, budget)
            T_bus = node_times_from_stops(walks, arr, t0, budget, base=T_walk)
            poi_t = np.min(T_bus[poi_cand] + poi_snap_s, axis=1)
            reach = {"walk": poi_tw <= budget, "bus": poi_t <= budget, "bike": poi_tb <= budget}
            # 歩いて行ける場所は歩いて帰れるので、バスの帰りがなくても往復できる
            back = {"walk": reach["walk"], "bike": reach["bike"],
                    "bus": (reach["bus"] & (t0 + poi_t + stay <= poi_L)) | reach["walk"]}
            for mode in ("walk", "bus", "bike"):
                for c in cats:
                    m = (pois["category"] == c["id"]).values
                    rows.append(dict(hub=hub, hour=h, mode=mode, category=c["id"],
                                     reach=int((reach[mode] & m).sum()), roundtrip=int((back[mode] & m).sum())))
            if h in APP_HOURS:
                app_hub["bus"][str(h)] = grid(node_xy, T_bus)
            if h == 12:
                sel = reach["bus"] & pois["category"].isin(["entertainment", "commercial", "grocery"]).values
                for i in np.flatnonzero(sel):
                    last_rows.append(dict(hub=hub, category=pois["category"].iat[i], name=pois["name"].iat[i],
                                          minutes_from_hub=round(poi_t[i] / 60), latest_return=fmt_hm(poi_L[i]) if poi_L[i] < INF else "徒歩圏"))
        sub = pd.DataFrame([r for r in rows if r["hub"] == hub])
        app_hub["counts"] = {
            mode: {str(h): {r.category: [int(r.reach), int(r.roundtrip)] for r in g.itertuples()} for h, g in sub[sub["mode"] == mode].groupby("hour")}
            for mode in ("walk", "bus", "bike")
        }
        app["hubs"][hub] = app_hub

    out = pd.DataFrame(rows)
    rd = region.results_dir
    rd.mkdir(parents=True, exist_ok=True)
    out.to_csv(rd / f"transit_{args.date}.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(last_rows, columns=["hub", "category", "name", "minutes_from_hub", "latest_return"]).sort_values(["hub", "category", "name"]).to_csv(rd / f"last_return_{args.date}.csv", index=False, encoding="utf-8-sig")
    md = summary(region, args, out, cats)
    (rd / f"transit_summary_{args.date}.md").write_text(md, encoding="utf-8")
    ad = ROOT / "app" / "data" / region.id
    ad.mkdir(parents=True, exist_ok=True)
    (ad / "reach.json").write_text(json.dumps(app, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    # 施設の一覧 [分類, 名前, 緯度, 経度]（アプリのピン表示用）
    poi_rows = [[c, n if isinstance(n, str) else "", round(float(a), 6), round(float(o), 6)]
                for c, n, a, o in pois[["category", "name", "lat", "lon"]].itertuples(index=False)]
    (ad / "pois.json").write_text(json.dumps(poi_rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    regions = sorted(p.parent.name for p in (ROOT / "app" / "data").glob("*/reach.json"))
    (ROOT / "app" / "data" / "regions.json").write_text(json.dumps(regions, ensure_ascii=False), encoding="utf-8")
    print(md)


TO_LONLAT: Transformer | None = None


def cell_lonlat(gx: np.ndarray, gy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lon, lat = TO_LONLAT.transform((gx + 0.5) * GRID_M, (gy + 0.5) * GRID_M)
    return np.round(lon, 5), np.round(lat, 5)


def grid(node_xy: np.ndarray, T: np.ndarray) -> list:
    """到達できる点を GRID_M 四方の格子にまとめ、[格子中心の経度, 緯度, 分] の一覧にする。"""
    ok = np.isfinite(T)
    if not ok.any():
        return []
    df = pd.DataFrame({"gx": (node_xy[ok, 0] // GRID_M).astype(int), "gy": (node_xy[ok, 1] // GRID_M).astype(int), "t": T[ok]})
    g = df.groupby(["gx", "gy"])["t"].min().reset_index()
    lon, lat = cell_lonlat(g["gx"].to_numpy(), g["gy"].to_numpy())
    return [[float(a), float(b), int(round(c / 60))] for a, b, c in zip(lon, lat, g["t"])]


def grid_latest(node_xy: np.ndarray, L: np.ndarray) -> list:
    """格子ごとの「起点へ戻れる最終出発時刻」[経度, 緯度, 分（0時基準）]。徒歩で戻れる格子は -1。"""
    ok = L > -INF
    df = pd.DataFrame({"gx": (node_xy[ok, 0] // GRID_M).astype(int), "gy": (node_xy[ok, 1] // GRID_M).astype(int), "L": L[ok]})
    g = df.groupby(["gx", "gy"])["L"].max().reset_index()
    lon, lat = cell_lonlat(g["gx"].to_numpy(), g["gy"].to_numpy())
    return [[float(a), float(b), -1 if not np.isfinite(c) else int(c // 60)] for a, b, c in zip(lon, lat, g["L"])]


def summary(region, args, out: pd.DataFrame, cats: list) -> str:
    names = {c["id"]: c["name"] for c in cats}
    lines = [f"# 時刻別の行動範囲（{region.name}、{args.date}）", "",
             f"起点を各時刻に出発し、{args.budget}分以内に着いて{args.stay}分過ごし、起点に戻れる施設の数（roundtrip）。",
             "徒歩・自転車は時刻に関係なく戻れるものとする。地図データ © OpenStreetMap contributors (ODbL)", ""]
    for hub in region.hubs:
        sub = out[out["hub"] == hub]
        lines += [f"## {hub}（全分類の合計）", "", "| 出発 | 徒歩 | バス+徒歩 | 自転車 |", "|---|---|---|---|"]
        tot = sub.groupby(["hour", "mode"])["roundtrip"].sum().unstack()
        for h, r in tot.iterrows():
            lines.append(f"| {h}:00 | {r.get('walk', 0)} | {r.get('bus', 0)} | {r.get('bike', 0)} |")
        lines += ["", "分類別（12時 / 21時、バス+徒歩）", "", "| 分類 | 12時 | 21時 |", "|---|---|---|"]
        b = sub[sub["mode"] == "bus"].pivot_table(index="category", columns="hour", values="roundtrip")
        for c in cats:
            lines.append(f"| {names[c['id']]} | {int(b.loc[c['id']].get(12, 0))} | {int(b.loc[c['id']].get(21, 0))} |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
