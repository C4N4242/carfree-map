"""アプリ用の到達時間（150m 格子）から、等時線（同じ所要時間の境界線）を作る。

reach.json の格子を平面直角座標に戻して面のデータにし、5分刻み（帰りの最終時刻は1時間刻み）の
境界を求めて GeoJSON にまとめる。出力: app/data/<地域id>/contours.json

使い方:
    python pipeline/contours.py --region <地域id>
"""

from __future__ import annotations

import argparse
import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from pyproj import Transformer  # noqa: E402
from scipy.ndimage import gaussian_filter  # noqa: E402

from region import ROOT  # noqa: E402

MIN_LEVELS = [5, 10, 15, 20, 25, 30]  # 所要時間 [分]
WALK_BACK = 10_000  # 歩いて戻れる格子（-1）を大きな値として扱う
LATEST_LEVELS = [0, 19 * 60, 20 * 60, 21 * 60, 22 * 60, WALK_BACK - 1]  # 戻れる最終時刻 [0時からの分]


def utm_epsg(lon: float, lat: float) -> int:
    return (32600 if lat >= 0 else 32700) + int((lon + 180) // 6) + 1


def contour_set(cells: list, thresholds: list, latest: bool, grid_m: float, to_xy, to_ll, smooth: float = 0.7) -> list:
    """しきい値ごとに「その値以内（帰りの最終は、その時刻以降まで戻れる）の範囲」の面と境界線を返す。
    面は入れ子になるので、重ねて塗ると中心ほど濃くなる。"""
    if not cells:
        return []
    a = np.array(cells, dtype=float)
    x, y = to_xy.transform(a[:, 0], a[:, 1])
    gx = np.round(np.asarray(x) / grid_m - 0.5).astype(int)
    gy = np.round(np.asarray(y) / grid_m - 0.5).astype(int)
    v = a[:, 2].copy()
    if latest:
        v[v < 0] = WALK_BACK
        v = -v  # 「遅くまで戻れる」ほど小さい値にして、しきい値以下の範囲として扱う
        outside = 0.0
    else:
        outside = 45.0
    x0, y0 = gx.min() - 3, gy.min() - 3
    Z = np.full((gy.max() - y0 + 4, gx.max() - x0 + 4), outside)
    Z[gy - y0, gx - x0] = v
    if smooth and not latest:
        Z = gaussian_filter(Z, smooth)
    xs = (np.arange(Z.shape[1]) + x0 + 0.5) * grid_m
    ys = (np.arange(Z.shape[0]) + y0 + 0.5) * grid_m
    out = []
    fig, ax = plt.subplots()
    for t in thresholds:
        tt = -t if latest else t
        lo = Z.min() - 1
        if tt <= lo:
            continue
        cf = ax.contourf(xs, ys, Z, levels=[lo, tt])
        cl = ax.contour(xs, ys, Z, levels=[tt])
        fill, line = [], []
        for paths in _paths(cf):
            for path in paths:
                for ring in path.to_polygons(closed_only=True):
                    if len(ring) >= 4:
                        fill.append(_ll(ring, to_ll))
        for paths in _paths(cl):
            for path in paths:
                for seg in path.to_polygons(closed_only=False):
                    if len(seg) >= 2:
                        line.append(_ll(seg, to_ll))
        if fill:
            out.append({"t": t, "fill": fill, "line": line})
    plt.close(fig)
    return out


def _ll(xy, to_ll) -> list:
    lon, lat = to_ll.transform(xy[:, 0], xy[:, 1])
    return [[round(float(o), 5), round(float(t), 5)] for o, t in zip(lon, lat)]


def _paths(cs):
    """matplotlib の版による違いを吸収し、段ごとの Path の一覧を返す。"""
    if hasattr(cs, "collections"):
        return [c.get_paths() for c in cs.collections]
    return [[p] for p in cs.get_paths()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True)
    args = ap.parse_args()
    ad = ROOT / "app" / "data" / args.region
    d = json.loads((ad / "reach.json").read_text(encoding="utf-8"))
    first = next(iter(d["hubs"].values()))
    epsg = utm_epsg(first["lon"], first["lat"])
    to_xy = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    to_ll = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    g = d["grid_m"]
    out = {"min_levels": MIN_LEVELS, "latest_levels": LATEST_LEVELS, "hubs": {}}
    for hub, h in d["hubs"].items():
        out["hubs"][hub] = {
            "walk": contour_set(h["walk"], MIN_LEVELS, False, g, to_xy, to_ll),
            "bike": contour_set(h["bike"], MIN_LEVELS, False, g, to_xy, to_ll),
            "latest": contour_set(h["latest"], LATEST_LEVELS, True, g, to_xy, to_ll),
            "bus": {k: contour_set(v, MIN_LEVELS, False, g, to_xy, to_ll) for k, v in h["bus"].items()},
        }
    path = ad / "contours.json"
    path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"saved {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
