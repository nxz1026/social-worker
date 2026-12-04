#!/usr/bin/env python3
"""扫码登录 exporter 并把 auth-key 落到约定路径。

会话必须在同一进程内（uuid cookie 在模块级 jar 里），所以整段跑在一个进程：
先取二维码存 PNG，再轮询；手机确认后 bizlogin 换 auth-key 写入文件。
"""
import argparse
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import wx_client  # noqa: E402

DEFAULT_OUT = pathlib.Path("/home/ubuntu/DSH/sw-wechat-bridge/authkey.txt")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qr", default="/tmp/wx-login-qr.png")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--stay", action="store_true", help="确认后继续轮询会话状态")
    args = ap.parse_args()

    jpg = wx_client.qrcode()
    png = args.qr
    pathlib.Path(png).write_bytes(jpg)
    print(f"QR_SAVED {png} {len(jpg)} bytes", flush=True)

    deadline = time.time() + args.timeout
    last = None
    while time.time() < deadline:
        data = wx_client.scan()
        br = data.get("base_resp") or {}
        key = (br.get("ret"), data.get("status"))
        if key != last:
            print(f"scan ret={key[0]} status={key[1]} acct={data.get('acct_size')}", flush=True)
            last = key
        if br.get("ret") == 1 or data.get("status") == 1:
            info = wx_client.bizlogin()
            out = pathlib.Path(args.out)
            out.write_text(info["authkey"] + "\n")
            out.chmod(0o600)
            print(f"AUTHKEY_OK {out} nickname={info.get('nickname')}", flush=True)
            return 0
        if br.get("ret") in (2, 3):
            print("二维码已失效", flush=True)
            return 3
        time.sleep(2)
    print("超时未确认", flush=True)
    return 4


if __name__ == "__main__":
    sys.exit(main())
