import re

from .fetch import Receiver


def validate(config):
    username = config["username"].lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", username):
        raise ValueError("GitHub 用户名")
    repos = {}
    for entry in re.split(r"[,\r\n]+", config["repos"]):
        repo = entry.strip().lower()
        if not repo:
            continue
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}/[a-z0-9_.-]{1,100}", repo)
                or repo.split("/")[1] in (".", "..")):
            raise ValueError("仓库列表")
        repos[repo] = None
    if not repos:
        raise ValueError("仓库列表")
    result = {**config, "username": username, "repos": "\n".join(repos)}
    if config["scope"] == "label":
        label = config.get("label", "").strip()
        if not label:
            raise ValueError("标签")
        result["label"] = label
    return result


def create(config, secret, state):
    return Receiver(validate(config), secret, state)


def probe(config, secret):
    return create(config, secret, None).check()
