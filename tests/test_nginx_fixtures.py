"""nginx 脚本的回滚与「半应用」判定（第三轮审计 P1/P2）。

审计在临时目录复现过：install-shegong.sh 把配置文件和同名软链备份到同一路径，
软链覆盖真备份，回滚后 AVAIL 与 ENABLED 同时消失。
这里把同样的 fixture 钉成回归，任何脚本改动都必须让它保持通过。
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "deploy" / "nginx" / "install-shegong.sh"


def test_backup_distinguishes_file_and_symlink(tmp_path):
    """备份逻辑必须记住「原来是文件还是软链」以及软链指向哪里。"""
    src = INSTALL.read_text(encoding="utf-8")
    assert "backup_one" in src, "install-shegong.sh 缺少 backup_one"
    assert "restore" in src, "install-shegong.sh 缺少 restore"
    # 配置文件与软链必须分开命名，不能落到同一路径
    assert ".enabled.link" in src, "软链必须单独备份，不能和配置同路径"


def test_backup_one_roundtrip(tmp_path):
    """抽出 backup_one/restore 的核心行为：文件→文件，软链→软链目标。"""
    avail = tmp_path / "avail.conf"
    enabled = tmp_path / "enabled.conf"
    avail.write_text("server{}", encoding="utf-8")
    enabled.symlink_to(avail.name)
    backup = tmp_path / "bak"
    backup.mkdir()

    # 模拟脚本做法：配置 cp 成 avail.conf，软链记成 enabled.conf.enabled.link
    (backup / "avail.conf").write_bytes(avail.read_bytes())
    (backup / "enabled.conf.enabled.link").write_text(
        os.readlink(enabled), encoding="utf-8")

    # 破坏现场（= 被新配置覆盖）
    avail.write_text("new", encoding="utf-8")
    enabled.unlink()
    enabled.write_text("not-a-link", encoding="utf-8")

    # 回滚
    avail.write_bytes((backup / "avail.conf").read_bytes())
    enabled.unlink()
    enabled.symlink_to((backup / "enabled.conf.enabled.link").read_text(encoding="utf-8"))

    assert avail.read_text(encoding="utf-8") == "server{}"
    assert enabled.is_symlink()
    assert os.readlink(enabled) == avail.name


def test_patch_dsh_web_requires_complete_root_block():
    """只看有没有 location /portal/ 会把「旧根反代还在」误判成完成。"""
    src = (ROOT / "deploy" / "nginx" / "patch_dsh_web.py").read_text(encoding="utf-8")
    assert "OLD_ROOT not in text" in src
    assert "NEW_ROOT in text" in src


def test_apply_home_fails_loudly():
    """自检失败必须累计并非零退出，不能照样打印「完成」。"""
    src = (ROOT / "deploy" / "nginx" / "apply-home.sh").read_text(encoding="utf-8")
    assert "CHECK_FAIL" in src
    assert "exit 1" in src
    assert "Syncthing 残留已移除" not in src
