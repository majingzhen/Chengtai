"""澄台本机推送示例脚本：只用 Python 标准库，生成签名并把一条文本投递到推送端点。

用法（PowerShell）：
  python ./scripts/push_example.py `
    --base http://127.0.0.1:8000 --endpoint <端点编号> --secret <创建时显示的密钥> `
    --chat-id scripts --external-id demo-1 --sender 脚本 --chat-name 本机推送演示 `
    --content "请确认新版上线清单，周五回复。"
"""

import argparse
import hashlib
import hmac
import json
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def sign(secret: str, timestamp: str, body: bytes) -> str:
    key = secret.encode("utf-8")
    message = timestamp.encode("ascii") + b"." + body
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="向澄台本机推送端点投递一条消息")
    parser.add_argument("--base", default="http://127.0.0.1:8000", help="澄台地址")
    parser.add_argument("--endpoint", required=True, help="推送端点编号")
    parser.add_argument("--secret", required=True, help="创建端点时显示的推送密钥")
    parser.add_argument("--chat-id", required=True, help="会话标识")
    parser.add_argument("--external-id", required=True, help="消息编号，重试沿用同一编号")
    parser.add_argument("--content", required=True, help="消息正文")
    parser.add_argument("--sender", default=None, help="发送者显示名")
    parser.add_argument("--chat-name", default=None, help="会话显示名")
    parser.add_argument("--sensitive", action="store_true", help="标为涉密")
    args = parser.parse_args()

    payload = {
        "chat_id": args.chat_id,
        "external_id": args.external_id,
        "content": args.content,
        "sensitive": args.sensitive,
    }
    if args.sender:
        payload["sender"] = args.sender
    if args.chat_name:
        payload["chat_name"] = args.chat_name
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    request = Request(
        args.base.rstrip("/") + "/api/inbound/push/" + args.endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Chengtai-Timestamp": timestamp,
            "X-Chengtai-Signature": sign(args.secret, timestamp, body),
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            print(response.status)
            print(response.read().decode("utf-8"))
            return 0
    except HTTPError as error:
        print(error.code)
        print(error.read().decode("utf-8"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
