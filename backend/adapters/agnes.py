import time
from typing import Optional
import httpx
from .base import ProviderAdapter, ModelInfo, HealthInfo
from config import PROBE_TIMEOUT_SECONDS, SLOW_RESPONSE_THRESHOLD_MS
from services.rate_limit import parse_rate_limit_headers, parse_remaining_headers

_BASE = "https://apihub.agnes-ai.com/v1"


def _infer_category(model_id: str) -> str:
    lower = model_id.lower()
    # Text-to-image / text-to-video generation models do not accept chat
    # requests; classify them so the chat-prober skips them (and so they stay
    # out of /v1/models). Only the chat-capable flash model is whitelisted.
    if "video" in lower:
        return "video"
    if "image" in lower:
        return "image"
    return "text"


class AgnesAdapter(ProviderAdapter):

    @property
    def provider_id(self) -> str:
        return "agnes"

    @property
    def display_name(self) -> str:
        return "Agnes AI"

    @property
    def default_base_url(self) -> str:
        return _BASE

    async def validate_key(self, key: str, base_url: str) -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {key}"},
            )
            if r.status_code == 401:
                raise ValueError("Invalid API key")
            r.raise_for_status()

    async def list_models(self, key: str, base_url: str) -> list[ModelInfo]:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{base_url}/models",
                headers={"Authorization": f"Bearer {key}"},
            )
            r.raise_for_status()
            data = r.json()

        models = []
        for m in data.get("data", []):
            model_id = m.get("id", "")
            models.append(ModelInfo(
                model_id=model_id,
                display_name=model_id,
                category=_infer_category(model_id),
                raw=m,
            ))
        return models

    def detect_free_from_api(self, model: ModelInfo) -> Optional[dict]:
        # Agnes doesn't expose pricing in the models API; rely on whitelist.
        return None

    async def health_check(self, model_id: str, key: str, base_url: str) -> HealthInfo:
        payload = {
            "model": model_id,
            "messages": [{"role": "user", "content": "你是什么模型"}],
            "max_tokens": 20,
        }
        # Agnes has very high first-token latency (routinely 8-20s, occasionally
        # up to 60s). The default PROBE_TIMEOUT_SECONDS (10s) is too short and
        # marks reachable models as timed-out. Use a generous timeout here so
        # the probe reflects actual reachability rather than Agnes's slowness.
        probe_timeout = max(PROBE_TIMEOUT_SECONDS, 30)
        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=probe_timeout) as client:
                r = await client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json=payload,
                )
        except httpx.TimeoutException:
            return HealthInfo(status="slow", response_ms=probe_timeout * 1000, error_code="timeout")
        except httpx.RequestError:
            return HealthInfo(status="slow", response_ms=0, error_code="network_error")

        response_ms = int((time.monotonic() - start) * 1000)

        if r.status_code == 200:
            try:
                content = r.json()["choices"][0]["message"]["content"]
                if not content or not content.strip():
                    return HealthInfo(status="down", response_ms=response_ms, error_code="empty_response")
            except (KeyError, IndexError, TypeError):
                return HealthInfo(status="down", response_ms=response_ms, error_code="empty_response")
            status = "healthy" if response_ms < SLOW_RESPONSE_THRESHOLD_MS else "slow"
            return HealthInfo(
                status=status, response_ms=response_ms,
                observed_rate_limit=parse_rate_limit_headers(r),
                observed_remaining=parse_remaining_headers(r),
            )
        if r.status_code == 429:
            # 429 means the model is online but currently rate-limited — it's
            # not down. Mark it slow so it stays in the pool at lower priority
            # rather than being excluded entirely.
            return HealthInfo(status="slow", response_ms=response_ms, error_code="rate_limited",
                              observed_rate_limit=parse_rate_limit_headers(r),
                              observed_remaining=parse_remaining_headers(r))
        if r.status_code in (401, 403):
            return HealthInfo(status="down", response_ms=response_ms, error_code="auth_failed")
        if r.status_code == 404:
            return HealthInfo(status="down", response_ms=response_ms, error_code="not_found")
        if 400 <= r.status_code < 500:
            return HealthInfo(status="down", response_ms=response_ms, error_code="bad_request")
        return HealthInfo(status="slow", response_ms=response_ms, error_code="server_error")
