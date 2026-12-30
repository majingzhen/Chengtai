from .fetch import Receiver


def create(config, secret, state):
    return Receiver(config, secret, state)


def probe(config, secret):
    return Receiver(config, secret, None).check()
