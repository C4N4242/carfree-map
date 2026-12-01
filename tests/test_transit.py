"""時刻表の到達計算の単体テスト（ネットワーク接続なし）。"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))

from transit import INF, Timetable, earliest_arrival, latest_departure, parse_hms  # noqa: E402
from walk_network import bike_factor  # noqa: E402


class FakeWalks:
    def __init__(self, n, foot):
        self.foot = [[] for _ in range(n)]
        self.foot_rev = [[] for _ in range(n)]
        for (a, b), t in foot.items():
            self.foot[a].append((b, t))
            self.foot_rev[b].append((a, t))


def tt_of(conns, n):
    c = pd.DataFrame(conns, columns=["trip", "u", "v", "dep", "arr"]).sort_values(["dep", "arr"])
    return Timetable(stops=pd.DataFrame({"key": range(n)}), dep_stop=c.u.to_numpy(), arr_stop=c.v.to_numpy(),
                     dep_t=c.dep.to_numpy(float), arr_t=c.arr.to_numpy(float), trip=c.trip.to_numpy())


H = 3600
# 停留所 0(起点) → 1 → 2 を走る便0（8:00発）と便1（9:00発）、停留所 3 は 2 から徒歩 2 分
TT = tt_of([(0, 0, 1, 8 * H, 8 * H + 300), (0, 1, 2, 8 * H + 300, 8 * H + 600),
            (1, 0, 1, 9 * H, 9 * H + 300), (1, 1, 2, 9 * H + 300, 9 * H + 600),
            (2, 2, 0, 20 * H, 20 * H + 600)], 4)
W = FakeWalks(4, {(2, 3): 120.0, (3, 2): 120.0})


def test_parse_hms_after_midnight():
    assert parse_hms("25:10:00") == 25 * H + 600
    assert np.isnan(parse_hms(""))


def test_earliest_arrival_with_transfer_walk():
    arr = earliest_arrival(TT, W, {0: 0.0}, 7 * H + 3000, 30 * 60)
    assert arr[2] == 8 * H + 600
    assert arr[3] == 8 * H + 720            # 停留所 2 から徒歩 2 分
    late = earliest_arrival(TT, W, {0: 0.0}, 8 * H + 1, 30 * 60)
    assert late[1] == INF                   # 8:00 の便に乗り遅れ、9:00 の便は 30 分の範囲外


def test_latest_departure_back_home():
    latest = latest_departure(TT, W, {0: 0.0})
    assert latest[0] == INF                 # 起点は常に戻れる
    assert latest[2] == 20 * H              # 20:00 の便が最後
    assert latest[3] == 20 * H - 120        # 徒歩 2 分ぶん早く出る
    assert latest[1] == 9 * H + 300         # 1 から 9:05 の便で 2 へ行き、20:00 の便に乗り継ぐ


def test_bike_factor():
    assert bike_factor(0.0) == 1.0
    assert bike_factor(0.05) == pytest.approx(0.6)
    assert bike_factor(-0.2) == 1.3
