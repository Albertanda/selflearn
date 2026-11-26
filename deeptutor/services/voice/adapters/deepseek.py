"""DeepSeek native voice tool APIs (2026-11-14 official contract).

These services have no upstream model parameter. Catalog IDs are local labels.
References: https://api-docs.deepseek.com/guides/asr/ and /guides/tts/.
"""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
from urllib.parse import urlsplit, urlunsplit
import wave

import httpx

from deeptutor.services.voice.base import (
    BaseSTTAdapter,
    BaseTTSAdapter,
    VoiceProviderError,
    VoiceProviderHTTPError,
    build_auth_headers,
)
from deeptutor.services.voice.config import STTConfig, TTSConfig

MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_SECONDS = 120
MAX_SOURCE_BYTES = 25 * 1024 * 1024
LIMIT_MESSAGE = (
    "DeepSeek 单次语音识别最多支持 120 秒、8 MiB；长录音请通过课堂录音上传，系统会自动分段。"
)


def tool_url(base_url: str, tool: str) -> str:
    parts = urlsplit((base_url or "").strip())
    if (
        parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise VoiceProviderError("DeepSeek 接口地址无效。")
    path = parts.path.rstrip("/")
    if path.endswith(f"/tools/{tool}"):
        pass
    elif path.endswith("/tools"):
        path += f"/{tool}"
    else:
        if not path.endswith("/v1"):
            path += "/v1"
        path += f"/tools/{tool}"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _check_response(response: httpx.Response, action: str) -> None:
    if response.status_code == 200:
        return
    reason = {
        401: "密钥无效，请检查 API Key。",
        403: "访问被拒绝，请检查账户权限。",
        402: "余额不足，请检查账户状态。",
        413: LIMIT_MESSAGE,
        429: "请求过于频繁，请稍后重试。",
        503: "服务暂时繁忙，请稍后重试。",
        504: "服务处理超时，请稍后重试。",
    }.get(response.status_code, f"请求失败（HTTP {response.status_code}）。")
    # Do not forward upstream bodies, credentials or request URLs to the UI.
    raise VoiceProviderHTTPError(f"DeepSeek {action}：{reason}", status_code=response.status_code)


def parse_transcript(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError as exc:
        raise VoiceProviderError("DeepSeek 返回了无效的转写结果。") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("error")
        or not isinstance(payload.get("text"), str)
    ):
        raise VoiceProviderError("DeepSeek 返回了无效的转写结果。")
    return payload["text"].strip()


async def prepare_audio(audio: bytes, filename: str) -> bytes:
    """Bound short microphone uploads and normalize WebM/other formats to WAV."""
    if not audio:
        raise VoiceProviderError("没有可识别的音频。")
    if len(audio) > MAX_SOURCE_BYTES:
        raise VoiceProviderError(LIMIT_MESSAGE)
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            frames, rate = wav.getnframes(), wav.getframerate()
            if frames <= 0 or rate <= 0:
                raise VoiceProviderError("音频为空或无效。")
            if frames > MAX_AUDIO_SECONDS * rate:
                raise VoiceProviderError(LIMIT_MESSAGE)
            if (rate, wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2):
                if len(audio) > MAX_AUDIO_BYTES or len(wav.readframes(frames)) != frames * 2:
                    raise VoiceProviderError("音频数据不完整或超过 DeepSeek 大小限制。")
                return audio
    except (wave.Error, EOFError):
        pass
    from deeptutor.services.asr import media
    from deeptutor.services.asr.contracts import AUDIO_JOB_EXTENSIONS
    from deeptutor.subjects.errors import AsrOperationError

    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_JOB_EXTENSIONS:
        suffix = ".webm"
    try:
        with tempfile.TemporaryDirectory(prefix="deepseek-asr-") as directory:
            source, target = Path(directory) / f"clip{suffix}", Path(directory) / "normalized.wav"
            source.write_bytes(audio)
            info = await media.probe(source)
            if info.duration_ms > MAX_AUDIO_SECONDS * 1000:
                raise VoiceProviderError(LIMIT_MESSAGE)
            await media.normalize_to_wav(source, target, timeout=60)
            frames, rate, channels, width = media.wav_info(target)
            if frames > MAX_AUDIO_SECONDS * rate or target.stat().st_size > MAX_AUDIO_BYTES:
                raise VoiceProviderError(LIMIT_MESSAGE)
            if frames <= 0 or (rate, channels, width) != (16000, 1, 2):
                raise VoiceProviderError("音频转换结果无效。")
            return target.read_bytes()
    except AsrOperationError as exc:
        raise VoiceProviderError("音频转换失败，请确认文件有效且 FFmpeg/FFprobe 可用。") from exc


class DeepSeekSTTAdapter(BaseSTTAdapter):
    async def transcribe(
        self,
        audio: bytes,
        config: STTConfig,
        *,
        filename="audio.webm",
        content_type="application/octet-stream",
    ) -> str:
        normalized = await prepare_audio(audio, filename)
        headers = {**build_auth_headers(config.auth_style, config.api_key), **config.extra_headers}
        try:
            async with httpx.AsyncClient(timeout=config.request_timeout) as client:
                response = await client.post(
                    tool_url(config.base_url, "asr"),
                    headers=headers,
                    files={"file": ("clip.wav", normalized, "audio/wav")},
                )
        except httpx.TimeoutException as exc:
            raise VoiceProviderError("DeepSeek 语音识别超时，请稍后重试。") from exc
        except httpx.HTTPError as exc:
            raise VoiceProviderError("无法连接 DeepSeek 语音识别服务。") from exc
        _check_response(response, "语音识别")
        return parse_transcript(response)


class DeepSeekTTSAdapter(BaseTTSAdapter):
    async def synthesize(self, text: str, config: TTSConfig) -> tuple[bytes, str]:
        voice = config.voice or "stella"
        fmt = config.response_format or "wav"
        if voice not in {"stella", "tide"}:
            raise VoiceProviderError("DeepSeek 音色请选择 stella（女声）或 tide（男声）。")
        if fmt not in {"wav", "pcm"}:
            raise VoiceProviderError("DeepSeek 语音输出仅支持 WAV 或 PCM 格式。")
        if config.speed not in (None, 1.0):
            raise VoiceProviderError("DeepSeek 暂不支持调整语速。")
        # Count all non-ASCII characters conservatively at two billing units.
        if not text.strip() or sum(1 if ord(c) < 128 else 2 for c in text) > 10000:
            raise VoiceProviderError("DeepSeek 朗读文本为空或过长，请缩短文本。")
        headers = {**build_auth_headers(config.auth_style, config.api_key), **config.extra_headers}
        # PCM has no provisional WAV length header. Build a complete WAV only
        # after the HTTP stream finishes; interrupted HTTP bodies raise below.
        payload = {"text": text, "voice_id": voice, "format": "pcm", "filter_markdown": True}
        try:
            async with httpx.AsyncClient(timeout=config.request_timeout) as client:
                response = await client.post(
                    tool_url(config.base_url, "tts"), headers=headers, json=payload
                )
        except httpx.TimeoutException as exc:
            raise VoiceProviderError("DeepSeek 语音合成超时，请缩短文本后重试。") from exc
        except httpx.HTTPError as exc:
            raise VoiceProviderError("DeepSeek 语音合成连接中断，未生成完整音频。") from exc
        _check_response(response, "语音合成")
        audio = response.content
        if (
            "audio/pcm" not in response.headers.get("content-type", "").lower()
            or not audio
            or len(audio) % 2
            or len(audio) > 24000 * 2 * 1800
        ):
            raise VoiceProviderError("DeepSeek 返回了无效的音频数据。")
        if fmt == "pcm":
            return audio, "audio/pcm;rate=24000;channels=1"
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(audio)
        return buffer.getvalue(), "audio/wav"
