"""アプリの画面と、スライド用の地図画像を撮る（ヘッドレスブラウザを使用）。

使い方:
    python pipeline/screenshots.py --region <地域id> --hub <起点名>
出力: results/<地域id>/figures/*.png
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import http.server
import threading
from urllib.parse import urlencode

from playwright.async_api import async_playwright

from region import ROOT, load_region

PHONE = {"width": 390, "height": 844}
WIDE = {"width": 1200, "height": 900}


def serve(directory, port: int) -> http.server.ThreadingHTTPServer:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def shoot(region_id: str, hub: str, out_dir, port: int) -> None:
    views = [
        # (ファイル名, 画面サイズ, 条件, 地図だけを撮るか)
        ("phone_bus_12", PHONE, {"mode": "bus", "hour": 12, "zoom": 12.3}, False),
        ("phone_latest", PHONE, {"mode": "latest", "zoom": 12.3}, False),
        ("phone_bike", PHONE, {"mode": "bike", "zoom": 11.6}, False),
        ("map_walk", WIDE, {"mode": "walk", "zoom": 12.5}, True),
        ("map_walk_pins", WIDE, {"mode": "walk", "zoom": 13.4, "pins": "grocery,medical,convenience"}, True),
        ("map_bus_12", WIDE, {"mode": "bus", "hour": 12, "zoom": 12.5}, True),
        ("map_bus_21", WIDE, {"mode": "bus", "hour": 21, "zoom": 12.5}, True),
        ("map_bus_22", WIDE, {"mode": "bus", "hour": 22, "zoom": 12.5}, True),
        ("map_bike", WIDE, {"mode": "bike", "zoom": 11.5}, True),
        ("map_latest", WIDE, {"mode": "latest", "zoom": 12.5}, True),
    ]
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        for name, vp, q, map_only in views:
            page = await browser.new_page(viewport=vp, device_scale_factor=2)
            url = f"http://127.0.0.1:{port}/?" + urlencode({"region": region_id, "hub": hub, **q})
            await page.goto(url)
            await page.wait_for_selector('body[data-ready="1"]', timeout=60000)
            await page.wait_for_load_state("networkidle")
            await page.wait_for_timeout(2500)  # 地図タイルの描画を待つ
            target = page.locator("#map") if map_only else page
            await target.screenshot(path=str(out_dir / f"{name}.png"))
            print("saved", name)
            await page.close()
        await browser.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True)
    ap.add_argument("--hub", help="起点名（省略時は地域設定の先頭）")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    region = load_region(args.region)
    hub = args.hub or region.hubs[0]
    out_dir = region.results_dir / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    srv = serve(ROOT / "app", args.port)
    try:
        asyncio.run(shoot(region.id, hub, out_dir, args.port))
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
