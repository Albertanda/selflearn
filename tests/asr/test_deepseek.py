"""DeepSeek tool API wire contracts and long-recording integration."""

import asyncio
from io import BytesIO
import json
import uuid
import wave

import httpx
import pytest
from starlette.datastructures import UploadFile

from deeptutor.services.asr import jobs, media, provider, transcribe
from deeptutor.services.config.provider_runtime import (
    resolve_stt_runtime_config,
    resolve_tts_runtime_config,
)
from deeptutor.services.model_discovery.adapters import fetch_catalog
from deeptutor.services.model_discovery.types import Connection, adapter_kind
from deeptutor.services.voice import synthesize_speech, transcribe_audio
from deeptutor.services.voice.adapters import deepseek
from deeptutor.services.voice.base import VoiceProviderError


def catalog(service="stt"):
    return {
        "services": {
            service: {
                "active_profile_id": "ds",
                "active_model_id": "m",
                "profiles": [
                    {
                        "id": "ds",
                        "binding": "deepseek",
                        "api_key": "synthetic-test-secret",
                        "models": [
                            {
                                "id": "m",
                                "model": "deepseek-asr" if service == "stt" else "deepseek-tts",
                            }
                        ],
                    }
                ],
            }
        }
    }


def wav_data(seconds=0.1, rate=16000):
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * round(seconds * rate))
    return buf.getvalue()


def test_settings_defaults_and_limits():
    from deeptutor.api.routers.settings import _provider_choices

    cfg = resolve_stt_runtime_config(catalog=catalog())
    assert cfg.adapter == "deepseek" and cfg.request_style == "deepseek_asr"
    assert provider.capabilities(cfg).max_seconds == 120
    assert provider.capabilities(cfg).max_bytes == 8 * 1024 * 1024
    tts = resolve_tts_runtime_config(catalog=catalog("tts"))
    assert (tts.adapter, tts.voice, tts.response_format) == ("deepseek", "stella", "wav")
    choices = _provider_choices()
    assert (
        next(p for p in choices["tts"] if p["value"] == "deepseek")["default_response_format"]
        == "wav"
    )
    assert any(p["value"] == "deepseek" for p in choices["stt"])


@pytest.mark.parametrize(
    "base",
    [
        "https://api.deepseek.com",
        "https://api.deepseek.com/v1/",
        "https://api.deepseek.com/v1/tools",
        "https://api.deepseek.com/v1/tools/asr",
    ],
)
def test_native_endpoint_normalization(base):
    assert deepseek.tool_url(base, "asr") == "https://api.deepseek.com/v1/tools/asr"


@pytest.mark.asyncio
async def test_voice_facade_sends_file_only(monkeypatch):
    calls = []

    async def post(self, url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, json={"text": "测试。", "duration_ms": 100})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert (
        await transcribe_audio(wav_data(), catalog=catalog(), filename="voice.wav", language="zh")
        == "测试。"
    )
    url, kw = calls[0]
    assert url.endswith("/v1/tools/asr")
    assert set(kw) == {"headers", "files"}
    assert kw["files"]["file"][2] == "audio/wav"
    assert kw["headers"]["Authorization"] == "Bearer synthetic-test-secret"
    with pytest.raises(VoiceProviderError, match="120"):
        await deepseek.prepare_audio(wav_data(121), "long.wav")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_native_tts_and_wav_output(monkeypatch):
    calls = []

    async def post(self, url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(200, content=b"\x01\0" * 2400, headers={"content-type": "audio/pcm"})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    data, mime = await synthesize_speech("你好", catalog=catalog("tts"))
    assert mime == "audio/wav"
    with wave.open(BytesIO(data)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (24000, 1, 2400)
    assert calls[0][0].endswith("/v1/tools/tts")
    assert calls[0][1]["json"] == {
        "text": "你好",
        "voice_id": "stella",
        "format": "pcm",
        "filter_markdown": True,
    }
    with pytest.raises(VoiceProviderError):
        await synthesize_speech("hi", catalog=catalog("tts"), response_format="mp3")
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,mime,body",
    [
        (401, "application/json", b'{"secret":"synthetic-test-secret"}'),
        (200, "application/json", b'{"error":"bad"}'),
        (200, "audio/pcm", b"123"),
    ],
)
async def test_tts_rejects_errors_and_invalid_audio(monkeypatch, status, mime, body):
    async def post(*args, **kwargs):
        return httpx.Response(status, content=body, headers={"content-type": mime})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(VoiceProviderError) as caught:
        await synthesize_speech("hi", catalog=catalog("tts"))
    assert "synthetic-test-secret" not in str(caught.value)


@pytest.mark.asyncio
async def test_service_directory_is_a_preset_without_network():
    def never():
        raise AssertionError("Fixed tools must not query the LLM /models directory")

    conn = Connection.from_mapping(
        {"binding": "deepseek", "base_url": "https://api.deepseek.com", "api_key": "test"}
    )
    for service, identifier in [("stt", "deepseek-asr"), ("tts", "deepseek-tts")]:
        adapter = adapter_kind(service, conn)
        result = await fetch_catalog(conn, service, adapter, client_factory=never)
        assert result.models[0].id == identifier
        assert result.models[0].source.value == "preset"
        assert result.remote is False
    assert adapter_kind("llm", conn) == "openai_compatible"


@pytest.mark.asyncio
async def test_short_legacy_transcription_uses_native_adapter(tmp_path, monkeypatch):
    path = tmp_path / "short.wav"
    path.write_bytes(wav_data())
    monkeypatch.setattr(
        transcribe, "_stt_config", lambda: resolve_stt_runtime_config(catalog=catalog())
    )

    async def post(self, url, **kwargs):
        assert url.endswith("/tools/asr") and "data" not in kwargs
        return httpx.Response(200, json={"text": "旧入口也可用"})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = await transcribe.transcribe(path)
    assert result["text"] == "旧入口也可用" and not result["error"]


def test_long_lecture_uses_120_second_chunks_and_merges_in_order(asr_subject, asr_tools):
    cfg = resolve_stt_runtime_config(catalog=catalog())
    calls = []

    def handler(request):
        body = request.content
        assert request.url.path == "/v1/tools/asr"
        assert b'name="model"' not in body and b'name="language"' not in body
        # One multipart field, a 16kHz mono WAV file.
        start = body.index(b"RIFF")
        end = body.rfind(b"\r\n--")
        with wave.open(BytesIO(body[start:end])) as w:
            samples = w.getnframes()
        assert samples <= 120 * 16000
        calls.append(samples)
        return httpx.Response(200, json={"text": f"片段{samples}"})

    service = jobs.AsrJobService(
        asr_subject.subject_id,
        config=cfg,
        tools=asr_tools,
        provider_factory=lambda c: provider.OpenAICompatibleProvider(
            c, client_factory=lambda _: httpx.AsyncClient(transport=httpx.MockTransport(handler))
        ),
        transcription_order=lambda chunks: list(reversed(chunks)),
    )

    async def run():
        view, _ = await service.create_job(
            [UploadFile(filename="lecture.wav", file=BytesIO(wav_data(241)))],
            request_id=str(uuid.uuid4()),
        )
        async with asyncio.timeout(45):
            while service.get_job(view.job_id).status not in ("completed", "failed"):
                await asyncio.sleep(0.02)
        assert service.get_job(view.job_id).status == "completed"
        return service.get_result(view.job_id)

    result = asyncio.run(run())
    assert len(calls) >= 3 and sum(calls) == 241 * 16000
    expected = "\n".join(f"片段{n}" for n in reversed(calls))
    assert result["transcripts"][0]["text"] == expected


@pytest.mark.asyncio
async def test_browser_webm_normalizes_before_native_upload(asr_tools, tmp_path):
    source = tmp_path / "source.wav"
    source.write_bytes(wav_data(0.3))
    target = tmp_path / "browser.webm"
    code, _, _ = await media._run(
        [
            asr_tools.ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            media._wsl_path(source, asr_tools.ffmpeg),
            "-c:a",
            "libopus",
            media._wsl_path(target, asr_tools.ffmpeg),
        ],
        timeout=20,
    )
    assert code == 0
    audio = await deepseek.prepare_audio(target.read_bytes(), target.name)
    with wave.open(BytesIO(audio)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert 0 < w.getnframes() <= 6000
