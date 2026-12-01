"""時刻表（GTFS）と徒歩の道路網を組み合わせた到達時間の計算。

- 前向き（出発 → 到着）: Connection Scan Algorithm で、起点を時刻 t0 に出たとき各停留所に
  最も早く着く時刻を求める。乗り換え時の徒歩は道路網上の徒歩時間を使う。
- 後ろ向き（帰り）: 同じ方法を逆順に適用し、各停留所から起点へ戻れる最も遅い出発時刻を求める。
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from datetime import date

import networkx as nx
import numpy as np
import pandas as pd

from gtfs_hubs import active_services, read

INF = float("inf")


def parse_hms(s) -> float:
    """'25:10:00' のような 24 時超えも含む時刻を、当日 0 時からの秒に変換する。"""
    if not isinstance(s, str) or not s.strip():
        return np.nan
    h, m, sec = (int(x) for x in s.strip().split(":"))
    return h * 3600 + m * 60 + sec


def fmt_hm(sec: float) -> str:
    if not np.isfinite(sec):
        return "-"
    sec = int(round(sec))
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}"


@dataclass
class Timetable:
    stops: pd.DataFrame        # key, stop_name, lat, lon（行番号が停留所番号）
    dep_stop: np.ndarray       # 区間ごとの出発停留所番号（出発時刻の昇順）
    arr_stop: np.ndarray
    dep_t: np.ndarray          # 秒
    arr_t: np.ndarray
    trip: np.ndarray           # 便番号


def load_timetable(feeds: list[tuple[str, object]], d: date) -> Timetable:
    """運行日 d に走る便の、隣り合う停留所間の区間を出発時刻順に並べる。"""
    stops_all, conns = [], []
    for fid, path in feeds:
        with zipfile.ZipFile(path) as z:
            stops = read(z, "stops.txt")
            trips = read(z, "trips.txt")
            st = read(z, "stop_times.txt")
            services = active_services(read(z, "calendar.txt"), read(z, "calendar_dates.txt"), d)
        stops = stops.assign(key=fid + ":" + stops["stop_id"])
        stops_all.append(stops[["key", "stop_name", "stop_lat", "stop_lon"]])
        trips = trips[trips["service_id"].isin(services)]
        st = st[st["trip_id"].isin(trips["trip_id"])].copy()
        if st.empty:
            continue
        st["seq"] = st["stop_sequence"].astype(int)
        st = st.sort_values(["trip_id", "seq"])
        st["arr"] = st["arrival_time"].map(parse_hms)
        st["dep"] = st["departure_time"].map(parse_hms)
        st["arr"] = st["arr"].fillna(st["dep"])
        st["dep"] = st["dep"].fillna(st["arr"])
        st["key"] = fid + ":" + st["stop_id"]
        st["trip_key"] = fid + ":" + st["trip_id"]
        nxt = st.groupby("trip_id").shift(-1)
        c = pd.DataFrame({"trip": st["trip_key"], "u": st["key"], "v": nxt["key"], "dep": st["dep"], "arr": nxt["arr"]}).dropna()
        conns.append(c)
    stops = pd.concat(stops_all, ignore_index=True).drop_duplicates("key").reset_index(drop=True)
    stops = stops.rename(columns={"stop_lat": "lat", "stop_lon": "lon"}).astype({"lat": float, "lon": float})
    conns = pd.concat(conns, ignore_index=True).sort_values(["dep", "arr"]).reset_index(drop=True)
    idx = pd.Series(np.arange(len(stops)), index=stops["key"])
    trip_codes, _ = pd.factorize(conns["trip"])
    return Timetable(
        stops=stops,
        dep_stop=idx[conns["u"]].to_numpy(),
        arr_stop=idx[conns["v"]].to_numpy(),
        dep_t=conns["dep"].to_numpy(float),
        arr_t=conns["arr"].to_numpy(float),
        trip=trip_codes,
    )


class StopWalks:
    """停留所と道路網の間の徒歩時間（各停留所から max_s 秒以内の点）。"""

    def __init__(self, G: nx.MultiDiGraph, node_index: dict, stop_node: np.ndarray, stop_snap_s: np.ndarray,
                 weight: str, max_s: float, usable: np.ndarray | None = None):
        self.n_nodes = len(node_index)
        usable = np.ones(len(stop_node), dtype=bool) if usable is None else usable
        empty = (np.zeros(0, int), np.zeros(0, float))
        R = G.reverse(copy=False)
        node_list = list(node_index)
        self.fwd, self.rev = [], []  # 停留所 → 点 / 点 → 停留所 （点番号の配列, 秒の配列）
        for s, n in enumerate(stop_node):
            if not usable[s]:
                self.fwd.append(empty)
                self.rev.append(empty)
                continue
            n = node_list[n]
            for graph, out in ((G, self.fwd), (R, self.rev)):
                dist = nx.single_source_dijkstra_path_length(graph, n, cutoff=max_s, weight=weight)
                ids = np.fromiter((node_index[k] for k in dist), int, len(dist))
                secs = np.fromiter(dist.values(), float, len(dist)) + stop_snap_s[s]
                out.append((ids, secs))
        # 停留所間の乗り換え徒歩（停留所の点同士）
        node_to_stops: dict[int, list[int]] = {}
        for s, n in enumerate(stop_node):
            if usable[s]:
                node_to_stops.setdefault(int(n), []).append(s)
        self.foot: list[list[tuple[int, float]]] = []
        for s, (ids, secs) in enumerate(self.fwd):
            lst = []
            for i, t in zip(ids, secs):
                for w in node_to_stops.get(int(i), ()):
                    if w != s:
                        lst.append((w, float(t + stop_snap_s[w])))
            self.foot.append(lst)
        self.foot_rev: list[list[tuple[int, float]]] = [[] for _ in stop_node]
        for s, lst in enumerate(self.foot):
            for w, t in lst:
                self.foot_rev[w].append((s, t))


def earliest_arrival(tt: Timetable, walks: StopWalks, access: dict[int, float], t0: float, budget: float) -> np.ndarray:
    """起点を t0 に出発したときの各停留所への最早到着時刻（秒）。access: 停留所番号 → 起点からの徒歩秒。"""
    n = len(tt.stops)
    arr = np.full(n, INF)
    for s, a in access.items():
        arr[s] = min(arr[s], t0 + a)
    t_end = t0 + budget
    on_trip = np.zeros(tt.trip.max() + 1, dtype=bool)
    i0 = int(np.searchsorted(tt.dep_t, t0))
    i1 = int(np.searchsorted(tt.dep_t, t_end, side="right"))
    for i in range(i0, i1):
        u, v, dep, a, tr = tt.dep_stop[i], tt.arr_stop[i], tt.dep_t[i], tt.arr_t[i], tt.trip[i]
        if on_trip[tr] or arr[u] <= dep:
            on_trip[tr] = True
            if a < arr[v] and a <= t_end:
                arr[v] = a
                for w, ft in walks.foot[v]:
                    if a + ft < arr[w]:
                        arr[w] = a + ft
    return arr


def latest_departure(tt: Timetable, walks: StopWalks, home_stops: dict[int, float]) -> np.ndarray:
    """各停留所から起点へ戻れる最も遅い出発時刻（秒）。home_stops: 起点まで歩いて戻れる停留所 → 徒歩秒。
    起点まで歩いて戻れる停留所は時刻に関係なく戻れるため INF。"""
    n = len(tt.stops)
    latest = np.full(n, -INF)
    for s in home_stops:
        latest[s] = INF
    ok = np.zeros(tt.trip.max() + 1, dtype=bool)
    for i in range(len(tt.dep_t) - 1, -1, -1):
        u, v, dep, a, tr = tt.dep_stop[i], tt.arr_stop[i], tt.dep_t[i], tt.arr_t[i], tt.trip[i]
        if ok[tr] or a <= latest[v]:
            ok[tr] = True
            if dep > latest[u]:
                latest[u] = dep
                for w, ft in walks.foot_rev[u]:
                    if dep - ft > latest[w]:
                        latest[w] = dep - ft
    return latest


def node_times_from_stops(walks: StopWalks, stop_arr: np.ndarray, t0: float, budget: float, base: np.ndarray | None = None) -> np.ndarray:
    """停留所への到着時刻から、各点に着くまでの所要時間（秒, t0 基準）。base: 起点から直接歩いた所要時間。"""
    T = np.full(walks.n_nodes, INF) if base is None else base.copy()
    for s in np.flatnonzero(stop_arr <= t0 + budget):
        ids, secs = walks.fwd[s]
        np.minimum.at(T, ids, stop_arr[s] - t0 + secs)
    T[T > budget] = INF
    return T


def node_latest_from_stops(walks: StopWalks, latest: np.ndarray, home: np.ndarray | None = None) -> np.ndarray:
    """各点から起点へ戻れる最も遅い出発時刻（秒）。home: 起点まで歩いて戻れる点は INF。"""
    L = np.full(walks.n_nodes, -INF) if home is None else home.copy()
    for s in np.flatnonzero(latest > -INF):
        ids, secs = walks.rev[s]
        np.maximum.at(L, ids, latest[s] - secs)
    return L
