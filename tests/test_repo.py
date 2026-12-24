"""仓库结构 / 安全冒烟测试。

跑法：
    python3 -m pytest tests/ -q
或：
    python3 tests/test_repo.py

关注两件事：脚本能编译、示例配置能解析、真实密钥没有进仓。
"""
from __future__ import annotations

import os
import py_compile
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ["config.py", "convert-md.py", "cognee.py", "name_parse.py", "notify.py"]
API_FILES = ["app.py", "status.py", "settings.py"]
# 纯函数模块 / 只接收外部传入 root 的模块，不自己解析路径，不需要 load_config()
PURE_MODULES = {"notify.py", "name_parse.py"}

sys.path.insert(0, str(ROOT / "scripts"))
import config as sw_config  # noqa: E402

# 飞书 folder token 形态：27-28 位 base62
FEISHU_TOKEN = re.compile(r"\b[A-Za-z0-9]{27,28}\b")
# 常见密钥前缀
SECRET = re.compile(
    r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)
# 公网 IPv4（排除回环 / 私网 / 0.0.0.0；文档里应写 <host>）
# RFC 5737 的文档地址段（192.0.2.0/24、198.51.100.0/24、203.0.113.0/24）是
# 专门留给文档与测试的假地址，测试里拿来当客户端 IP 是正确做法，不算泄露
# （2026-12-04 扫描范围扩大到 tests/ 之后才暴露）。
IPV4 = re.compile(
    r"\b(?!0\.0\.0\.0\b)(?!127\.)(?!10\.)(?!192\.168\.)"
    r"(?!(?:192\.0\.2|198\.51\.100|203\.0\.113)\.)"
    r"(?!172\.(?:1[6-9]|2\d|3[01])\.)(?:\d{1,3}\.){3}\d{1,3}\b"
)
# User-Agent 字符串：里面的 Chrome/120.0.0.0 是版本号，形态像公网 IP。
# 扫生产 IP 前先抹掉整条 UA，否则 wx_news.py 的合法 UA 会一直误报。
UA_STRING = re.compile(
    r'"[^"\n]*\b(?:Mozilla|Chrome|Version|Firefox|Edg|Opera|Safari)/[^"\n]*"')
# 账号/口令对：admin/<口令>、账号：foo / bar（占位符 <...> 豁免）
CRED_PAIR = re.compile(
    r"(?:账号|账户|用户名|user(?:name)?)\s*[:：=]?\s*"
    r"(?!<)[A-Za-z0-9_.-]{2,}\s*[/／]\s*(?!<)(?!(?:password|passwd|pwd)\b)[^\s`'\"]{6,}",
    re.I,
)
# password: xxx / 密码：xxx（占位符 <...> 与 compose 变量 ${...} 豁免）
PASSWORD_LABEL = re.compile(
    r"(?:password|passwd|pwd|密码|口令)\s*[:：=]\s*(?!<)(?!\$\{)[^\s`'\"]{6,}", re.I
)
DOC_SUFFIXES = {".md", ".sh", ".yaml", ".yml", ".example", ".txt"}
# 测试里写死的口令：password=<口令> / "PGPASSWORD": "xxx" / ADMIN_PW = "xxx"
HARDCODED_PASSWORD = re.compile(
    r"(?:password|PGPASSWORD|PASSWORD|ADMIN_PW|DB_PASS(?:WORD)?)"
    r"[\"']?\s*[:=]\s*[\"']([^\"'<\s]{6,})[\"']"
)
# 测试文件（.py）也进扫描：它们和文档一样会进 Git，写死凭据一样是泄露。
TEST_SUFFIXES = {".py"}
# 审计 P0（2026-12-04）：原来把整个 tests/ 排除，而且只扫文档后缀，
# 结果测试文件里写死的生产口令、DSN 从来没被扫到。现在 tests/ 也扫，
# 且测试文件按代码后缀处理（见 _iter_doc_files）。
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}
SELF_FILE = Path(__file__).resolve().relative_to(ROOT) if Path(__file__).resolve().is_relative_to(ROOT) else Path("tests/test_repo.py")

# 脚本里不该再出现写死的服务端根目录 / 容器名赋值（文档字符串里的说明文字不算）
HARDCODED = re.compile(
    r"(?m)^\s*(ROOT|HOST_ROOT|KEY_FILE|CONTAINER|COGNEE_CONTAINER)\s*=\s*[^\n]*"
    r"[\"'](?:/srv/social-work|social-work-cognee)[\"']"
)


@contextmanager
def _env(**overrides):
    """临时设置/清除环境变量。"""
    saved = {key: os.environ.get(key) for key in overrides}
    try:
        for key, value in overrides.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_scripts_compile():
    for name in SCRIPTS:
        py_compile.compile(str(ROOT / "scripts" / name), doraise=True)
    for name in API_FILES:
        py_compile.compile(str(ROOT / "api" / name), doraise=True)


def test_web_assets_are_split_and_present():
    """/sw/ 页面必须入仓，且 CSS/JS 外链（不再内联），允许携带 ?v= 缓存版本号。"""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<link rel="stylesheet" href="app\.css(?:\?v=[^"]+)?">', html)
    assert re.search(r'<script type="module" src="app\.js(?:\?v=[^"]+)?"></script>', html)
    assert "<style>" not in html
    # 只允许一段内联脚本：首屏前套用暗色主题，避免闪烁；业务逻辑一律外链。
    inline = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(inline) == 1, "除主题引导外，脚本必须外链"
    assert "sw_theme" in inline[0] and len(inline[0]) < 2000
    assert (ROOT / "web" / "app.css").is_file()
    assert (ROOT / "web" / "app.js").is_file()
    assert list((ROOT / "web" / "modules").glob("*.js")), "ESM 模块目录不能为空"


def test_login_form_never_uses_get():
    """登录表单必须 POST。

    2026-12-07 实测：<form> 不写 method 时默认 GET，JS 没接管时一次回车就把
    name=username/password 拼进地址栏，得到 ?username=...#/dashboard —— 口令
    进浏览器历史、代理/nginx 日志和 Referer。无 JS 页面复现一致。
    """
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<form[^>]*id="loginForm"[^>]*>', html)
    assert m, "找不到登录表单"
    tag = m.group(0)
    assert 'method="post"' in tag, "登录表单必须显式 POST"
    assert 'action="javascript:void(0)"' in tag, "原生提交必须空转，避免带参数跳转"


def test_url_credentials_are_scrubbed():
    """页面启动要把地址栏里残留的口令参数清掉（原生 GET 提交的烂摊子）。"""
    core = (ROOT / "web" / "core.js").read_text(encoding="utf-8")
    assert "scrubCredsFromUrl" in core
    assert "history.replaceState" in core
    for k in ("'password'", "'username'"):
        assert k in core


def test_web_js_syntax():
    node = shutil.which("node")
    if not node:
        return
    files = [ROOT / "web" / "app.js", *sorted((ROOT / "web" / "modules").glob("*.js"))]
    for path in files:
        subprocess.run([node, "--check", str(path)], check=True)


def test_web_ids_referenced_by_js_exist():
    """静态 id 引用必须能在 HTML 里找到；渲染后动态插入的 id 豁免。"""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([^"]+)"', html))
    # 这些 id 由 renderSource / renderFeishu / renderIndex 生成后才存在
    dynamic = {"btnDownload", "btnFeishuUp", "btnFeishuDel", "feishuMsg",
               "btnReindex", "indexMsg", "btnRelink", "relinkMsg"}
    refs = set(re.findall(r"\$\('([^']+)'\)", js)) - dynamic
    assert not (refs - ids), f"JS 引用了不存在的 id：{sorted(refs - ids)}"


def test_configs_parse():
    targets = [
        "config/feishu-flow.yaml.example",
        "config/entities.yaml",
        "config/api.simple.yaml",
        "skill/enabled-skills.yaml",
    ]
    for rel in targets:
        # enabled-skills.yaml 全是注释，解析成 None 是正常的；只要不抛异常即可
        assert yaml.safe_load((ROOT / rel).read_text(encoding="utf-8")) is not None or rel.endswith(
            "enabled-skills.yaml"
        ), rel


def test_skill_has_frontmatter():
    head = (ROOT / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert head.startswith("---\n"), "SKILL.md 必须有 YAML frontmatter 才能被 DSH 注册"


def _tracked_files() -> list[Path]:
    """只扫将进仓的文件；.env / config/api.yaml 等运行时配置不在 git 里。"""
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z"],
            capture_output=True, check=True).stdout
        names = [x for x in out.decode("utf-8", "replace").split("\0") if x]
        return [ROOT / name for name in names]
    except Exception:
        return [p for p in ROOT.rglob("*") if p.is_file()]


def test_no_real_secrets_tracked():
    """真实密钥 / 生产 IP / 账号口令不得出现在任何将进仓的文件里。"""
    text_suffixes = {".md", ".yaml", ".yml", ".py", ".sh", ".example", ".txt", ""}
    for path in sorted(_tracked_files()):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if rel == SELF_FILE:          # 本文件里全是检测用的正则，不自扫
            continue
        if path.suffix not in text_suffixes:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        # compose 变量引用 ${VAR:-default} 不是明文口令，扫之前先抹掉。
        scan = re.sub(r"\$\{[^}]*\}", "", text)
        assert not SECRET.search(text), f"{rel} 含疑似密钥"
        assert not IPV4.search(UA_STRING.sub('""', text)), f"{rel} 含疑似生产 IP（文档请用 <host>）"
        if path.suffix in DOC_SUFFIXES:
            assert not CRED_PAIR.search(scan), f"{rel} 含疑似账号/口令对"
            assert not PASSWORD_LABEL.search(scan), f"{rel} 含疑似明文口令"
        # 测试代码：口令不许写死，必须从环境变量读（审计 P0，2026-12-04）。
        # 只看「口令形态的赋值」，不碰测试里合法的 password 关键字参数示例。
        if path.suffix in TEST_SUFFIXES:
            hit = HARDCODED_PASSWORD.search(text)
            assert not hit, (
                f"{rel} 写死了口令：{hit.group(0)[:40]}…（改成从环境变量读，"
                "测试连生产库请用 SOCIALWORK_* 环境变量）")
        if path.name.endswith(".example"):
            assert not FEISHU_TOKEN.search(text), f"{rel} 含疑似真实 folder token"


def test_gitignore_covers_runtime_data():
    """运行时数据目录必须在 .gitignore 里。"""
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in ("vault-*/", "sources/", "state/", "inbox/", ".env"):
        assert entry in gi, f".gitignore 缺少 {entry}"


def test_config_yaml_complete():
    """config/config.yaml 存在且字段齐全。"""
    path = ROOT / "config" / "config.yaml"
    assert path.is_file(), "config/config.yaml 必须存在"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "config/config.yaml 必须是映射"
    for key in ("root", "container", "container_root", "key_file",
                "audit_retention_days", "datasets", "llm"):
        assert key in data, f"config/config.yaml 缺少 {key}"
    assert isinstance(data["root"], str)
    assert isinstance(data["container"], str)
    assert isinstance(data["container_root"], str)
    assert isinstance(data["key_file"], str)
    assert isinstance(data["audit_retention_days"], int)
    assert isinstance(data["datasets"], dict)
    assert isinstance(data["llm"], dict)


def test_config_defaults():
    """默认值与改造前完全一致，现有定时任务不受影响。"""
    with _env(SOCIAL_WORK_ROOT=None, SOCIAL_WORK_CONFIG=None):
        cfg = sw_config.load_config()
    assert cfg.root == Path("/srv/social-work")
    assert cfg.container == "social-work-cognee"
    assert cfg.container_root == "/host/social-work"
    assert cfg.key_file == Path("/srv/social-work/.cognee-key")
    assert cfg.audit_retention_days == 90
    # 数据集名 = 项目 short（中文）：旧的 huadu/huimin 英文数据集是试验残留，
    # 2026-12-03 已删除，映射同步改成线上真实数据集名。
    assert cfg.datasets["huadu"] == "花都社区保障资金项目"
    assert cfg.datasets["huimin"] == "惠民社区保障资金项目"
    # 2026-12-03 起默认停建图：检索只有 CHUNKS，图无调用方。
    assert cfg.cognify_enabled is False
    # cognee 运行流水账默认只留 30 天；旧键名 runs_retention_days 仍可读。
    assert cfg.retention_days == 30


def test_prune_sql_keeps_latest_runs(tmp_path):
    """prune 的核心 SQL：流水账按天删，但两类 run 行永远留。

    1) 每个数据集每条流水线的最新一条 —— 数据集状态接口读的就是它；
    2) 每个数据集最新一条整体 —— 休眠数据集也留一条"最近活动"记录。
    文档本体（data/datasets）不在清理名单里。
    """
    import datetime
    import sqlite3

    sys.path.insert(0, str(ROOT / "scripts"))
    import cognee  # noqa: E402

    db = tmp_path / "cognee_db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        create table pipeline_runs (id text primary key, created_at text,
                                    dataset_id text, pipeline_run_id text,
                                    pipeline_name text);
        create table provenance_entries (entity_id text, timestamp text);
        create table data (id text, created_at text);
        """
    )
    now = datetime.datetime.now()

    def at(days):
        return (now - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    conn.executemany("insert into pipeline_runs values (?,?,?,?,?)", [
        # dsA：最新 add_pipeline 是 60 天前的 stay-a → 留，更老的删
        ("old-a1", at(70), "dsA", "run-a1", "add_pipeline"),
        ("old-a2", at(65), "dsA", "run-a2", "add_pipeline"),
        ("stay-a", at(60), "dsA", "run-a", "add_pipeline"),
        # dsB：休眠数据集 —— 整体最新是 2 天前的检索，最新 add_pipeline 是 50 天前
        ("new-b", at(2), "dsB", "run-b", None),
        ("old-b", at(50), "dsB", "run-b0", "add_pipeline"),
    ])
    conn.executemany("insert into provenance_entries values (?,?)", [
        ("p-old1", at(70)), ("p-old2", at(40)), ("p-new", at(2)),
    ])
    conn.execute("insert into data values ('doc-1', ?)", (at(400),))   # 文档本体，永不清
    conn.commit()
    conn.close()

    code = cognee._PRUNE_SQL.replace(
        '"/cognee-storage/system/databases/cognee_db"', repr(str(db)))
    old_argv = sys.argv
    try:
        sys.argv = ["-c", "30", "1"]              # 先 dry-run，什么都不该动
        try:
            exec(compile(code, "prune", "exec"), {"__name__": "prune"})
        except SystemExit:                        # dry-run 正常以 exit 0 收尾
            pass
        conn = sqlite3.connect(db)
        assert conn.execute("select count(*) from pipeline_runs").fetchone()[0] == 5
        assert conn.execute("select count(*) from provenance_entries").fetchone()[0] == 3
        conn.close()

        sys.argv = ["-c", "30", "0"]
        exec(compile(code, "prune", "exec"), {"__name__": "prune"})
    finally:
        sys.argv = old_argv

    conn = sqlite3.connect(db)
    left = sorted(r[0] for r in conn.execute("select id from pipeline_runs"))
    prov = sorted(r[0] for r in conn.execute("select entity_id from provenance_entries"))
    docs = conn.execute("select count(*) from data").fetchone()[0]
    conn.close()
    # old-b 虽是 50 天前，但它是 dsB 最新一条 add_pipeline → 必须留
    assert left == ["new-b", "old-b", "stay-a"]
    # provenance_entries 属于资料溯源链，不是访问日志 → 一行都不动
    assert prov == ["p-new", "p-old1", "p-old2"]
    assert docs == 1


def test_retention_days_旧键兼容(tmp_path):
    """2026-12-03 曾把保留天数写进 runs_retention_days，旧配置仍要能读。"""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("root: /tmp/x\nruns_retention_days: 7\n", encoding="utf-8")
    with _env(SOCIAL_WORK_CONFIG=None):
        cfg = sw_config.load_config(cfg_file)
    assert cfg.retention_days == 7


def test_config_root_env_override():
    """SOCIAL_WORK_ROOT 覆盖 root，key_file 跟着 root 走。"""
    with _env(SOCIAL_WORK_ROOT="/tmp/x", SOCIAL_WORK_CONFIG=None):
        cfg = sw_config.load_config()
    assert cfg.root == Path("/tmp/x")
    assert cfg.key_file == Path("/tmp/x/.cognee-key")


def test_scripts_use_config():
    """三个脚本不再写死根目录/容器名，统一走 load_config()。"""
    impl_map = {"cognee.py": ROOT / "engine" / "cognee_client.py"}
    for name in SCRIPTS:
        if name in PURE_MODULES:
            continue
        target = impl_map.get(name, ROOT / "scripts" / name)
        text = target.read_text(encoding="utf-8")
        assert not HARDCODED.search(text), f"{name} 仍在硬编码服务端路径/容器名"
        assert "load_config(" in text, f"{name} 未使用 load_config()"


if __name__ == "__main__":
    for fn in (
        test_scripts_compile,
        test_web_assets_are_split_and_present,
        test_web_js_syntax,
        test_web_ids_referenced_by_js_exist,
        test_configs_parse,
        test_skill_has_frontmatter,
        test_no_real_secrets_tracked,
        test_gitignore_covers_runtime_data,
        test_config_yaml_complete,
        test_config_defaults,
        test_config_root_env_override,
        test_scripts_use_config,
    ):
        fn()
        print(f"ok  {fn.__name__}")
    print("all passed")
