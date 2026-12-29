"""决策模型与向量模型的配置与 3 层失效兜底单元测试。"""
from api import user_creds
from engine import kb_backend, llm_client


def test_user_creds_agency_llm_masking():
    assert user_creds.PROVIDERS == ("llm",)
    masked = user_creds.mask_config({
        "base_url": "https://api.example.com/v1",
        "api_key": "sk-secret-1234567890",
        "model_id": "test-model",
    })
    assert masked["has_api_key"] is True
    assert "1234567890" not in masked["api_key"]
    assert masked["model_id"] == "test-model"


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
