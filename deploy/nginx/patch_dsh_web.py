#!/usr/bin/env python3
"""把 dsh-web 的站点根从「8099 门户」换成「对外主页」，门户挪到 /portal/。

四处互相独立的改写，可对「原始文件」或「已经改过一半的文件」重复执行：
  1. location /        : 反代 8099 门户  -> 静态主页（/srv/social-work/landing）
  2. 新增 /portal/     : 门户挪过来，保留 auth_basic
  3. /sw/              : 别名直发      -> 301 到 /app/（新主入口），并新增 /app/
  4. /sync/ 整段        : 删除（Syncthing 容器已删，门户按钮一并移除）

用法：python3 patch_dsh_web.py <dsh-web 路径> [--dry-run]
退出码：0 成功；2 找不到预期结构（不写文件，交由调用方回滚）。
"""
import sys

OLD_ROOT = '''    # ══════════════════════════════════════════════════════════════════════
    # 统一门户（:8099）—— **根路径就是入口**
    # ⚠️ 带 auth_basic：门户里有 systemd 概览、仓状态、**DSH launch token**
    #    ⇒ 裸奔等于把 DSH 的钥匙挂门口。
    # ══════════════════════════════════════════════════════════════════════
    location / {
        auth_basic "Restricted";
        auth_basic_user_file /etc/nginx/.htpasswd;
        proxy_pass http://127.0.0.1:8099/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
'''

NEW_ROOT = '''    # ══════════════════════════════════════════════════════════════════════
    # 站点根 = 对外主页（静态，公开无鉴权）
    # 原根路径的门户（:8099）已挪到 /portal/ —— 它带 systemd 概览和
    # **DSH launch token** ⇒ 仍然必须 auth_basic，不要裸奔。
    # ══════════════════════════════════════════════════════════════════════
    location / {
        root /srv/social-work/landing;
        index index.html;
        try_files $uri $uri/ =404;
    }

    location = /portal { return 301 /portal/; }
    location /portal/ {
        auth_basic "Restricted";
        auth_basic_user_file /etc/nginx/.htpasswd;
        proxy_pass http://127.0.0.1:8099/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
'''

OLD_SW = '''    # 社工文档系统 Web 页面（静态）
    location = /sw { return 301 /sw/; }
    location /sw/ {
        alias /srv/social-work/web/;
        index index.html;
    }
'''

NEW_SW = '''    # 工作台 Web —— 主入口（旧 /sw/ 只保留一跳，避免两个入口并存）
    location = /app { return 301 /app/; }
    location /app/ {
        alias /srv/social-work/web/;
        index index.html;
    }

    location = /sw { return 301 /app/; }
    location /sw/ { return 301 /app/; }
'''

SYNC_START = '''    # ══════════════════════════════════════════════════════════════════════
    # 社工知识库 · Syncthing 同步台（容器 :8384）
'''

SYNC_END_MARK = '''    # ══════════════════════════════════════════════════════════════════════
    # CodeBuddy Code Remote Control（实例端口是池子 58794/58795/58796）
'''


def main() -> int:
    path = sys.argv[1]
    dry = "--dry-run" in sys.argv
    with open(path, encoding="utf-8") as f:
        text = f.read()
    done = []

    # 1+2. 站点根与门户
    # 2026-12-05 审计 P2：只看「有没有 location /portal/」会把「旧根反代还在、
    # 旁边多了个 /portal/」误判成改造完成。必须确认新根块完整存在且旧根块已消失。
    if "location /portal/" in text and OLD_ROOT not in text and NEW_ROOT in text:
        done.append("根/门户：已就位")
    else:
        if text.count(OLD_ROOT) != 1:
            print(f"找不到『根路径反代门户』原始块（命中 {text.count(OLD_ROOT)} 次），中止", file=sys.stderr)
            return 2
        text = text.replace(OLD_ROOT, NEW_ROOT)
        done.append("根/门户：改成主页 + /portal/")

    # 3. 工作台入口
    if "location = /app" in text:
        done.append("/app/：已就位")
    else:
        if text.count(OLD_SW) != 1:
            print(f"找不到 /sw/ 原始块（命中 {text.count(OLD_SW)} 次），中止", file=sys.stderr)
            return 2
        text = text.replace(OLD_SW, NEW_SW)
        done.append("/app/：新增并接管 /sw/")

    # 4. 删除 Syncthing 残留
    if SYNC_START not in text:
        done.append("/sync/：已移除")
    else:
        start = text.find(SYNC_START)
        end = text.find(SYNC_END_MARK, start)
        if end < 0 or "/sync/" not in text[start:end]:
            print("找不到 /sync/ 段边界，中止", file=sys.stderr)
            return 2
        text = text[:start] + text[end:]
        while "\n\n\n" in text:
            text = text.replace("\n\n\n", "\n\n")
        done.append("/sync/：整段删除")

    for line in done:
        print("·", line)

    if dry:
        print("dry-run：未写入")
        return 0

    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
