instances = {}


class Channel:
    def __init__(self, state):
        self.state = state
        self.stopped = False
        self.fail = False

    def start(self, emit):
        self.emit = emit

    def stop(self):
        self.stopped = True
        self.late = self.emit(dict(chat_id="room", external_id="late", content="迟到"))

    def health(self):
        if self.fail:
            raise RuntimeError()
        return dict(state="running", last_ok_at="2026-12-21T04:00:00+00:00", error_code=None)


def create(config, secret, state):
    channel = Channel(state)
    instances[config["account"]] = channel
    return channel


def probe(config, secret):
    return {"ok": True, "extra": secret}
