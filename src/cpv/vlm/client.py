"""Shared provider, retry, parsing, and image-budget primitives for VLM callers."""
from __future__ import annotations

import base64
import email.utils
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Iterable

import cv2
import numpy as np
from openai import BadRequestError, OpenAI

from ..config import get_settings
from ..errors import ERROR_CODES, VLMError
from ..structured_logging import get_logger, log_event
from ..cv.image_io import read_image

LOGGER = get_logger("cpv.vlm")


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    api_key: str
    base_url: str
    model: str
    timeout: float = 180.0
    max_retries: int = 3
    backoff_base: float = 1.0
    image_max_edge: int = 1536
    image_quality: int = 88
    image_max_images: int = 0
    request_max_bytes: int = 20 * 1024 * 1024
    fallback_provider: str = ""
    fallback_api_key: str = ""
    fallback_base_url: str = ""
    fallback_model: str = ""
    fallback_image_max_edge: int = 1536
    fallback_image_max_images: int = 0
    supports_detail: bool = True
    fallback_supports_detail: bool = True


def provider_config() -> ProviderConfig:
    settings = get_settings(reload=True)
    provider = settings.VLM_PROVIDER or "deepseek"
    provider_key = provider.upper().replace("-", "_")
    provider_value = lambda suffix, default="": str(settings.value(f"{provider_key}_{suffix}", default) or "").strip()
    api_key = (settings.VLM_API_KEY if settings.is_explicit("VLM_API_KEY") else provider_value("API_KEY")) or settings.DEEPSEEK_API_KEY
    base_url = (settings.VLM_BASE_URL if settings.is_explicit("VLM_BASE_URL") else provider_value("BASE_URL")) or settings.DEEPSEEK_BASE_URL
    model = (settings.VLM_MODEL if settings.is_explicit("VLM_MODEL") else provider_value("MODEL")) or settings.DEEPSEEK_MODEL
    return ProviderConfig(
        provider=provider,
        api_key=api_key, base_url=base_url, model=model,
        timeout=settings.VLM_TIMEOUT, max_retries=settings.VLM_MAX_RETRIES,
        backoff_base=settings.VLM_BACKOFF_BASE, image_max_edge=settings.VLM_IMAGE_MAX_EDGE,
        image_quality=settings.VLM_IMAGE_QUALITY, image_max_images=settings.VLM_IMAGE_MAX_IMAGES,
        request_max_bytes=settings.VLM_REQUEST_MAX_BYTES,
        fallback_provider=settings.VLM_FALLBACK_PROVIDER,
        fallback_api_key=settings.VLM_FALLBACK_API_KEY or str(settings.value(f"{settings.VLM_FALLBACK_PROVIDER.upper().replace('-', '_')}_API_KEY", "") or ""),
        fallback_base_url=settings.VLM_FALLBACK_BASE_URL or str(settings.value(f"{settings.VLM_FALLBACK_PROVIDER.upper().replace('-', '_')}_BASE_URL", "") or ""),
        fallback_model=settings.VLM_FALLBACK_MODEL or str(settings.value(f"{settings.VLM_FALLBACK_PROVIDER.upper().replace('-', '_')}_MODEL", "") or ""),
        fallback_image_max_edge=settings.VLM_FALLBACK_IMAGE_MAX_EDGE,
        fallback_image_max_images=settings.VLM_FALLBACK_IMAGE_MAX_IMAGES,
        supports_detail=settings.VLM_SUPPORTS_DETAIL,
        fallback_supports_detail=settings.VLM_FALLBACK_SUPPORTS_DETAIL,
    )


def create_client(config: ProviderConfig | None = None, *, fallback: bool = False) -> OpenAI:
    config = config or provider_config()
    key = (config.fallback_api_key or config.api_key) if fallback else config.api_key
    base = (config.fallback_base_url or config.base_url) if fallback else config.base_url
    if not key:
        raise VLMError("AUTH", "请配置 VLM_API_KEY（兼容 DEEPSEEK_API_KEY）")
    return OpenAI(api_key=key, base_url=base or config.base_url, timeout=config.timeout)


def _encode(img: np.ndarray, edge: int, quality: int) -> bytes:
    height, width = img.shape[:2]
    scale = min(1.0, edge / max(height, width))
    if scale < 1:
        img = cv2.resize(img, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise VLMError("IMAGE_TOO_LARGE", "图片编码失败")
    return buf.tobytes()


def encode_image(path: str, max_edge: int | None = None, quality: int | None = None,
                 *, max_bytes: int | None = None, config: ProviderConfig | None = None) -> str:
    config = config or provider_config()
    img = read_image(path)
    edge = min(max_edge or config.image_max_edge, config.image_max_edge)
    quality = quality or config.image_quality
    budget = max_bytes or config.request_max_bytes
    while True:
        data = _encode(img, edge, quality)
        if len(data) <= budget:
            return "data:image/jpeg;base64," + base64.b64encode(data).decode()
        if edge <= 256 and quality <= 30:
            raise VLMError("IMAGE_TOO_LARGE", f"单张图片无法压至预算 {budget} bytes")
        edge = max(256, int(edge * .8))
        quality = max(30, quality - 8)


def image_items(content: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in content if item.get("type") == "image_url"]


def limit_image_content(content: list[dict[str, Any]], max_images: int = 0) -> list[dict[str, Any]]:
    if max_images and len(image_items(content)) > max_images:
        raise VLMError("IMAGE_TOO_LARGE", f"请求有 {len(image_items(content))} 张图片，provider 上限为 {max_images}；为保留证据未丢弃图片")
    return content


def batch_image_content(content: list[dict[str, Any]], batch_size: int = 0) -> list[list[dict[str, Any]]]:
    images = image_items(content)
    if not batch_size or len(images) <= batch_size:
        return [content]
    prefix = [item for item in content if item.get("type") != "image_url"]
    return [prefix + images[start:start + batch_size] for start in range(0, len(images), batch_size)]


def _resize_data_url(url: str, edge: int, quality: int) -> str:
    try:
        raw = base64.b64decode(url.split(",", 1)[1])
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return url
        return "data:image/jpeg;base64," + base64.b64encode(_encode(img, edge, quality)).decode()
    except (ValueError, IndexError):
        return url


def prepare_image_content(content: list[dict], config: ProviderConfig | None = None,
                          *, fallback: bool = False) -> list[dict]:
    config = config or provider_config()
    images = image_items(content)
    max_images = config.fallback_image_max_images if fallback else config.image_max_images
    limit_image_content(content, max_images)
    total = len(json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if total <= config.request_max_bytes:
        return [{**item, "image_url": dict(item["image_url"])} if item.get("type") == "image_url"
                else dict(item) for item in content]
    if not images:
        return content
    fixed_content = [{**item, "image_url": {**item["image_url"], "url": ""}}
                     if item.get("type") == "image_url" else item for item in content]
    fixed_size = len(json.dumps(fixed_content, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    share = (config.request_max_bytes - fixed_size) // len(images)
    if share <= 0:
        raise VLMError("IMAGE_TOO_LARGE", "文本与请求结构本身已超过请求预算")
    result = [dict(item) for item in content]
    for item in result:
        if item.get("type") != "image_url":
            continue
        image_url = dict(item["image_url"])
        edge, quality = (config.fallback_image_max_edge if fallback else config.image_max_edge), config.image_quality
        while len(image_url.get("url", "")) > share:
            if edge <= 256 and quality <= 30:
                raise VLMError("IMAGE_TOO_LARGE", "所有图片无法在不丢弃证据的前提下压入请求预算")
            edge, quality = max(256, int(edge * .8)), max(30, quality - 8)
            image_url["url"] = _resize_data_url(image_url.get("url", ""), edge, quality)
        item["image_url"] = image_url
    final_size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if final_size > config.request_max_bytes:
        raise VLMError("IMAGE_TOO_LARGE", f"图片负载 {final_size} 超过预算 {config.request_max_bytes}")
    return result


def detail_for_image(kind: str = "panorama", *, supports_detail: bool = True) -> str:
    return "high" if supports_detail and kind in {"crop", "tower_crop"} else "auto"


def model_from_note(note: str, default: str) -> str:
    return note.rsplit("model=", 1)[1] if ";model=" in note else default


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if fence:
        text = fence.group(1).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("模型返回的 JSON 须为对象")
    return value


def classify_error(error: BaseException) -> str:
    status = getattr(error, "status_code", None) or getattr(error, "status", None)
    response = getattr(error, "response", None)
    body = getattr(response, "text", "") or ""
    if not body and hasattr(error, "body"):
        body = str(getattr(error, "body", ""))
    code = str(getattr(error, "code", "") or "").lower()
    text = f"{error} {body} {code}".lower()
    if status in (401, 403) or any(word in text for word in ("unauthorized", "invalid api key", "authentication")):
        return "AUTH"
    if status == 429:
        return "RATE_LIMIT"
    if status == 413 or any(word in text for word in ("payload too large", "image too large", "request body too large")):
        return "IMAGE_TOO_LARGE"
    if isinstance(error, (TimeoutError,)) or "timeout" in text or "timed out" in text:
        return "TIMEOUT"
    if isinstance(status, int) and status >= 500:
        return "SERVER_5XX"
    if isinstance(error, BadRequestError) or status == 400:
        if any(word in text for word in ("vision", "image_url", "image input", "does not support image", "not support image")):
            return "UNSUPPORTED_VISION"
        return "BAD_REQUEST"
    return "UNKNOWN"


def _retry_after(error: BaseException) -> float | None:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", {}) or {}
    try:
        return max(0.0, float(headers.get("retry-after")))
    except (TypeError, ValueError):
        try:
            parsed = email.utils.parsedate_to_datetime(headers.get("retry-after"))
            return max(0.0, parsed.timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return None


def _sleep(backoff: float, attempt: int, error: BaseException) -> None:
    wait = _retry_after(error)
    time.sleep(wait if wait is not None else backoff * 2 ** (attempt - 1))


def _vision_error(code: str, error: BaseException) -> bool:
    text = str(error).lower()
    return code == "UNSUPPORTED_VISION" or (code == "BAD_REQUEST" and any(
        word in text for word in ("vision", "image_url", "image input", "image not supported")))


def _detail_error(error: BaseException) -> bool:
    text = str(error).lower()
    return "detail" in text and any(word in text for word in ("unsupported", "not support", "invalid", "unknown"))


def call_model(client, model: str, content: list[dict], think: bool,
               max_tokens: int | None = None, *, max_retries: int | None = None,
               backoff_base: float | None = None, logger: logging.Logger | None = None,
               attempts_out: list[dict[str, Any]] | None = None):
    logger = logger or LOGGER
    config = provider_config()
    retries = config.max_retries if max_retries is None else min(3, max(0, max_retries))
    backoff = config.backoff_base if backoff_base is None else max(0.0, backoff_base)
    attempts: list[dict[str, Any]] = []
    if attempts_out is None:
        attempts_out = attempts
    providers = [(client, model, False)]
    fallback_enabled = bool(config.fallback_model)
    switched = False
    compatibility = []
    if not think:
        compatibility.extend([('reasoning_effort=none', {"extra_body": {"reasoning_effort": "none"}}),
                              ('thinking=disabled', {"extra_body": {"thinking": {"type": "disabled"}}})])
    compatibility.append(("default", {}))
    for provider_client, active_model, is_fallback in providers:
        try:
            prepared = prepare_image_content(content, config, fallback=is_fallback)
        except VLMError as error:
            row = {"model": active_model, "option": "image_budget", "attempt": 1,
                   "elapsed_seconds": 0, "error_code": error.code,
                   "image_count": len(image_items(content)), "payload_bytes": sum(
                       len(item["image_url"].get("url", "")) for item in image_items(content)),
                   "error": str(error)}
            attempts.append(row)
            if attempts_out is not attempts:
                attempts_out.append(row)
            log_event(logger, "vlm_attempt", "VLM attempt", **row)
            if not is_fallback and fallback_enabled:
                switched = True
                try:
                    providers.append((create_client(config, fallback=True), config.fallback_model, True))
                except VLMError as fallback_error:
                    row = {"model": config.fallback_model, "option": "create_client", "attempt": 1,
                           "elapsed_seconds": 0, "error_code": fallback_error.code,
                           "error": str(fallback_error)}
                    attempts.append(row)
                    if attempts_out is not attempts:
                        attempts_out.append(row)
                    log_event(logger, "vlm_attempt", "VLM attempt", **row)
            continue
        supports_detail = config.fallback_supports_detail if is_fallback else config.supports_detail
        if not supports_detail:
            prepared = [dict(item) for item in prepared]
            for item in image_items(prepared):
                item["image_url"] = {**item["image_url"], "detail": "auto"}
        for option_name, option in compatibility:
            use_json = True
            detail_downgraded = False
            stop_provider = False
            while True:
                kwargs = {"model": active_model, "messages": [{"role": "user", "content": prepared}], **option}
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                if use_json:
                    kwargs["response_format"] = {"type": "json_object"}
                started = time.perf_counter()
                try:
                    response = provider_client.chat.completions.create(**kwargs)
                    elapsed = round(time.perf_counter() - started, 4)
                    attempt_number = sum(row["model"] == active_model and row["option"].startswith(option_name) for row in attempts) + 1
                    row = {"model": active_model, "option": option_name + ("+json" if use_json else ""),
                                     "attempt": attempt_number, "elapsed_seconds": elapsed, "error_code": None,
                                     "image_count": len(image_items(prepared)),
                                     "payload_bytes": sum(len(i["image_url"].get("url", "")) for i in image_items(prepared))}
                    attempts.append(row)
                    if attempts_out is not attempts:
                        attempts_out.append(row)
                    log_event(logger, "vlm_attempt", "VLM attempt", **row)
                    return response, f"{option_name}{'+json' if use_json else ''};model={active_model}"
                except Exception as error:
                    code = classify_error(error)
                    if (_vision_error(code, error) or (code == "BAD_REQUEST" and _detail_error(error))) and not detail_downgraded:
                        changed = False
                        for item in image_items(prepared):
                            if item["image_url"].get("detail") == "high":
                                item["image_url"]["detail"] = "auto"
                                changed = True
                        if changed:
                            row = {"model": active_model, "option": option_name + ("+json" if use_json else "") + "+detail=high",
                                   "attempt": sum(r["model"] == active_model and r["option"].startswith(option_name) for r in attempts) + 1,
                                   "elapsed_seconds": round(time.perf_counter() - started, 4), "error_code": code,
                                   "image_count": len(image_items(prepared)),
                                   "payload_bytes": sum(len(i["image_url"].get("url", "")) for i in image_items(prepared)),
                                   "error": str(error)[:400]}
                            attempts.append(row)
                            if attempts_out is not attempts:
                                attempts_out.append(row)
                            log_event(logger, "vlm_attempt", "VLM attempt", **row)
                            detail_downgraded = True
                            option_name += "+detail_auto"
                            continue
                    elapsed = round(time.perf_counter() - started, 4)
                    attempts.append({"model": active_model, "option": option_name + ("+json" if use_json else ""),
                                     "attempt": sum(row["model"] == active_model and row["option"].startswith(option_name) for row in attempts) + 1,
                                     "elapsed_seconds": elapsed, "error_code": code,
                                     "image_count": len(image_items(prepared)),
                                     "payload_bytes": sum(len(i["image_url"].get("url", "")) for i in image_items(prepared)),
                                     "error": str(error)[:400]})
                    if attempts_out is not attempts:
                        attempts_out.append(attempts[-1])
                    log_event(logger, "vlm_attempt", "VLM attempt", **attempts[-1])
                    if code == "BAD_REQUEST" and use_json:
                        use_json = False
                        continue
                    if code == "BAD_REQUEST":
                        break
                    if code in {"RATE_LIMIT", "SERVER_5XX", "TIMEOUT"} and attempts[-1]["attempt"] <= retries:
                        _sleep(backoff, attempts[-1]["attempt"], error)
                        continue
                    if code in {"UNSUPPORTED_VISION", "AUTH", "IMAGE_TOO_LARGE", "RATE_LIMIT", "SERVER_5XX", "TIMEOUT"}:
                        stop_provider = True
                        break
                    raise VLMError(code, str(error), attempts) from error
                break
            if stop_provider:
                break
        if not switched and fallback_enabled:
            switched = True
            try:
                providers.append((create_client(config, fallback=True), config.fallback_model, True))
            except VLMError as error:
                row = {"model": config.fallback_model, "option": "create_client", "attempt": 1,
                       "elapsed_seconds": 0, "error_code": error.code, "error": str(error)}
                attempts.append(row)
                if attempts_out is not attempts:
                    attempts_out.append(row)
                log_event(logger, "vlm_attempt", "VLM attempt", **row)
        else:
            break
    code = attempts[-1]["error_code"] if attempts else "UNKNOWN"
    raise VLMError(code or "UNKNOWN", "所有 provider 参数尝试均失败", attempts)


def call_json(client, model: str, content: list[dict], think: bool, *, max_tokens: int | None = None,
              repair_retries: int = 1, **kwargs):
    """Call and parse JSON, with shared format-only repair attempts."""
    history = []
    model_call = kwargs.pop("model_call", call_model)
    current = content
    for repair_index in range(repair_retries + 1):
        call_kwargs = {**kwargs, "attempts_out": history} if model_call is call_model else kwargs
        try:
            response, note = model_call(client, model, current, think, max_tokens, **call_kwargs)
        except VLMError as error:
            chain = history if model_call is call_model else [*history, *error.attempts]
            raise VLMError(error.code, error.message, chain) from error
        text = response.choices[0].message.content or ""
        try:
            return response, parse_json(text), note
        except (json.JSONDecodeError, ValueError) as error:
            history.append({"model": model_from_note(note, model), "option": f"json_repair_{repair_index + 1}",
                            "attempt": repair_index + 1, "elapsed_seconds": 0, "error_code": "JSON_INVALID",
                            "error": str(error)})
            log_event(LOGGER, "vlm_attempt", "VLM attempt", **history[-1])
            if repair_index >= repair_retries:
                raise VLMError("JSON_INVALID", "模型连续返回无效 JSON", history) from error
            current = [*content, {"type": "text", "text": "上一次模型输出如下：\n" + text +
                                 "\n请将上述回答仅重新输出为合法 JSON 对象，不要添加 Markdown 代码围栏或其他文字。"}]
    raise VLMError("JSON_INVALID", "模型返回无效 JSON", history)
