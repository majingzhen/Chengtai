"""本机推送来源：消息由脚本验签后经 HTTP 提交，插件本身不建立连接。"""


class Channel:
    def start(self, emit):
        self.emit = emit

    def stop(self):
        pass

    def health(self):
        return {"state": "running", "last_ok_at": None, "error_code": None}


def create(config, secret, state):
    return Channel()


def probe(config, secret):
    return {"ok": True}
