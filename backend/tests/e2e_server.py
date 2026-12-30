import imaplib
import json
import os
import sys
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import uvicorn

from chengtai.app import create_app
from fake_imap import FakeConnection
from test_mail_parse import sample
from run_helpers import wait_for
from test_executor import answer
from test_models import TestModel, reply


def scripted_model() -> TestModel:
    model = TestModel()

    def probe():
        payload = model.calls[-1][4]
        if payload["model"] == "summary":
            model.responses.append(probe)
            raw = payload["messages"][-1]["content"].removeprefix("<messages>").removesuffix("</messages>")
            data = json.loads(raw)
            thread = data[0] if isinstance(data, list) else data
            reference = dict(thread=thread["thread"], message_ids=[m["id"] for m in thread["messages"]], quote="周五回复")
            if isinstance(data, list):
                summary = dict(entries=[dict(reference, headline="确认排期并回复", ask="回复日期", needs_you=True, due_text="周五")])
            else:
                summary = dict(body="收到排期要求", open_points=[dict(reference, text="待确认周五安排")])
            return 200, reply(json.dumps(summary))
        if payload["tools"][0]["function"]["name"] != "probe":
            raise AssertionError("首个请求应为连通测试")
        native = payload["model"] == "native"
        for body in ("上线清单已核对。", "上线清单已核对，回滚项齐全。"):
            artifact = {"kind": "text", "name": "回复草稿", "body": body}
            model.responses.append(answer(native, artifacts=[artifact], open_questions=[]))
        if native:
            return 200, reply(tool_calls=[{
                "type": "function", "id": "p1", "function": {"name": "probe", "arguments": "{}"},
            }])
        return 200, reply("OK")

    model.responses.append(probe)
    return model


def serve(directory: Path) -> None:
    os.environ.pop("CHENGTAI_LOCAL_MODEL", None)
    model = scripted_model()
    fake = FakeConnection()
    fake.messages[3] = sample("subscription")
    app = create_app(directory / "e2e.db")
    config = uvicorn.Config(app, host="127.0.0.1", port=0,
                            proxy_headers=False, access_log=False, log_level="warning")
    server = uvicorn.Server(config)
    with (patch.object(imaplib, "IMAP4_SSL", fake.connect),
          patch.object(HTTPConnection, "request", autospec=True, side_effect=model.request),
          patch.object(HTTPConnection, "getresponse", side_effect=model.respond),
          patch.object(HTTPConnection, "connect", side_effect=AssertionError("禁止连接真实模型"))):
        worker = Thread(target=server.run)
        worker.start()
        try:
            wait_for(lambda: server.started)
            port = server.servers[0].sockets[0].getsockname()[1]
            print(f"http://127.0.0.1:{port}#k={app.state.token}", flush=True)
            sys.stdin.read()
        finally:
            server.should_exit = True
            worker.join()
    print(len(model.calls))


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
