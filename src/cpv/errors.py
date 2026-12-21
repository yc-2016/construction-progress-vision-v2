"""Stable application and provider error codes."""

from __future__ import annotations

import re
from typing import Any

ERROR_INFO = {
    "UNSUPPORTED_VISION": {"message": "当前模型或接口不支持图像输入", "action": "更换支持视觉的模型或检查接口配置"},
    "IMAGE_TOO_LARGE": {"message": "图片或请求负载超过限制", "action": "降低图片尺寸/质量或减少图片数量"},
    "RATE_LIMIT": {"message": "模型接口请求过于频繁", "action": "稍后重试或配置备用模型"},
    "TIMEOUT": {"message": "模型接口请求超时", "action": "检查网络并适当增加超时时间"},
    "SERVER_5XX": {"message": "模型服务暂时不可用", "action": "稍后重试或切换备用模型"},
    "JSON_INVALID": {"message": "模型返回的 JSON 无效", "action": "重试请求并检查模型输出格式"},
    "AUTH": {"message": "模型接口认证失败或未配置密钥", "action": "检查对应 provider 的 API key"},
    "BAD_REQUEST": {"message": "模型接口拒绝了请求参数", "action": "检查模型、接口地址和请求格式"},
    "UNKNOWN": {"message": "模型调用失败", "action": "查看结构化日志并重试"},
    "CANCELLED": {"message": "任务已取消", "action": "如需继续请重新提交任务"},
    "SOURCE_MISSING": {"message": "输入源文件不存在或不可读取", "action": "检查文件路径和访问权限"},
    "ALIGNMENT_FAILED": {"message": "两期照片无法可靠配准", "action": "检查固定参照物、拍摄角度和照片质量"},
    "CONFIG_INVALID": {"message": "配置无效", "action": "修正配置变量后重试"},
    "INTERNAL": {"message": "服务内部错误", "action": "查看日志并联系维护人员"},
}
ERROR_CODES = set(ERROR_INFO)


def _safe_detail(detail: Any) -> str | None:
    if detail is None:
        return None
    text = str(detail)
    text = re.sub(r"(?i)(api[_-]?key|token|secret)(\s*[=:]\s*)\S+", r"\1\2[REDACTED]", text)
    return text[:1000]


def error_payload(code: str, detail: Any = None) -> dict[str, str]:
    code = code if code in ERROR_INFO else "UNKNOWN"
    payload = {"error_code": code, **ERROR_INFO[code]}
    safe = _safe_detail(detail)
    if safe:
        payload["detail"] = safe
    return payload


class AppError(RuntimeError):
    def __init__(self, code: str, detail: str | None = None):
        self.code = code if code in ERROR_INFO else "UNKNOWN"
        self.detail = detail
        payload = error_payload(self.code, detail)
        self.message = payload["message"]
        self.action = payload["action"]
        super().__init__(f"{self.code}: {self.message}" + (f"；{detail}" if detail else ""))


class JobCancelled(AppError):
    def __init__(self, detail: str = "任务已取消"):
        super().__init__("CANCELLED", detail)


class VLMError(AppError):
    def __init__(self, code: str, message: str, attempts: list[dict[str, Any]] | None = None):
        self.attempts = list(attempts or [])
        super().__init__(code, message)
        self.message = message
        chain = "; ".join(f"{row.get('model')}[{row.get('option')}]:{row.get('error_code')}" for row in self.attempts)
        RuntimeError.__init__(self, f"{self.code}: {message}" + (f"；尝试链：{chain}" if chain else ""))
