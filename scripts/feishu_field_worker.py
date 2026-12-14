#!/usr/bin/env python3
"""飞书现场轻入口长连接（WebSocket）Worker。

适用于无公网 HTTPS 回调的内网/多租户私有部署场景；
公网主站（shegong.me）可直接配置事件订阅 URL 至 POST /sw-api/api/feishu/events，
无需额外运行本进程。

依赖：pip install lark-oapi
用法：FEISHU_APP_ID=... FEISHU_APP_SECRET=... PYTHONPATH=. python3 scripts/feishu_field_worker.py
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.db import get_conn  # noqa: E402
from api.shared import feishu_field as _ff  # noqa: E402
from api.state import PG_DSN  # noqa: E402
from engine.feishu_client import resolve_app_credentials  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("socialwork.feishu_worker")


def main() -> int:
    try:
        import lark_oapi as lark
    except ImportError:
        log.error("未安装 lark-oapi，请先执行: pip install lark-oapi")
        return 1

    app_id, app_secret = resolve_app_credentials()
    if not app_id or not app_secret:
        log.error("未配置 FEISHU_APP_ID / FEISHU_APP_SECRET（或 config/api.yaml 的 feishu 段）")
        return 1

    def _on_message(data) -> None:
        raw = json.loads(lark.JSON.marshal(data))
        with get_conn(PG_DSN) as conn:
            res = _ff.handle_message_event(raw, conn=conn)
            log.info("handled feishu message: %s", res)

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(_on_message)
        .build()
    )
    cli = lark.ws.Client(app_id, app_secret, event_handler=handler, log_level=lark.LogLevel.INFO)
    log.info("启动飞书现场采集 WebSocket 长连接 Worker (app_id=%s)...", app_id[:8] + "***")
    cli.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
