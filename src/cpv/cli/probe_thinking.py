"""探测网关支持哪种关闭思考模式的参数。每次请求 max_tokens=150。"""

from __future__ import annotations

import os
import sys
import time

if not __package__:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from cpv.vlm.report import load_env
    from cpv.vlm.client import create_client, provider_config
else:
    from ..vlm.report import load_env
    from ..vlm.client import create_client, provider_config


def main(argv=None) -> None:
    load_env()
    config = provider_config()
    client = create_client(config)
    model = config.model

    msg = [{"role": "user", "content": "用一句话说明为什么混凝土浇筑后需要养护。"}]
    variants = [
        ("baseline", {}),
        ("thinking:disabled", {"extra_body": {"thinking": {"type": "disabled"}}}),
        ("enable_thinking", {"extra_body": {"enable_thinking": False}}),
        ("reasoning_effort", {"reasoning_effort": "none"}),
        ("effort_minimal", {"reasoning_effort": "minimal"}),
    ]
    print(f"model={model}  base={config.base_url}\n")
    for name, extra in variants:
        started = time.time()
        try:
            response = client.chat.completions.create(model=model, messages=msg, max_tokens=150, **extra)
            usage, message = response.usage, response.choices[0].message
            thinking = getattr(message, "reasoning_content", None)
            print(f"{name:18s} OK   {time.time()-started:5.1f}s  in={usage.prompt_tokens:4d} out={usage.completion_tokens:4d} "
                  f"thinking={'有(' + str(len(thinking)) + '字符)' if thinking else '无'}")
            print(f"{'':18s}     内容: {(message.content or '')[:60]}")
        except Exception as error:
            body = getattr(getattr(error, "response", None), "text", "")
            print(f"{name:18s} 失败 {type(error).__name__}: {str(error)[:90]}")
            if body:
                print(f"{'':18s}     {body[:200]}")


if __name__ == "__main__":
    main()
