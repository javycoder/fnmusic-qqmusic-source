#!/usr/bin/env python3
"""扫码登录 QQ 音乐（调用正在运行的 QQ 音乐插件槽位的 account 能力）。

单文件、仅标准库。适用于 fnmusic-ext 3.5.0+ 已安装并启用本音乐源、但管理页
暂未提供第三方音乐源登录面板的场景：

    python3 tools/qq_login.py                          # 默认 http://127.0.0.1:8776
    python3 tools/qq_login.py --base-url http://127.0.0.1:8776 --type qq
    python3 tools/qq_login.py --type wx --timeout 180

流程：调用 POST /source/v1/account {"op":"qr_create","type":"qq|wx"} 生成二维码
（PNG 保存到当前目录 qqmusic-qr-<type>.png，或终端里用 qrcode 库画出来），随后
轮询 {"op":"qr_poll","identifier":...} 直到确认（event=0）或超时。

登录凭据由插件保存在自己的状态目录（0600），本脚本不接触、不保存任何凭据。
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PREFIX = "/source/v1"
EVENT_TEXT = {0: "已确认", 1: "等待扫码", 2: "已扫码，请在手机上确认", 3: "二维码已过期", 4: "已拒绝"}


def _post(base_url: str, path: str, body: dict, timeout: float = 20.0) -> dict:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + path, data=data, method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except ValueError:
            return {"ok": False, "error": {"code": "upstream_unavailable", "message": raw[:200]}}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SystemExit(f"[qq-login] 无法连接音乐源 {base_url}：{type(exc).__name__}（确认已启用本音乐源并启动插件槽位）") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="QQ 音乐插件扫码登录")
    parser.add_argument("--base-url", default="http://127.0.0.1:8776",
                        help="音乐源插件槽位地址（默认 http://127.0.0.1:8776）")
    parser.add_argument("--type", choices=("qq", "wx"), default="qq", help="扫码方式：qq / wx（微信）")
    parser.add_argument("--out", help="二维码 PNG 保存路径（默认当前目录 qqmusic-qr-<type>.png）")
    parser.add_argument("--timeout", type=float, default=180.0, help="等待确认的最长秒数（默认 180）")
    parser.add_argument("--interval", type=float, default=1.5, help="轮询间隔秒数（默认 1.5）")
    args = parser.parse_args(argv)

    created = _post(args.base_url, f"{PREFIX}/account", {"op": "qr_create", "type": args.type})
    if created.get("ok") is not True:
        error = created.get("error") or {}
        print(f"[qq-login] 生成二维码失败：{error.get('code')} {error.get('message', '')}", file=sys.stderr)
        return 1
    identifier = str(created.get("identifier") or "")
    png = base64.b64decode(str(created.get("data") or ""))
    out_path = Path(args.out or f"qqmusic-qr-{args.type}.png")
    out_path.write_bytes(png)
    print(f"[qq-login] 二维码已保存：{out_path.resolve()}（用手机 {'QQ' if args.type == 'qq' else '微信'} 扫码并确认）")
    try:
        from terminal_qrcode import draw  # type: ignore

        draw(png).print(end="\n")
    except Exception:  # noqa: BLE001 - 终端绘图是可选增强
        pass

    deadline = time.monotonic() + max(10.0, args.timeout)
    last_event = None
    while time.monotonic() < deadline:
        try:
            polled = _post(args.base_url, f"{PREFIX}/account", {"op": "qr_poll", "identifier": identifier})
        except SystemExit:
            raise
        if polled.get("ok") is not True:
            error = polled.get("error") or {}
            if error.get("code") == "not_found":
                print("[qq-login] 二维码已失效，请重新运行", file=sys.stderr)
                return 1
            if error.get("code") == "no_permission":
                print(f"[qq-login] 登录被拒绝：{error.get('message', '')}", file=sys.stderr)
                return 1
            print(f"[qq-login] 轮询失败：{error.get('code')} {error.get('message', '')}", file=sys.stderr)
            return 1
        event = int(polled.get("event") if polled.get("event") is not None else -1)
        if event != last_event:
            print(f"[qq-login] {EVENT_TEXT.get(event, f'状态 {event}')}")
            last_event = event
        if event == 0:
            uid = polled.get("user_id") or ""
            print(f"[qq-login] 登录成功（musicid={uid}），凭据已由插件保存")
            return 0
        if event in (3, 4):
            return 1
        time.sleep(max(0.5, args.interval))
    print("[qq-login] 等待超时，请重新运行", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
