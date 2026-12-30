from dataclasses import dataclass


@dataclass(frozen=True)
class Failure:
    status: int
    message: str
    retryable: bool
    fix: dict[str, str] | None


_RETRY = {"label": "重试", "action": "retry"}
_REVIEW = {"label": "查看最新记录", "action": "show_latest"}
_MODELS = {"label": "检查模型设置", "action": "open_models"}
_BRIEF = {"label": "检查委托单", "action": "edit_brief"}

FAILURES = {
    "bad_token": Failure(
        401, "面板令牌已失效，请从启动窗口里的链接重新打开面板。", False,
        {"label": "从启动窗口重新打开", "action": "reopen_panel"},
    ),
    "agent_unconfigured": Failure(
        503, "所选本地 Agent 未启用或路径已失效，请在设置中重新识别并启用。", False,
        {"label": "打开本地 Agent 设置", "action": "open_agent"},
    ),
    "agent_unacknowledged": Failure(
        422, "启用本地 Agent 前，请先确认风险说明：它能读取本机文件、能联网，委托内容会发往它背后的厂商。", False,
        {"label": "确认风险说明", "action": "acknowledge_agent"},
    ),
    "agent_unavailable": Failure(
        503, "本地 Agent 连接失败，请检查命令行版本、登录和模型配置后重试。", True, _RETRY,
    ),
    "agent_login_required": Failure(
        503, "请先在所选 Agent 的命令行中登录，完成后重试。", True, _RETRY,
    ),
    "agent_workspace_unavailable": Failure(
        503, "Codex 的 Windows 沙箱服务不可用，请重启 Codex 或检查命令行安装后重试。", True, _RETRY,
    ),
    "agent_failed": Failure(
        503, "本地 Agent 运行失败，请查看过程记录后重试。", True, _RETRY,
    ),
    "budget_exceeded": Failure(
        503, "运行超出了预算，已有文件保留。请调高预算或改为手写。", True,
        {"label": "调高预算", "action": "edit_brief"},
    ),
    "tool_denied": Failure(
        503, "本地 Agent 请求了不允许的操作，请查看过程记录。", False,
        {"label": "查看过程记录", "action": "open_timeline"},
    ),
    "tool_failed": Failure(
        503, "本地 Agent 执行失败，请查看过程记录后重试。", True,
        {"label": "查看过程记录", "action": "open_timeline"},
    ),
    "bad_signature": Failure(
        401, "推送签名无效或时间戳已过期，请核对端点密钥与本机时间后重试。", False,
        {"label": "核对端点密钥", "action": "open_endpoint_secret"},
    ),
    "source_unauthorized": Failure(401, "来源授权失败，请核对账号、授权信息和读取权限。", False, None),
    "source_unavailable": Failure(503, "连接失败，请检查服务器地址与网络。", True, _RETRY),
    "source_rate_limited": Failure(429, "来源暂时达到请求上限，将在服务允许后自动恢复收取。", True, _RETRY),
    "source_failed": Failure(503, "来源运行失败，请查看来源说明并核对配置。", True, _RETRY),
    "endpoint_disabled": Failure(403, "来源已停用，请在消息来源中启用。", False, None),
    "run_active": Failure(409, "该任务已有运行，请查看运行进度。", False, _REVIEW),
    "interrupted": Failure(503, "运行已中断，请重新开始。", True, _RETRY),
    "invalid_brief": Failure(422, "请核对目标、关联消息、文本交付物和至少一条验收标准。", False, _BRIEF),
    "permission_unavailable": Failure(422, "请检查执行方式。涉及文件时请选择已启用的本地 Agent。", False, _BRIEF),
    "forbidden": Failure(
        403, "请从本机的澄台页面访问。", False,
        {"label": "打开本机面板", "action": "open_local_panel"},
    ),
    "protected": Failure(403, "此内容涉密，请改为手写。", False,
                         {"label": "查看涉密设置", "action": "open_sensitive"}),
    "not_found": Failure(
        404, "找不到这条记录，请返回列表并刷新。", False,
        {"label": "返回列表并刷新", "action": "refresh_list"},
    ),
    "method_not_allowed": Failure(405, "此接口不支持该请求方法。", False, None),
    "stale_version": Failure(409, "内容已在别处更新。请先保留编辑内容，再刷新核对。", False, _REVIEW),
    "identity_conflict": Failure(409, "该提交编号已经用于另一条消息，请核对内容后重新提交。", False, _REVIEW),
    "confirm_merge": Failure(
        409, "这条来信已有待办。确认后将收起原待办，关联到所选事项。", False,
        {"label": "确认合并并关联", "action": "confirm_merge"},
    ),
    "confirm_skip": Failure(
        409, "改判会同时跳过尚未处理的自动待办。改回「需要处理」可恢复。", False,
        {"label": "确认改判并跳过待办", "action": "confirm_skip"},
    ),
    "invalid_state": Failure(409, "当前状态无法执行此操作，请刷新后核对。", False, _REVIEW),
    "needs_verdict": Failure(409, "任务需要通过验收才能完成。请先确认交付物。", False, _REVIEW),
    "artifact_changed": Failure(409, "交付物已过期，请重看最新版本后再决定。", False, _REVIEW),
    "context_changed": Failure(
        409, "关联消息有更新，交付物依据的内容已经变化。请先查看新来信再决定。", False,
        {"label": "查看新来信", "action": "open_item_messages"},
    ),
    "brief_changed": Failure(409, "委托单已修改，请重看交付物。", False, _REVIEW),
    "effect_missed": Failure(503, "验收结果未保存，请重试。", True, _RETRY),
    "preferences_changed": Failure(
        409, "偏好文件已在别处更新。请复制你的修改，重新读取后合并。", False,
        {"label": "重新读取", "action": "reload_preferences"},
    ),
    "invalid_archive_target": Failure(422, "请在数据目录外指定一个尚未使用的 .zip 文件完整路径。", False, None),
    "archive_empty": Failure(422, "当前没有可归档的运行材料。", False, None),
    "invalid_input": Failure(
        422, "内容格式有误，请检查输入。", False,
        {"label": "检查输入", "action": "edit_input"},
    ),
    "external_unacknowledged": Failure(
        422, "保存外部端点前，请先确认内容将发送到的地址。", False,
        {"label": "核对地址", "action": "edit_input"},
    ),
    "model_unconfigured": Failure(503, "请先选择模型端点。", False, _MODELS),
    "model_unauthorized": Failure(503, "模型端点拒绝了请求，请检查密钥和访问权限。", False, _MODELS),
    "model_unavailable": Failure(503, "模型端点暂时不可用，请检查地址和模型名后重试。", True, _RETRY),
    "model_timeout": Failure(503, "等待模型响应超时，请重试。", True, _RETRY),
    "invalid_output": Failure(503, "模型返回的内容格式有误，请重试。", True, _RETRY),
    "invalid_preferences": Failure(
        422, "请检查偏好规则格式、重复项和 256 KiB 大小限制。", False,
        {"label": "检查偏好规则", "action": "edit_preferences"},
    ),
    "project_path_invalid": Failure(422, "找不到这个文件夹，请填写本机已有文件夹的完整路径。", False, None),
    "project_git_failed": Failure(503, "无法读取这个 Git 仓库，请确认已安装 Git，且当前账号有权访问该目录。", True, _RETRY),
    "input_unavailable": Failure(422, "输入文件缺失或内容已变化，请重新选择。", False, _BRIEF),
    "input_too_large": Failure(413, "单个上传文件最大为 20 MB。可改用本机文件路径。", False, _BRIEF),
    "project_changed": Failure(409, "项目归属或配置已变化，请重新核对委托单。", False, _BRIEF),
    "project_base_invalid": Failure(422, "找不到项目的本地基准提交，请检查仓库与默认分支。", False, _BRIEF),
    "patch_empty": Failure(422, "工作副本没有代码改动，请核对任务要求后重做。", False, _BRIEF),
    "branch_invalid": Failure(422, "请填写有效的本地 Git 分支名。", False, None),
    "branch_exists": Failure(409, "这个本地分支已经存在，请更换分支名再确认。", False, None),
    "project_exists": Failure(409, "这个文件夹已经登记过。", False, None),
    "project_in_use": Failure(409, "已有事项归到这个项目，不能移除。请改为停用。", False, None),
    "project_disabled": Failure(409, "这个项目已停用，请先在设置里启用。", False, None),
    "project_alias_invalid": Failure(422, "每个别名需要 2 到 32 个字。", False, None),
    "storage_busy": Failure(503, "本地数据库繁忙，请稍后重试。", True, _RETRY),
    "storage_unavailable": Failure(503, "本地存储暂时不可用，请检查数据目录后重试。", True, _RETRY),
    "preferences_unavailable": Failure(
        503, "无法读取或写入偏好文件，请检查权限、UTF-8 编码和 256 KiB 大小限制。", True, _RETRY,
    ),
}


def classify(code: str, *, line: int | None = None) -> dict:
    failure = FAILURES[code]
    message = failure.message
    detail = {}
    if line is not None:
        detail["line"] = line
        if line > 0:
            message = f"第 {line} 行有误。{message}"
    return {
        "code": code,
        "message": message,
        "retryable": failure.retryable,
        "fix": failure.fix.copy() if failure.fix is not None else None,
        "detail": detail,
    }
