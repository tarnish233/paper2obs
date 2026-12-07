"""Optional standalone OpenAI-compatible chat/completions adapter."""

from dataclasses import dataclass, field
import ipaddress
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import PaperError
from .protocol import SYSTEM_PROMPT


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
    try:
        with build_opener(_NoRedirect()).open(request, timeout=180) as response:
            maximum = 8 * 1024 * 1024
            raw = response.read(maximum + 1)
            if len(raw) > maximum:
                raise PaperError("LLM 响应过大，请减小 --target-chars。")
            choice = json.loads(raw)["choices"][0]
    except HTTPError as exc:
        raise PaperError(f"LLM API 返回 HTTP {exc.code}；请检查模型、端点、账号和上下文预算。已保存通过校验的批次。") from exc
    except (URLError, OSError) as exc:
        raise PaperError(f"LLM API 请求失败：{exc}。可用同一工作目录续跑。") from exc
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
