"""决策模型与向量模型的配置（含 Web 凭据）与 3 层失效兜底单元测试。"""
from pathlib import Path
from api import user_creds
from engine import checks, kb_backend, llm_client


def test_user_creds_supports_decision_and_embedding():
    assert "decision_llm" in user_creds.PROVIDERS
    assert "embedding" in user_creds.PROVIDERS
    masked_dec = user_creds.mask_config("decision_llm", {
        "enabled": "true",
        "protocol": "systemone",
        "base_url": "http://127.0.0.1:4001/v1",
        "api_key": "sk-secret-1234567890",
        "model_id": "decision-model-preview",
    })
    assert masked_dec["has_api_key"] is True
    assert "1234567890" not in masked_dec["api_key"]
    assert masked_dec["protocol"] == "systemone"

    masked_emb = user_creds.mask_config("embedding", {
        "backend": "pgvector",
        "base_url": "http://127.0.0.1:4001/v1",
        "api_key": "sk-emb-abcdef1234",
        "model_id": "nvidia-embed-8b",
        "dimensions": "4096",
    })
    assert masked_emb["has_api_key"] is True
    assert masked_emb["dimensions"] == "4096"


def test_decide_3tier_fallback_to_rule(monkeypatch):
    # 主通道配置一个不可达地址，主 LLM 也不配置 → 自动降级到 rule_fallback，不抛异常
    monkeypatch.setattr(llm_client, "_api_config", lambda: {})
    with llm_client.decision_override_ctx({
        "enabled": "true",
        "protocol": "systemone",
        "base_url": "http://127.0.0.1:1",
        "model_id": "broken-decision",
    }), llm_client.llm_override_ctx({"base_url": "", "api_key": "", "model_id": ""}):
        res = llm_client.decide({"activity_dir": "01-测试"}, {"q1": {"type": "choice"}}, timeout=1)
    assert res["answers"] == {}
    assert res["_meta"]["fallback"] is True
    assert res["_meta"]["source"] == "rule_fallback"


def test_decide_missing_items_recalculates_counts(tmp_path, monkeypatch):
    act = tmp_path / "01-线上宣讲"
    act.mkdir()
    (act / "activity.yaml").write_text("name: 线上宣讲\nbudget: 0\n", encoding="utf-8")

    result = {
        "items": [
            {"no": 1, "name": "签到表", "status": "ok", "detail": ""},
            {"no": 12, "name": "发票", "status": "missing", "detail": ""},
        ],
        "ok_count": 1,
        "partial_count": 0,
        "missing_count": 1,
        "na_count": 0,
        "complete": False,
    }
    monkeypatch.setattr(
        llm_client, "decide",
        lambda state, questions, **kw: {
            "answers": {"item_12": {"choice": "na", "confidence": 0.92, "reason": "预算为0无支出"}},
            "_meta": {"source": "decision_llm:systemone", "fallback": False},
        },
    )
    out = checks.decide_missing_items(act, result)
    assert out["items"][1]["status"] == "na"
    assert out["missing_count"] == 0
    assert out["na_count"] == 1
    assert out["complete"] is True
    assert out["decision_meta"]["source"] == "decision_llm:systemone"


def test_kb_backend_fallback_to_keyword(tmp_path):
    proj_dir = tmp_path / "projects" / "A社区项目" / "方案"
    proj_dir.mkdir(parents=True)
    (proj_dir / "安全排查方案.md").write_text(
        "本次消防安全隐患排查覆盖尚西花郡社区全部 12 栋楼宇。", encoding="utf-8"
    )
    with llm_client.embedding_override_ctx({
        "backend": "pgvector",
        "base_url": "http://127.0.0.1:1",
        "model_id": "broken-embed",
        "dimensions": "1024",
    }):
        res = kb_backend.search_kb("尚西花郡 消防安全", project="A社区项目", root=tmp_path, dsn="")
    assert res["backend"] == "keyword_fallback"
    assert res["degraded"] is True
    assert len(res["hits"]) == 1
    assert "尚西花郡" in res["hits"][0]["snippet"]


def test_alert_cooldown_and_pytest_silence(monkeypatch):
    from engine import alert
    # pytest 下默认静默
    assert alert.emit_alert("k1", "title", "detail") is False

    # 关闭 PYTEST_CURRENT_TEST 并 mock _notify_send，验证冷却去重生效
    sent = []
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("SOCIALWORK_ALERT_ENABLED", "1")
    monkeypatch.setattr(alert, "_LAST_SENT", {})
    monkeypatch.setattr(alert, "_SUPPRESSED", {})
    monkeypatch.setattr(alert, "_notify_send", lambda text, root: sent.append(text) or True)

    assert alert.emit_alert("emb_err", "向量失败", "timeout", cooldown=60) is True
    assert alert.emit_alert("emb_err", "向量失败", "timeout", cooldown=60) is False
    assert alert._SUPPRESSED.get("emb_err") == 1


def test_get_system_default_creds_reads_yaml_kb_vector_and_ima(tmp_path, monkeypatch):
    from api import state as api_state

    # 隔离相关环境变量
    for k in (
        "LLM_BASE_URL", "LLM_ENDPOINT", "LLM_API_KEY", "LLM_MODEL_ID", "LLM_MODEL",
        "DECISION_LLM_ENABLED", "DECISION_LLM_PROTOCOL", "DECISION_LLM_BASE_URL",
        "DECISION_LLM_ENDPOINT", "DECISION_LLM_API_KEY", "DECISION_LLM_MODEL_ID",
        "DECISION_LLM_MODEL",
        "EMBEDDING_BACKEND", "KB_BACKEND", "EMBEDDING_BASE_URL", "EMBEDDING_ENDPOINT",
        "EMBEDDING_API_KEY", "EMBEDDING_MODEL", "EMBEDDING_MODEL_ID", "EMBEDDING_DIMENSIONS",
        "KB_VECTOR_ENV_FILE",
        "IMA_CLIENT_ID", "IMA_API_KEY",
        "FEISHU_APP_ID", "FEISHU_APP_SECRET",
    ):
        monkeypatch.delenv(k, raising=False)

    root_dir = tmp_path / "root"
    root_dir.mkdir()
    monkeypatch.setattr(api_state, "ROOT", root_dir)

    ima_dir = tmp_path / "ima"
    ima_dir.mkdir()
    (ima_dir / "client_id").write_text("ima-cid-test\n", encoding="utf-8")
    (ima_dir / "api_key").write_text("ima-key-secret-1234\n", encoding="utf-8")
    monkeypatch.setattr(user_creds, "_IMA_CRED_DIR", ima_dir)

    kb_env = tmp_path / "kb-vector.env"
    kb_env.write_text(
        "KB_EMBED_BASE_URL=http://127.0.0.1:4001/v1\n"
        "KB_EMBED_MODEL=bge-m3\n"
        "KB_EMBED_API_KEY=sk-kb-test-9999\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(user_creds, "_KB_VECTOR_ENV_PATH", kb_env)

    # 1) api.yaml 含真实 decision_llm + 未配 embedding/feishu → 读取 decision_llm / kb-vector / ima
    monkeypatch.setattr(user_creds, "_load_api_yaml", lambda: {
        "llm": {"base_url": "http://127.0.0.1:4001/v1", "model_id": "free-chat", "api_key": "sk-llm-1111"},
        "decision_llm": {
            "enabled": True,
            "base_url": "https://example.com/v1",
            "model_id": "d3-flash",
            "api_key": "sk-dec-2222",
        },
        "embedding": {"backend": "auto", "base_url": "", "model_id": "", "api_key": "", "dimensions": 1024},
    })
    got = user_creds.get_system_default_creds()
    assert got["decision_llm"] == {
        "enabled": "true",
        "protocol": "systemone",
        "base_url": "https://example.com/v1",
        "api_key": "sk-dec-2222",
        "model_id": "d3-flash",
    }
    assert got["embedding"] == {
        "backend": "cognee",
        "base_url": "http://127.0.0.1:4001/v1",
        "api_key": "sk-kb-test-9999",
        "model_id": "bge-m3",
        "dimensions": "1024",
    }
    assert got["ima"] == {"client_id": "ima-cid-test", "api_key": "ima-key-secret-1234"}
    assert "feishu" not in got

    # 2) 样例模板中 enabled: false 且 api_key 为空时不误报 decision_llm；feishu 仅在 yaml 有值时返回
    monkeypatch.setattr(user_creds, "_load_api_yaml", lambda: {
        "decision_llm": {
            "enabled": False,
            "protocol": "systemone",
            "base_url": "http://127.0.0.1:4001/v1",
            "model_id": "decision-model-preview",
            "api_key": "",
        },
        "embedding": {
            "backend": "pgvector",
            "base_url": "https://emb.example.com/v1",
            "model_id": "text-embedding-3-small",
            "api_key": "sk-emb-yaml",
            "dimensions": 1536,
        },
        "feishu": {"app_id": "cli_test", "app_secret": "sec_test"},
    })
    got2 = user_creds.get_system_default_creds()
    assert "decision_llm" not in got2
    assert got2["embedding"] == {
        "backend": "pgvector",
        "base_url": "https://emb.example.com/v1",
        "api_key": "sk-emb-yaml",
        "model_id": "text-embedding-3-small",
        "dimensions": "1536",
    }
    assert got2["feishu"] == {"app_id": "cli_test", "app_secret": "sec_test"}

    # 3) 环境变量优先级高于 api.yaml 和 kb-vector/.env
    monkeypatch.setenv("EMBEDDING_MODEL", "env-embed-model")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "768")
    got3 = user_creds.get_system_default_creds()
    assert got3["embedding"]["model_id"] == "env-embed-model"
    assert got3["embedding"]["dimensions"] == "768"


def test_feishu_resolve_app_credentials_uses_web_admin_creds(monkeypatch):
    from engine import feishu_client

    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.setattr(
        user_creds,
        "resolve_for_user",
        lambda uid, prov, conn=None: {"app_id": "cli_from_web", "app_secret": "sec_from_web"}
        if uid is None and prov == "feishu"
        else {},
    )
    monkeypatch.setattr(llm_client, "_api_config", lambda: {"feishu": {"app_id": "cli_yaml", "app_secret": "sec_yaml"}})

    assert feishu_client.resolve_app_credentials() == ("cli_from_web", "sec_from_web")
