"""Optional standalone OpenAI-compatible chat/completions adapter."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import ipaddress
import json
from math import ceil
import os
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import PaperError
from .protocol import SYSTEM_PROMPT

RETRY_STATUS = {408, 429, 500, 502, 503, 504}
MAX_ATTEMPTS = 4
MAX_RETRY_WAIT = 60
MAX_RESPONSE = 8 * 1024 * 1024


@dataclass(frozen=True)
class ApiSettings:
    endpoint: str
    model: str
    key: str = field(repr=False)

    @classmethod
    def from_env(cls, model: str | None = None):
        custom_base = os.environ.get("PAPER2OBS_API_BASE")
        base = (custom_base or "https://api.openai.com/v1").rstrip("/")
        url = urlsplit(base)
        if not url.hostname or url.username or url.password or url.query or url.fragment:
            raise PaperError("PAPER2OBS_API_BASE 必须是一个无凭据、查询参数或片段的 API 根地址。")
        try:
            loopback = ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = url.hostname == "localhost"
        if url.scheme != "https" and not (url.scheme == "http" and loopback):
            raise PaperError("远程 API 地址必须使用 HTTPS；本机回环地址可使用 HTTP。")
        key = os.environ.get("PAPER2OBS_API_KEY", "")
        if not custom_base:
            key = key or os.environ.get("OPENAI_API_KEY", "")
        if not key and not loopback:
            raise PaperError("请设置 PAPER2OBS_API_KEY，或改用 Skill 调用当前会话模型。")
        model = (model or os.environ.get("PAPER2OBS_MODEL", "")).strip()
        if not model:
            raise PaperError("请使用 --model 或 PAPER2OBS_MODEL 指定 LLM 模型。")
        endpoint = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        return cls(endpoint, model, key)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _retry_delay(headers, attempt: int, *, now: datetime | None = None) -> int:
    retry_after = str((headers or {}).get("Retry-After", "")).strip()
    if retry_after.isascii() and retry_after.isdecimal():
        try:
            return int(retry_after)
        except ValueError:  # too many decimal digits to represent a practical delay
            return MAX_RETRY_WAIT + 1
    if retry_after:
        try:
            retry_time = parsedate_to_datetime(retry_after)
        except (TypeError, ValueError, OverflowError):
            pass
        else:
            if retry_time.tzinfo is None:
                retry_time = retry_time.replace(tzinfo=timezone.utc)
            return max(0, ceil((retry_time - (now or datetime.now(timezone.utc))).total_seconds()))
    return 2 ** attempt


def complete(settings: ApiSettings, payload: dict, feedback: str = "") -> str:
    system = SYSTEM_PROMPT
    if feedback:
        system += "\n上次返回未通过程序校验，请纠正以下问题，重译这一批：\n" + feedback
    body = {"model": settings.model, "messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]}
    headers = {"Content-Type": "application/json"}
    if settings.key:
        headers["Authorization"] = f"Bearer {settings.key}"
    request = Request(settings.endpoint, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers)
    raw = b""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with build_opener(_NoRedirect()).open(request, timeout=180) as response:
                raw = response.read(MAX_RESPONSE + 1)
            break
        except HTTPError as exc:
            exc.close()
            if attempt == MAX_ATTEMPTS or exc.code not in RETRY_STATUS:
                raise PaperError(f"LLM API 返回 HTTP {exc.code}；请检查模型、端点、账号和上下文预算。"
                                 "已保存通过校验的批次。") from exc
            delay = _retry_delay(exc.headers, attempt)
            if delay > MAX_RETRY_WAIT:
                raise PaperError(f"LLM API 返回 HTTP {exc.code}，要求等待超过 {MAX_RETRY_WAIT} 秒；"
                                 "请按 Retry-After 等待后使用同一工作目录续跑。") from exc
            print(f"LLM API 返回 HTTP {exc.code}，{delay} 秒后重试（{attempt}/{MAX_ATTEMPTS - 1}）。", file=sys.stderr)
            time.sleep(delay)
        except (HTTPException, OSError) as exc:
            raise PaperError(f"LLM API 请求失败：{exc}。可用同一工作目录续跑。") from exc
    if len(raw) > MAX_RESPONSE:
        raise PaperError("LLM 响应过大，请减小 --target-chars。")
    try:
        choice = json.loads(raw)["choices"][0]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise PaperError("LLM 端点未返回兼容的 chat/completions 响应。") from exc
    if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
        raise PaperError("LLM 端点未返回兼容的 chat/completions 响应。")
    if choice.get("finish_reason") == "length":
        raise PaperError("LLM 输出被截断，请减小 --target-chars 后续跑。")
    content = choice["message"].get("content")
    if not isinstance(content, str) or not content.strip():
        raise PaperError("LLM 没有返回文本译文。")
    return content
