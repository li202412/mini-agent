"""Tests for timing, pricing, prompt cache affinity and provider error hints."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from mini_agent.cancel import CancelToken
from mini_agent.events import AssistantMessageDone, TurnFinished
from mini_agent.messages import (
    AssistantMessage,
    ResponseTiming,
    UserMessage,
    message_from_dict,
    message_to_dict,
)
from mini_agent.provider_events import ProviderDone, TextDelta
from mini_agent.session import JsonlSessionStorage
from mini_agent.usage import Usage
from mini_ai.errors import ProviderError
from mini_ai.fake import FakeProvider
from mini_ai.openai_compatible import OpenAICompatibleProvider
from mini_ai.pricing import (
    DEFAULT_CONTEXT_LIMITS,
    ModelPrice,
    cost_for_usage,
    model_context_limit,
    model_price,
)
from mini_ai.retry import RetryPolicy
from mini_coding.cli import main
from mini_coding.config import ConfigError, Settings, load_settings
from mini_coding.evals import EvalResult, EvalTask, load_results, render_report, results_to_json
from mini_coding.evals.runner import run_task
from mini_coding.render import Renderer
from mini_coding.session import CodingSession

KEY = "gpt-4o-mini"


def _provider(transport: httpx.MockTransport, *, max_attempts: int = 1) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        api_key="test-key",
        base_url="http://example.test/v1",
        model="test-model",
        transport=transport,
        retry=RetryPolicy(max_attempts=max_attempts, base_delay=0.001, max_delay=0.001),
    )


SSE_DONE = "data: [DONE]\n\n"


def test_response_timing_round_trips_through_messages() -> None:
    message = AssistantMessage(
        content="hi", timing=ResponseTiming(time_to_first_output_ms=120, total_duration_ms=340)
    )

    payload = message_to_dict(message)
    assert payload["timing"] == {"time_to_first_output_ms": 120, "total_duration_ms": 340}
    restored = message_from_dict(json.loads(json.dumps(payload)))
    assert isinstance(restored, AssistantMessage)
    assert restored.timing == ResponseTiming(120, 340)


def test_assistant_message_without_timing_keeps_legacy_shape() -> None:
    payload = message_to_dict(AssistantMessage(content="hi"))
    assert "timing" not in payload
    restored = message_from_dict(payload)
    assert isinstance(restored, AssistantMessage)
    assert restored.timing is None


def test_invalid_timing_payload_is_ignored() -> None:
    legacy = {"role": "assistant", "content": "hi", "tool_calls": []}
    assert isinstance(message_from_dict(legacy), AssistantMessage)
    for bad in ({"time_to_first_output_ms": "fast"}, {"total_duration_ms": True}, {}):
        broken = {"role": "assistant", "content": "hi", "timing": bad}
        restored = message_from_dict(broken)
        assert isinstance(restored, AssistantMessage)
        assert restored.timing is None


async def test_loop_attaches_timing_and_session_persists_it(tmp_path: Path) -> None:
    provider = FakeProvider(script=[[TextDelta("hello"), ProviderDone()]])
    settings = Settings(api_key="test", workspace=tmp_path)
    storage = JsonlSessionStorage.create(tmp_path / "timed.jsonl", metadata={})
    session = await CodingSession.create(settings, provider, storage=storage)

    done = [
        event async for event in session.prompt("hi") if isinstance(event, AssistantMessageDone)
    ]

    timing = done[0].message.timing
    assert timing is not None
    assert timing.total_duration_ms >= timing.time_to_first_output_ms >= 0
    reloaded = JsonlSessionStorage.load(tmp_path / "timed.jsonl")
    stored = reloaded.messages()[-1]
    assert isinstance(stored, AssistantMessage)
    assert stored.timing is not None


def test_renderer_shows_timing_speed_and_cost() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200), model=KEY)
    timing = ResponseTiming(time_to_first_output_ms=120, total_duration_ms=1000)

    renderer.render(AssistantMessageDone(AssistantMessage(content="hi", timing=timing)))
    renderer.render(TurnFinished(1, usage=Usage(input_tokens=1000, output_tokens=50)))

    output = buffer.getvalue()
    assert "tokens: in=1000 out=50" in output
    assert "ttft=120ms" in output
    assert "speed=50.0 tok/s" in output
    assert "cost=$0.0002" in output


def test_renderer_omits_cost_without_model() -> None:
    buffer = io.StringIO()
    renderer = Renderer(Console(file=buffer, width=200))

    renderer.render(AssistantMessageDone(AssistantMessage(content="hi")))
    renderer.render(TurnFinished(1, usage=Usage(input_tokens=1000, output_tokens=50)))

    output = buffer.getvalue()
    assert "tokens: in=1000 out=50" in output
    assert "cost=" not in output
    assert "ttft=" not in output


def test_pricing_lookup_and_overrides() -> None:
    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert model_price(KEY) == ModelPrice(0.15, 0.60)
    assert cost_for_usage(KEY, usage) == pytest.approx(0.75)
    assert cost_for_usage("unknown-model", usage) is None
    assert cost_for_usage(KEY, None) is None

    override = {KEY: ModelPrice(1.0, 2.0)}
    assert model_price(KEY, override) == ModelPrice(1.0, 2.0)
    assert cost_for_usage(KEY, usage, override) == pytest.approx(3.0)

    assert DEFAULT_CONTEXT_LIMITS[KEY] == 128_000
    assert model_context_limit(KEY) == 128_000
    assert model_context_limit("unknown-model") is None
    assert model_context_limit("unknown-model", {"unknown-model": 42}) == 42


def test_config_file_pricing_overrides_and_catalog_limit(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[pricing."demo-model"]\ninput_per_mtok = 1.0\noutput_per_mtok = 2.5\n',
        encoding="utf-8",
    )

    settings = load_settings(model="deepseek-chat", env={}, config_path=config)

    assert settings.pricing == {"demo-model": ModelPrice(1.0, 2.5)}
    assert settings.context_limit == 64_000
    assert load_settings(model="deepseek-chat", env={}, context_limit=5000).context_limit == 5000


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('pricing = "free"\n', "pricing must be a table"),
        ('[pricing."m"]\ninput_per_mtok = 1\n', "must be a non-negative number"),
        ('[pricing."m"]\ninput_per_mtok = 1\noutput_per_mtok = -1\n', "non-negative number"),
        ('[pricing."m"]\ninput_per_mtok = true\noutput_per_mtok = 1\n', "non-negative number"),
        (
            '[pricing."m"]\ninput_per_mtok = 1\noutput_per_mtok = 1\ncache = 1\n',
            "unknown pricing key",
        ),
    ],
)
def test_config_file_rejects_bad_pricing(tmp_path: Path, content: str, message: str) -> None:
    config = tmp_path / "config.toml"
    config.write_text(content, encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_settings(env={}, config_path=config)


async def test_eval_results_carry_cost_and_render_it() -> None:
    provider = _PricedFakeProvider(
        model=KEY,
        script=[
            [
                TextDelta("done"),
                ProviderDone(usage=Usage(input_tokens=1_000_000, output_tokens=1_000_000)),
            ]
        ],
    )
    result = await run_task(EvalTask(id="costed", prompt="go"), provider, prices=None)

    assert result.cost_usd == pytest.approx(0.75)
    payload = json.loads(results_to_json([result]))
    assert payload[0]["cost_usd"] == pytest.approx(0.75)

    buffer = io.StringIO()
    render_report([result], console=Console(file=buffer, width=200))
    output = buffer.getvalue()
    assert "$0.7500" in output
    assert "cost=$0.7500" in output


def test_eval_results_without_cost_stay_loadable(tmp_path: Path) -> None:
    legacy = EvalResult(
        task_id="old",
        passed=True,
        checks=(),
        stop_reason="completed",
        turns=1,
        usage=Usage(1, 2),
        duration_seconds=0.5,
    )
    baseline = tmp_path / "baseline.json"
    baseline.write_text(results_to_json([legacy]), encoding="utf-8")

    loaded = load_results(baseline)

    assert loaded[0].cost_usd is None
    buffer = io.StringIO()
    render_report(loaded, console=Console(file=buffer, width=200))
    assert "cost=" not in buffer.getvalue()


class _PricedFakeProvider(FakeProvider):
    """FakeProvider that also advertises a model name for pricing."""

    model: str = ""

    def __init__(self, *, model: str, script: Any) -> None:
        super().__init__(script=script)
        self.model = model


async def test_openai_provider_sends_prompt_cache_key() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=SSE_DONE, headers={"content-type": "text/event-stream"})

    provider = _provider(httpx.MockTransport(handler))
    events = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")],
            system_prompt="sys",
            tools=[],
            cancel=CancelToken(),
            cache_key="s" * 80,
        )
    ]
    assert any(isinstance(event, ProviderDone) for event in events)
    assert seen[-1]["prompt_cache_key"] == "s" * 64


async def test_openai_provider_omits_cache_key_by_default() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=SSE_DONE, headers={"content-type": "text/event-stream"})

    provider = _provider(httpx.MockTransport(handler))
    _ = [
        event
        async for event in provider.stream(
            [UserMessage(content="hi")], system_prompt="sys", tools=[], cancel=CancelToken()
        )
    ]
    assert "prompt_cache_key" not in seen[-1]


@pytest.mark.parametrize(
    ("body", "expected_kind"),
    [
        ("This model's maximum context length is 128000 tokens", "context_overflow"),
        ("prompt is too long: 210000 tokens > 200000 maximum", "context_overflow"),
        ("invalid request: unknown field", None),
    ],
)
async def test_openai_provider_classifies_context_overflow(
    body: str, expected_kind: str | None
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": body}})

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match="HTTP 400") as exc_info:
        _ = [
            event
            async for event in provider.stream(
                [UserMessage(content="hi")], system_prompt="sys", tools=[], cancel=CancelToken()
            )
        ]
    assert exc_info.value.status == 400
    assert exc_info.value.kind == expected_kind


async def test_openai_provider_names_transport_exception() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match=r"request failed \(ConnectError\)") as exc_info:
        _ = [
            event
            async for event in provider.stream(
                [UserMessage(content="hi")], system_prompt="sys", tools=[], cancel=CancelToken()
            )
        ]
    assert exc_info.value.retryable is True


async def test_stream_error_message_includes_code() -> None:
    body = 'data: {"error":{"message":"slow down","code":"rate_limit_exceeded"}}\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    provider = _provider(httpx.MockTransport(handler))
    with pytest.raises(ProviderError, match=r"stream error \(rate_limit_exceeded\)"):
        _ = [
            event
            async for event in provider.stream(
                [UserMessage(content="hi")], system_prompt="sys", tools=[], cancel=CancelToken()
            )
        ]


def test_eval_cli_passes_pricing_overrides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "t.toml").write_text(
        '[task]\nid = "t"\nprompt = "go"\n\n'
        '[[checks]]\ntype = "file_exists"\npath = "missing.txt"\n',
        encoding="utf-8",
    )
    config = tmp_path / "config.toml"
    config.write_text(
        '[pricing."priced-model"]\ninput_per_mtok = 1.0\noutput_per_mtok = 1.0\n',
        encoding="utf-8",
    )
    provider = _PricedFakeProvider(
        model="priced-model",
        script=[
            [TextDelta("done"), ProviderDone(usage=Usage(input_tokens=1000, output_tokens=50))]
        ],
    )

    code = main(
        ["eval", "--tasks", str(tasks_dir), "--json", "--config", str(config)],
        provider_factory=lambda _settings: provider,
    )

    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload[0]["cost_usd"] == pytest.approx(0.00105)


def test_config_file_wrap_up_final_turn(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("wrap_up_final_turn = false\n", encoding="utf-8")
    assert load_settings(env={}, config_path=config).wrap_up_final_turn is False

    missing = tmp_path / "missing.toml"
    assert load_settings(env={}, config_path=missing).wrap_up_final_turn is True

    bad = tmp_path / "bad.toml"
    bad.write_text('wrap_up_final_turn = "no"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="wrap_up_final_turn must be true or false"):
        load_settings(env={}, config_path=bad)
