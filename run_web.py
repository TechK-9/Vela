"""以浏览器 Web 模式启动应用（内置本地 Rive 资源，不依赖外部 CDN）。

为什么需要本地 Rive：
Flet Web 客户端启动时会加载 Rive 动画运行时，默认硬编码从
`https://cdn.jsdelivr.net/npm/@rive-app/flutter-native-wasm@44.0.0/` 拉取。
在 jsdelivr 被网络重置（ERR_CONNECTION_RESET）的环境下，页面会永远卡在
加载画面。这里把客户端二进制里的 CDN 前缀**等长替换**为本服务地址，
并把 Rive 文件从本地 `.web_runtime/rive/` 返回，彻底绕开该 CDN。

用法：python3 run_web.py [--port 8560]
数据仍读写项目目录（与源码直接运行一致）。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import flet as ft
import flet_web
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, Response

import main

BASE = Path(__file__).resolve().parent
RIVE_DIR = BASE / ".web_runtime" / "rive"
CDN_PREFIX = "https://cdn.jsdelivr.net/npm/@rive-app/flutter-native-wasm@44.0.0/"
ALLOWED_FILES = {"rive_native.js", "rive_native.wasm"}


def build_app(port: int) -> FastAPI:
    # 等长本地前缀：与 CDN 前缀字节数完全一致，直接替换 Wasm/JS 字符串字面量
    scheme_host = f"http://localhost:{port}/"
    need_folder_len = len(CDN_PREFIX) - len(scheme_host) - 1
    if need_folder_len < 2:
        raise ValueError("端口太短，无法构造等长路径")
    folder = "r" + "x" * (need_folder_len - 1)
    local_prefix = f"{scheme_host}{folder}/"
    assert len(local_prefix.encode()) == len(CDN_PREFIX.encode())

    # 预先校验本地 Rive 文件齐全
    for sub in ("wasm", "wasm_compatibility"):
        for name in ALLOWED_FILES:
            if not (RIVE_DIR / sub / name).is_file():
                raise FileNotFoundError(
                    f"缺少本地 Rive 资源：{RIVE_DIR / sub / name}"
                )

    inner = ft.run(
        main.main,
        export_asgi_app=True,
        web_renderer=ft.WebRenderer.CANVAS_KIT,
        no_cdn=False,
        assets_dir=str(BASE / "assets"),
    )
    app = FastAPI(title="Vela 词帆 Web")

    app.add_api_route(
        "/favicon.png",
        lambda: FileResponse(BASE / "assets" / "favicon.png", media_type="image/png"),
        methods=["GET"],
    )

    def rive_response(sub: str, filename: str) -> FileResponse:
        media = (
            "application/javascript"
            if filename.endswith(".js")
            else "application/wasm"
        )
        return FileResponse(
            RIVE_DIR / sub / filename,
            media_type=media,
            headers={"Access-Control-Allow-Origin": "*"},
        )

    for prefix_kind in ("wasm", "wasm_compatibility"):
        # 注册在 mount("/") 之前，优先匹配
        app.add_api_route(
            f"/{folder}/{prefix_kind}/{{filename}}",
            lambda filename, pk=prefix_kind: (
                rive_response(pk, filename)
                if filename in ALLOWED_FILES
                else Response(status_code=404)
            ),
            methods=["GET"],
        )

    web_dir = Path(flet_web.__file__).resolve().parent / "web"
    cdn_bytes = CDN_PREFIX.encode("utf-8")
    local_bytes = local_prefix.encode("utf-8")

    patched_js = (
        (web_dir / "main.dart.js")
        .read_bytes()
        .replace(cdn_bytes, local_bytes, 1)
    )
    patched_wasm = (
        (web_dir / "main.dart.wasm")
        .read_bytes()
        .replace(cdn_bytes, local_bytes, 1)
    )

    app.add_api_route(
        "/main.dart.js",
        lambda: Response(
            content=patched_js,
            media_type="application/javascript",
            headers={"Cache-Control": "no-store"},
        ),
        methods=["GET"],
    )
    app.add_api_route(
        "/main.dart.wasm",
        lambda: Response(
            content=patched_wasm,
            media_type="application/wasm",
            headers={"Cache-Control": "no-store"},
        ),
        methods=["GET"],
    )

    app.mount("/", inner)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="启动 Vela 词帆 Web 版")
    parser.add_argument("--port", type=int, default=8560)
    args = parser.parse_args()
    app = build_app(args.port)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=args.port,
        ws="websockets-sansio",
        log_level="info",
    )
