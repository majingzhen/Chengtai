import os
import subprocess
import time

from fastapi.testclient import TestClient

from chengtai.db import connect


def git(path, *args):
    # 临时仓库只使用测试自己的配置，避免继承开发机的 Git 目录、钩子或签名要求。
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(["git", "-C", str(path), *args], env=env, check=True, capture_output=True).stdout


def panel(app, base_url="http://127.0.0.1:8000", **kwargs):
    headers = dict(kwargs.pop("headers", {}))
    headers.setdefault("X-Chengtai-Token", app.state.token)
    return TestClient(app, base_url=base_url, headers=headers, **kwargs)


def wait_for(read):
    until = time.monotonic() + 5
    while time.monotonic() < until:
        result = read()
        if result:
            return result
        time.sleep(0.015)
    raise AssertionError("等待后台运行完成超时")


def triaged(path, message_id):
    def finished():
        with connect(path) as db:
            row = db.execute("""SELECT m.*, r.state FROM messages m JOIN runs r ON r.message_id=m.id
                                WHERE m.id=? AND r.state NOT IN ('queued', 'running')""", (message_id,)).fetchone()
            if row:
                return dict(row)
    return wait_for(finished)
