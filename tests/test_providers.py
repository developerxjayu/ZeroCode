import httpx
import pytest
from fake import FakeProvider

from zerocode.config import AIConfig, ConfigError, parse_value
from zerocode.providers import ModelInfo, Provider, ProviderClient, ProviderError, Registry
from zerocode.providers.adapters import build_messages, build_payload, thinking_capability
from zerocode.providers.base import validate_base_url
from zerocode.providers.client import _Assembler, http_error
from zerocode.secrets import Secrets
from zerocode.storage import Store


def make_registry(home, fake):
    store = Store(home / ".zerocode")
    secrets = Secrets(home / ".zerocode")
    return Registry(store, secrets, ProviderClient(fake.transport()))


def test_four_presets_start_unconfigured(home):
    providers = make_registry(home, FakeProvider()).providers()
    assert [p.id for p in providers] == ["gemini", "openrouter", "nvidia", "groq"]
    assert not any(p.configured for p in providers)


async def test_discovery_selection_and_delete(home):
    fake = FakeProvider(models=[{"id": "models/b", "context_window": 9}, {"id": "a"}])
    registry = make_registry(home, fake)
    provider = registry.configure(registry.get("groq"), "good-key-123456", registry.get("groq").base_url)
    models = await registry.refresh_models(provider)
    assert [m.id for m in models] == ["a", "b"] and models[1].context_length == 9
    assert registry.enabled_models() == []
    registry.set_enabled("groq", "b", True)
    settings = registry.store.load_settings()
    settings.default_model = ["groq", "b"]
    registry.store.save_settings(settings)
    session = registry.store.create_session("/tmp", "build")
    session.provider_id, session.model_id = "groq", "b"
    registry.store.save_session(session)
    registry.delete("groq")
    assert registry.store.load_settings().default_model is None
    assert registry.store.session(session.id).provider_id is None
    assert registry.secrets.get("groq") == "" and not registry.get("groq").configured


async def test_bad_key_and_openrouter_verification(home):
    registry = make_registry(home, FakeProvider())
    provider = registry.add_custom("Mine", "wrong", "https://example.test/v1")
    with pytest.raises(ProviderError) as info:
        await registry.refresh_models(provider)
    assert info.value.kind == "auth"
    router = registry.configure(registry.get("openrouter"), "bad-key-000000", "https://openrouter.ai/api/v1")
    with pytest.raises(ProviderError):
        await registry.refresh_models(router)


async def test_network_errors_are_classified(home):
    def fail(request):
        raise httpx.ConnectError("refused")
    client = ProviderClient(httpx.MockTransport(fail))
    with pytest.raises(ProviderError) as info:
        await client.list_models(Provider("x", "x", "custom", "https://h/v1"), "k")
    assert info.value.kind == "network" and info.value.retryable


def test_key_file_is_private(home):
    secrets = Secrets(home / ".zerocode")
    secrets.set("p", "super-secret-value")
    assert (home / ".zerocode/credentials.json").stat().st_mode & 0o777 == 0o600
    assert secrets.redact("x super-secret-value y gsk_abcdefghijklmnopqrstu") == "x [redacted] y [redacted]"


@pytest.mark.parametrize("url", ["ftp://x", "nonsense", "http://api.example.com/v1", "https://u:p@h/v1"])
def test_bad_base_urls(url):
    with pytest.raises(ProviderError):
        validate_base_url(url)


def test_base_url_is_normalised():
    assert validate_base_url("https://h/v1/chat/completions/") == "https://h/v1"
    assert validate_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"


def payload(kind, model, thinking="on", level="high", **kwargs):
    provider = Provider(kind, kind, kind, "https://h/v1", thinking_style=kwargs.pop("style", "none"))
    info = model if isinstance(model, ModelInfo) else ModelInfo(model)
    tools = kwargs.pop("tools", [])
    return build_payload(provider, info, [], tools, AIConfig(**kwargs), thinking, level)


def test_thinking_parameters_differ_by_provider():
    assert payload("gemini", "gemini-2.5-flash", "off")[0]["reasoning_effort"] == "none"
    body, notes = payload("gemini", "gemini-3.8-flash", "off")
    assert "reasoning_effort" not in body and "cannot be turned off" in notes[0]
    router = ModelInfo("m", reasoning={"supported_efforts": ["low", "high", "xhigh"]})
    assert payload("openrouter", router, level="maximum")[0]["reasoning"] == {"effort": "xhigh"}
    assert payload("openrouter", router, level="medium")[0]["reasoning"] == {"effort": "low"}
    assert "reasoning" not in payload("openrouter", "plain")[0]
    qwen = payload("groq", "qwen/qwen3.8-27b", tools=[{}])[0]
    assert qwen["reasoning_format"] == "parsed" and qwen["reasoning_effort"] == "high"
    assert "reasoning_effort" not in payload("groq", "llama-3.3-70b")[0]
    assert payload("nvidia", "moonshotai/kimi-k2.6")[0]["chat_template_kwargs"] == {"thinking": True}
    assert payload("nvidia", "nvidia/nemotron-3-super", level="low")[0]["chat_template_kwargs"] == {
        "enable_thinking": True, "low_effort": True}
    assert "reasoning_effort" not in payload("custom", "m")[0]
    assert payload("custom", "m", style="reasoning_effort")[0]["reasoning_effort"] == "high"
    assert "chat_template_kwargs" not in payload("nvidia", "moonshotai/kimi-k2.6", "auto")[0]


def test_token_limits_and_sampling():
    body, notes = payload("groq", ModelInfo("m", max_output=1000), "auto", max_output_tokens=5000,
                          temperature=0.5)
    assert body["max_completion_tokens"] == 1000 and body["temperature"] == 0.5 and notes
    assert "max_tokens" not in payload("nvidia", "m", "auto")[0]
    router = ModelInfo("m", supported_parameters=["tools"])
    assert "temperature" not in payload("openrouter", router, "auto", temperature=1.0)[0]
    assert thinking_capability(Provider("g", "g", "gemini", "u"), ModelInfo("gemini-2.0-flash")).supported is False


def test_provider_fields_are_not_replayed_elsewhere():
    history = [{"role": "assistant", "content": "", "reasoning": "r", "reasoning_details": [{"a": 1}],
                "source": {"provider": "openrouter", "model": "m"},
                "tool_calls": [{"id": "1", "name": "read", "arguments": "{}", "extra": {"x": 1}}]}]
    groq = build_messages(Provider("groq", "g", "groq", "u"), ModelInfo("m"), history)[0]
    assert set(groq) == {"role", "content", "tool_calls"} and "extra_content" not in groq["tool_calls"][0]
    gemini = build_messages(Provider("gemini", "g", "gemini", "u"), ModelInfo("gemini-3-flash"), history)[0]
    assert gemini["tool_calls"][0]["extra_content"]["google"]["thought_signature"].startswith("skip")


def test_stream_assembly_edge_cases():
    assembler = _Assembler(None)
    for piece in ["<thi", "nk>plan</th", "ink>\nAns", "wer"]:
        assembler.add({"choices": [{"delta": {"content": piece}}]})
    # Two parallel calls sent under the same index with different ids.
    for call_id in ("a", "b"):
        assembler.add({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": call_id, "function": {"name": "read", "arguments": "{}"}}]}}]})
    result = assembler.finish()
    assert result.reasoning == "plan" and result.content == "Answer"
    assert [c.id for c in result.tool_calls] == ["a", "b"]


def test_error_classification():
    assert http_error(413, "{}").kind == "context_overflow"
    assert http_error(401, "{}").retryable is False
    assert http_error(429, "{}").retryable
    assert http_error(400, '[{"error": {"message": "API key not valid"}}]').kind == "auth"


def test_config_validation():
    assert parse_value("max_steps", "Unlimited") == 0
    assert parse_value("max_steps", "200") == 200
    assert parse_value("temperature", "") is None
    for name, value in (("compaction_threshold", "10"), ("retry_limit", "x"), ("context_budget", "5")):
        with pytest.raises(ConfigError):
            parse_value(name, value)


def test_settings_persist_and_corrupt_database_recovers(home):
    data = home / ".zerocode"
    store = Store(data)
    settings = store.load_settings()
    settings.ai.max_steps, settings.ai.temperature = 0, 0.4
    store.save_settings(settings)
    store.close()
    store = Store(data)
    assert store.load_settings().ai.max_steps == 0 and store.load_settings().ai.temperature == 0.4
    store.close()
    (data / "zerocode.db").write_bytes(b"garbage" * 500)
    for extra in ("-wal", "-shm"):
        (data / f"zerocode.db{extra}").unlink(missing_ok=True)
    recovered = Store(data)
    assert "damaged" in recovered.warning and recovered.load_settings().ai.max_steps == 50
