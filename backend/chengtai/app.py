import hmac
import mimetypes
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictStr, model_validator
from starlette.exceptions import HTTPException

from chengtai import (FROZEN, agent_cli, briefs, code_tasks, db, digest, executor, failures, inbound, items, learned,
                      local_agent, models, notifications, operations, project_patch, projects, queries, review,
                      runs, settings, storage, triage)
from chengtai import attachments as attachment_store
from chengtai.db import connect, default_path, initialize
from chengtai.inbox import IdentityConflict, mark_read
from chengtai.plugins.manual import submit
from chengtai.plugins.registry import Registry, SourceError

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND_DIST = (BACKEND if FROZEN else BACKEND.parent) / "frontend" / "dist"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ManualSubmission(Input):
    submission_id: UUID
    content: StrictStr
    sensitive: StrictBool = False
    sender: StrictStr | None = None
    chat_name: StrictStr | None = None


class NewItem(Input):
    id: UUID
    kind: Literal["todo", "task"]
    title: StrictStr
    note: StrictStr | None = None
    due_at: StrictStr | None = None
    sensitive: StrictBool = False
    priority: Literal["high", "medium", "low"] = "medium"


class LearningChoice(Input):
    learn: Literal["once", "always", "policy"] = "once"
    policy: Literal["collect_only", "sensitive"] | None = None


class ClassificationChoice(LearningChoice):
    term: StrictStr = ""
    scope: Literal["source", "account", "chat"] = "chat"
    confirm_exact: StrictBool = False


class ItemAction(ClassificationChoice):
    version: int = Field(strict=True, ge=1)
    action: Literal["edit", "start", "complete", "skip", "promote", "wait", "stop_waiting", "cancel", "reopen",
                    "set_project"]
    project_id: StrictStr | None = None
    remember: Literal["sender", "domain"] | None = None
    waiting_who: StrictStr | None = None
    waiting_who_id: StrictStr | None = None
    waiting_what: StrictStr | None = None
    title: StrictStr | None = None
    note: StrictStr | None = None
    due_at: StrictStr | None = None
    sensitive: StrictBool | None = None
    priority: Literal["high", "medium", "low"] | None = None


class MessageLink(Input):
    version: int = Field(strict=True, ge=1)
    message_id: StrictStr
    confirm_merge: StrictBool = False


class MarkRead(Input):
    pass


class Classification(ClassificationChoice):
    version: int = Field(strict=True, ge=1)
    category: Literal["action", "wait", "info"] | None = None
    material: StrictBool | None = None
    confirm_skip: StrictBool = False
    as_todo: StrictBool = False
    as_task: StrictBool = False


class StartRun(Input):
    version: int = Field(strict=True, ge=1)
    brief_version: int = Field(strict=True, ge=1)


class CheckpointAnswer(Input):
    answer: StrictStr = Field(min_length=1)


class Artifact(Input):
    version: int = Field(strict=True, ge=1)
    name: StrictStr
    body: StrictStr
    learn: Literal["once", "always"] = "once"


class ManualVerdict(Input):
    action: Literal["manual"]
    artifact_id: UUID
    closed: StrictBool


class AgentEdit(Input):
    path: StrictStr | None = None
    enabled: StrictBool
    acknowledge_risk: StrictBool = False
    version: int = Field(strict=True, ge=1)


class ReviewArtifact(Input):
    artifact_id: UUID
    version: int = Field(strict=True, ge=1)
    sha256: StrictStr
    body: StrictStr | None = None


class AgentVerdict(LearningChoice):
    artifacts: list[ReviewArtifact] | None = None
    branch: StrictStr | None = None
    action: Literal["accept", "accept_with_edits", "reject"]
    run_id: UUID
    artifact_id: UUID
    closed: StrictBool
    checklist: list[StrictStr]
    body: StrictStr | None = None
    reason: StrictStr | None = None
    acknowledged_context: int | None = Field(default=None, strict=True, ge=0)


class Proposal(Input):
    kind: Literal["verdict.decide"]
    target_kind: Literal["item"]
    target_id: UUID
    params: ManualVerdict | AgentVerdict


class AcceptSuggestion(Input):
    kind: Literal["todo", "task"]
    title: StrictStr
    due_at: StrictStr | None = None


class Conversation(Input):
    source: StrictStr
    account_id: StrictStr
    chat_id: StrictStr


class DigestInput(Input):
    day: date | None = None


class SearchInput(Input):
    query: StrictStr
    cursor: StrictStr | None = None
    limit: int = Field(default=30, ge=1, le=100)


class BackupInput(Input):
    target: StrictStr


class ProjectPath(Input):
    path: StrictStr


class ProjectEdit(Input):
    version: int = Field(strict=True, ge=1)
    name: StrictStr
    aliases: list[StrictStr]
    default_branch: StrictStr | None = None
    setup_command: StrictStr | None = None
    test_command: StrictStr | None = None
    enabled: StrictBool
    primary: StrictBool = False


class SettingsEdit(Input):
    @model_validator(mode="before")
    @classmethod
    def interval_key(cls, data):
        if isinstance(data, dict) and "digest.min_interval_minutes" in data:
            data = data.copy()
            data["digest_interval"] = data.pop("digest.min_interval_minutes")
        return data

    version: int = Field(strict=True, ge=1)
    policies: dict[StrictStr, Literal["collect_only", "sensitive"]] | None = None
    default_budget: dict | None = None
    sensitive_keywords: list[StrictStr] | None = None
    triage_endpoint_id: UUID | None = None
    summary_endpoint_id: UUID | None = None
    digest_interval: int | None = Field(default=None, strict=True, ge=1)
    delegate_endpoint_id: UUID | None = None


class SourceInput(Input):
    secret: SecretStr | None = None

    def values(self):
        data = self.model_dump(exclude_unset=True)
        if self.secret is not None:
            data["secret"] = self.secret.get_secret_value()
        return data


class NewSource(SourceInput):
    plugin: StrictStr
    account_id: StrictStr
    config: dict


class SourceEdit(SourceInput):
    version: int = Field(strict=True, ge=1)
    enabled: StrictBool | None = None
    config: dict | None = None


class SourceProbe(SourceInput):
    id: StrictStr | None = None
    plugin: StrictStr | None = None
    account_id: StrictStr | None = None
    config: dict | None = None


class NewEndpoint(Input):
    name: StrictStr
    base_url: StrictStr
    model: StrictStr
    api_key: SecretStr | None = None
    acknowledge_external: StrictBool = False


class EndpointEdit(NewEndpoint):
    version: int = Field(strict=True, ge=1)


class HypothesisAction(Input):
    action: Literal["discard", "promote"]
    key: StrictStr
    revision: StrictStr


class PreferenceEdit(Input):
    revision: StrictStr
    content: StrictStr


def _error(code: str, *, line: int | None = None) -> JSONResponse:
    return JSONResponse(failures.classify(code, line=line), status_code=failures.FAILURES[code].status)


def _local_origin(request: Request) -> bool:
    host = request.headers.get("host", "").lower()
    hostname, separator, port = host.partition(":")
    if hostname not in {"127.0.0.1", "localhost"}:
        return False
    if separator and not (port.isdecimal() and len(port) <= 5 and 0 < int(port) <= 65535):
        return False
    origins = request.headers.getlist("origin")
    return not origins or origins == [f"{request.scope['scheme']}://{host}"]


PUSH_PREFIX = "/api/inbound/push/"


def create_app(db_path: Path | None = None, model: models.Suggester | None = None, *,
               delegate: runs.Delegate = executor.run_once, token: str | None = None) -> FastAPI:
    if db_path is None:
        db_path = default_path()
    panel_token = token or secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        initialize(db_path)
        # 常驻连接让 WAL 文件在应用运行期间保持存在，避免最后一个连接关闭时删除 WAL 与其他连接竞争。
        anchor = sqlite3.connect(db_path, timeout=5, isolation_level=None)
        try:
            operations.recover(db_path)
            workers = runs.Workers(db_path, model, delegate)
            app.state.workers = workers
            workers.start()
            def notify():
                workers.signals["triage"].set()
                app.state.summary.signal.set()

            app.state.sources = Registry(db_path, model, notify)
            app.state.summary = digest.Worker(db_path, app.state.sources.specs)
            app.state.summary.start()
            try:
                app.state.sources.start()
                try:
                    yield
                finally:
                    app.state.sources.close()
            finally:
                app.state.summary.close()
                workers.close()
        finally:
            anchor.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, version="0.2.0", redirect_slashes=False)
    # 服务端只在内存保存面板令牌，桌面窗口或命令行通过本次启动链接接收它。
    app.state.token = panel_token

    @app.middleware("http")
    async def check_request(request: Request, call_next):
        url = request.url.path
        if url.startswith(PUSH_PREFIX):
            # 推送路径不走面板令牌和 Origin，由推送端点自行验签。
            try:
                return await call_next(request)
            except Exception:
                return _error("storage_unavailable")
        if not _local_origin(request):
            return _error("bad_token")
        if url.startswith("/api/"):
            supplied = request.headers.get("x-chengtai-token")
            if not supplied or not hmac.compare_digest(supplied, panel_token):
                return _error("bad_token")
        bodyless = ((url.startswith("/api/operations/") and url.endswith(("/confirm", "/cancel")))
                    or (url.startswith("/api/settings/models/") and url.endswith("/test"))
                    or (url.startswith("/api/settings/agents/") and url.endswith("/test"))
                    or (url.startswith("/api/runs/") and url.endswith(("/cancel", "/resume"))))
        if (request.method == "POST" and bodyless) or request.method == "DELETE":
            if await request.body():
                return _error("invalid_input")
        elif request.method == "POST" and url.startswith("/api/items/") and url.endswith("/inputs"):
            if request.headers.get("content-type") != "application/octet-stream":
                return _error("invalid_input")
        elif request.method in ("POST", "PUT"):
            media_type = request.headers.get("content-type", "").partition(";")[0]
            if media_type.strip().lower() != "application/json":
                return _error("invalid_input")
        try:
            return await call_next(request)
        except Exception:
            # 在中间件截住未登记的异常，避免服务器把原始异常文本写入日志。
            return _error("storage_unavailable")

    @app.exception_handler(inbound.Rejected)
    async def inbound_error(request: Request, exc: inbound.Rejected):
        return _error(exc.code)

    @app.exception_handler(SourceError)
    async def source_error(request: Request, exc: SourceError):
        return JSONResponse(exc.failure, status_code=failures.FAILURES[exc.failure["code"]].status)

    @app.exception_handler(IdentityConflict)
    async def conflict(request: Request, exc: IdentityConflict):
        return _error("identity_conflict")

    @app.exception_handler(items.ChangeConflict)
    async def change_conflict(request: Request, exc: items.ChangeConflict):
        code = str(exc)
        if code not in failures.FAILURES or failures.FAILURES[code].status != 409:
            return _error("storage_unavailable")
        return _error(code)

    @app.exception_handler(settings.VersionConflict)
    async def settings_conflict(request: Request, exc: settings.VersionConflict):
        return _error("stale_version")

    @app.exception_handler(models.ModelError)
    @app.exception_handler(briefs.BriefError)
    @app.exception_handler(projects.ProjectError)
    @app.exception_handler(project_patch.PatchError)
    async def model_error(request: Request, exc: models.ModelError | briefs.BriefError | projects.ProjectError | project_patch.PatchError):
        return _error(exc.code)

    @app.exception_handler(settings.AgentError)
    async def agent_error(request: Request, exc: settings.AgentError):
        return _error(exc.code)

    @app.exception_handler(learned.PreferenceConflict)
    async def file_conflict(request: Request, exc: learned.PreferenceConflict):
        return _error("preferences_changed")

    @app.exception_handler(learned.InvalidPreferences)
    async def invalid_preferences(request: Request, exc: learned.InvalidPreferences):
        return _error("invalid_preferences", line=exc.line)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid_input(request: Request, exc: Exception):
        return _error("invalid_input")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if exc.status_code >= 500:
            return _error("storage_unavailable")
        if exc.status_code == 404:
            return _error("not_found")
        if exc.status_code == 405:
            return _error("method_not_allowed")
        return _error("invalid_input")

    @app.exception_handler(LookupError)
    async def lookup_error(request: Request, exc: LookupError):
        # 事项操作以 LookupError 表示记录不存在，KeyError 和 IndexError 属于内部异常。
        if type(exc) is LookupError:
            return _error("not_found")
        return _error("storage_unavailable")

    @app.exception_handler(sqlite3.DatabaseError)
    async def storage_error(request: Request, exc: sqlite3.DatabaseError):
        primary_code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return _error("storage_busy")
        return _error("storage_unavailable")

    @app.post("/api/inbound/push/{endpoint_id}", status_code=201)
    async def push_inbound(endpoint_id: str, request: Request, response: Response):
        receipt = inbound.take(
            db_path, endpoint_id, request.headers.get("x-chengtai-timestamp"),
            request.headers.get("x-chengtai-signature"), await request.body(), model=model,
        )
        app.state.workers.signals["triage"].set()
        app.state.summary.signal.set()
        if receipt["replayed"]:
            response.status_code = 200
        return receipt

    @app.post("/api/messages/manual", status_code=201)
    def submit_manual(data: ManualSubmission, response: Response):
        receipt = submit(db_path, model=model, **data.model_dump())
        app.state.workers.signals["triage"].set()
        app.state.summary.signal.set()
        if receipt["replayed"]:
            response.status_code = 200
        return receipt

    @app.get("/api/messages")
    def list_messages(
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
        source: str | None = None,
        account_id: str | None = None,
        chat_id: str | None = None,
        digest_filter: Literal["bulk", "omitted", "discarded", "originals", "sensitive", "aside", "other"] | None = None,
        category: Literal["pending", "action", "wait", "info"] | None = None,
        sensitive: bool | None = None,
        unread: bool | None = None,
        project: str | None = None,
    ):
        return queries.inbox(
            db_path, limit=limit, cursor=cursor, source=source,
            account_id=account_id, chat_id=chat_id, digest_filter=digest_filter,
            category=category, sensitive=sensitive, unread=unread, project=project,
        )

    @app.get("/api/messages/{message_id}")
    def get_message(message_id: str):
        message = queries.message_detail(db_path, message_id)
        if message is None:
            return _error("not_found")
        return message

    @app.get("/api/attachments/{attachment_id}")
    def download_attachment(attachment_id: str):
        with connect(db_path) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT filename, content_type, sha256 FROM message_attachments WHERE id=?",
                (attachment_id,),
            ).fetchone()
        if row is None:
            raise LookupError()
        path = attachment_store.file_path(db_path, row["sha256"])
        if not path.is_file():
            raise LookupError()
        return FileResponse(
            path, media_type=row["content_type"], filename=row["filename"],
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=31536000, immutable"},
        )

    @app.put("/api/messages/{message_id}/read")
    def read_message(message_id: str, data: MarkRead):
        return mark_read(db_path, message_id)

    @app.post("/api/messages/{message_id}/classify")
    def classify_message(message_id: str, data: Classification):
        return items.reclassify(db_path, message_id, **data.model_dump())

    @app.post("/api/items", status_code=201)
    def create_item(data: NewItem, response: Response):
        receipt, replayed = items.create(db_path, str(data.id), **data.model_dump(exclude={"id"}))
        if replayed:
            response.status_code = 200
        return receipt

    @app.get("/api/items")
    def list_items(
        limit: int = Query(default=30, ge=1, le=100),
        cursor: str | None = None,
        status: Literal["pending", "in_progress", "review", "rejected", "done", "skipped", "cancelled", "history", "open"] | None = None,
        kind: Literal["todo", "task"] | None = None,
        waiting: bool | None = None,
        priority: Literal["high", "medium", "low"] | None = None,
        due: Literal["overdue", "today", "week", "none"] | None = None,
        sort: Literal["created", "updated", "due", "priority"] = "created",
        project: str | None = None,
    ):
        return queries.items(db_path, limit=limit, cursor=cursor, status=status, kind=kind, waiting=waiting,
                             priority=priority, due=due, sort=sort, project=project)

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str):
        return queries.item_detail(db_path, item_id)

    @app.post("/api/items/{item_id}/actions")
    def act_on_item(item_id: str, data: ItemAction):
        if data.action == "cancel":
            extra = set(data.model_fields_set) - {"version", "action"}
            if extra:
                raise ValueError("invalid_action")
            result, summarize = items.cancel(db_path, item_id, version=data.version)
            for run_id in summarize:
                local_agent.finish_cancelled(db_path, run_id)
            return result
        return items.act(db_path, item_id, **data.model_dump(exclude_unset=True))

    @app.post("/api/items/{item_id}/messages")
    def link_message(item_id: str, data: MessageLink):
        return items.link(db_path, item_id, **data.model_dump())

    @app.delete("/api/items/{item_id}/messages/{message_id}")
    def unlink_message(item_id: str, message_id: str, version: int = Query(ge=1)):
        return items.unlink(db_path, item_id, message_id, version)

    @app.post("/api/items/{item_id}/inputs", status_code=201)
    async def upload_input(item_id: str, filename: str, request: Request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > attachment_store.MAX_FILE_BYTES:
                raise briefs.BriefError("input_too_large")
            data.extend(chunk)
        entry, = attachment_store.normalize([{"filename": filename, "data": data}])
        with connect(db_path) as db:
            db.execute("BEGIN")
            item = db.execute("SELECT kind, sensitive, status FROM items WHERE id=?", (item_id,)).fetchone()
            if not item:
                raise LookupError()
            if item["kind"] != "task" or item["status"] in ("done", "cancelled", "skipped"):
                raise items.ChangeConflict("invalid_state")
            if item["sensitive"] or triage.protected_fields(
                settings.get(db)["sensitive_keywords"], [entry["filename"], attachment_store.text_for_check(entry["data"])],
            ):
                raise briefs.BriefError("protected")
        attachment_store.save_files(db_path, [entry], item_id=item_id)
        return {"kind": "upload", "filename": entry["filename"], "sha256": entry["sha256"]}

    @app.put("/api/items/{item_id}/brief")
    def save_brief(item_id: str, data: dict):
        return briefs.put(db_path, item_id, data)

    @app.post("/api/items/{item_id}/runs", status_code=202)
    def start_run(item_id: str, data: StartRun):
        result = runs.enqueue(db_path, item_id, **data.model_dump())
        app.state.workers.signals["delegate"].set()
        return result

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        with connect(db_path) as db:
            db.execute("BEGIN")
            return runs.get(db, run_id)

    @app.get("/api/runs/{run_id}/events")
    def list_events(run_id: str, after_seq: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=100)):
        return runs.events(db_path, run_id, after_seq, limit)

    @app.get("/api/runs/{run_id}/events/{seq}")
    def get_event(run_id: str, seq: int):
        return runs.event(db_path, run_id, seq)

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str):
        result, summarize = runs.cancel(db_path, run_id)
        if summarize:
            local_agent.finish_cancelled(db_path, run_id)
        return result

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str):
        result = runs.resume(db_path, run_id)
        app.state.workers.signals["delegate"].set()
        return result

    @app.post("/api/runs/{run_id}/checkpoints/{seq}")
    def answer_checkpoint(run_id: str, seq: int, data: CheckpointAnswer):
        if not data.answer.strip():
            raise briefs.BriefError("invalid_input")
        result, recorded = runs.answer_checkpoint(db_path, run_id, seq, data.answer)
        if not recorded:
            app.state.workers.signals["delegate"].set()
        return result

    @app.get("/api/runs/{run_id}/patch")
    def run_patch(run_id: str):
        return {"files": code_tasks.preview(db_path, run_id)}

    @app.get("/api/runs/{run_id}/files/{path:path}")
    def get_run_file(run_id: str, path: str):
        target = runs.file_path(db_path, run_id, path)
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return FileResponse(target, media_type=media_type, filename=target.name,
                            content_disposition_type="inline")

    @app.post("/api/items/{item_id}/artifacts", status_code=201)
    def save_artifact(item_id: str, data: Artifact, response: Response):
        result = review.save_artifact(db_path, item_id, **data.model_dump())
        if not result.pop("created"):
            response.status_code = 200
        return result

    @app.get("/api/review")
    def review_queue(cursor: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=100)):
        return queries.review_queue(db_path, cursor, limit)

    @app.post("/api/operations", status_code=201)
    def propose(data: Proposal):
        return operations.propose(db_path, **data.model_dump(mode="json"))

    @app.get("/api/operations/{operation_id}")
    def get_operation(operation_id: str):
        return operations.get(db_path, operation_id)

    @app.post("/api/operations/{operation_id}/confirm")
    def confirm(operation_id: str):
        return operations.confirm(db_path, operation_id)

    @app.post("/api/operations/{operation_id}/cancel")
    def cancel(operation_id: str):
        return operations.cancel(db_path, operation_id)

    @app.get("/api/suggestions")
    def suggestions(status: Literal["open", "accepted", "dismissed", "superseded"] = "open",
                    cursor: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=100)):
        return queries.suggestions(db_path, status, cursor, limit)

    @app.post("/api/suggestions/{suggestion_id}/accept")
    def accept_suggestion(suggestion_id: str, data: AcceptSuggestion):
        return digest.decide(db_path, suggestion_id, accept=True, **data.model_dump())

    @app.post("/api/suggestions/{suggestion_id}/dismiss")
    def dismiss_suggestion(suggestion_id: str, data: ClassificationChoice):
        return digest.decide(db_path, suggestion_id, accept=False, **data.model_dump())

    @app.get("/api/threads/summary")
    def read_summary(source: str, account_id: str, chat_id: str):
        return digest.summary(db_path, (source, account_id, chat_id))

    @app.post("/api/threads/summary", status_code=202)
    def generate_summary(data: Conversation):
        result = digest.summary(db_path, (data.source, data.account_id, data.chat_id), generate=True)
        app.state.summary.signal.set()
        return result

    @app.get("/api/digest")
    def read_digest(day: date | None = None):
        return digest.read(db_path, day or date.today())

    @app.post("/api/digest", status_code=202)
    def generate_digest(data: DigestInput = DigestInput()):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            task = digest.enqueue(db, data.day or date.today())
        app.state.summary.signal.set()
        return task

    @app.get("/api/today")
    def get_today(tz: int | None = Query(default=None, ge=-720, le=840)):
        return queries.today(db_path, tz=tz)

    @app.post("/api/search")
    def search(data: SearchInput):
        return queries.search(db_path, data.query, cursor=data.cursor, limit=data.limit)

    @app.get("/api/storage")
    def storage_summary():
        return storage.summary(db_path)

    @app.post("/api/storage/archive", status_code=201)
    def archive_runs(data: BackupInput):
        try:
            return storage.archive(db_path, Path(data.target.strip()))
        except ValueError as exc:
            code = "archive_empty" if str(exc) == "archive_empty" else "invalid_archive_target"
            return _error(code)
        except OSError:
            return _error("storage_unavailable")

    @app.post("/api/backup", status_code=201)
    def create_backup(data: BackupInput):
        target = data.target.strip()
        if not target or "\x00" in target:
            raise ValueError("invalid_input")
        try:
            return db.backup(db_path, Path(target))
        except (ValueError, FileExistsError):
            return _error("invalid_input")

    @app.get("/api/settings")
    def get_settings():
        with connect(db_path) as db:
            return settings.get(db)

    @app.put("/api/settings")
    def update_settings(edit: SettingsEdit):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            changes = edit.model_dump(mode="json", exclude_unset=True)
            if "digest_interval" in changes:
                changes["digest.min_interval_minutes"] = changes.pop("digest_interval")
            return settings.put(db, **changes)

    @app.get("/api/settings/sources")
    def list_sources():
        return app.state.sources.list()

    @app.post("/api/settings/sources", status_code=201)
    def add_source(data: NewSource):
        return app.state.sources.save(**data.values())

    @app.put("/api/settings/sources/{source_id}")
    def update_source(source_id: str, data: SourceEdit):
        return app.state.sources.save(source_id, **data.values())

    @app.post("/api/settings/sources/test")
    def test_source(data: SourceProbe):
        return app.state.sources.probe(**data.values())

    @app.get("/api/notifications")
    def pending_notifications():
        return notifications.pending(db_path)

    @app.get("/api/projects/summary")
    def project_summary():
        return projects.summary(db_path)

    @app.get("/api/settings/projects")
    def list_projects():
        return {"projects": projects.list_projects(db_path)}

    @app.post("/api/settings/projects", status_code=201)
    def add_project(data: ProjectPath):
        return projects.add(db_path, data.path)

    @app.post("/api/settings/projects/scan")
    def scan_projects(data: ProjectPath):
        return projects.scan(db_path, data.path)

    @app.put("/api/settings/projects/{project_id}")
    def update_project(project_id: str, data: ProjectEdit):
        return projects.update(db_path, project_id, **data.model_dump())

    @app.delete("/api/settings/projects/{project_id}")
    def remove_project(project_id: str):
        return projects.remove(db_path, project_id)

    @app.delete("/api/settings/projects/bindings/{binding_id}")
    def remove_binding(binding_id: str):
        return projects.remove_binding(db_path, binding_id)

    @app.get("/api/settings/models")
    def list_models(limit: int = Query(default=30, ge=1, le=100), cursor: int = Query(default=0, ge=0)):
        with connect(db_path) as db:
            return models.endpoints(db, limit, cursor)

    @app.post("/api/settings/models", status_code=201)
    def create_model(data: NewEndpoint):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            return models.save(db, **data.model_dump())

    @app.put("/api/settings/models/{endpoint_id}")
    def update_model(endpoint_id: str, data: EndpointEdit):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            return models.save(db, endpoint_id=endpoint_id, **data.model_dump())

    @app.delete("/api/settings/models/{endpoint_id}")
    def delete_model(endpoint_id: str, version: int | None = Query(default=None, ge=1)):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            return models.remove(db, endpoint_id, version)

    @app.post("/api/settings/models/{endpoint_id}/test")
    def test_model(endpoint_id: str):
        with connect(db_path) as db:
            return models.test(db, endpoint_id)

    def preferences(edit: PreferenceEdit | None = None):
        try:
            with connect(db_path) as db:
                db.execute("BEGIN IMMEDIATE")
                state = learned.sync(db, db_path, **(edit.model_dump() if edit else {}))
                rules = state.pop("rules")
                state["writing_preferences"] = [rule.value for rule in rules if rule.kind == "写作"]
                state["hypotheses"] = learned.hypotheses(db, rules)
                state["threshold"] = learned.AUTO_AT
                counts = db.execute("""SELECT kind, COUNT(*) AS n FROM (
                    SELECT DISTINCT kind, subject_id, created_at FROM learning_evidence) GROUP BY kind""")
                state["corrections"] = {
                    "draft" if row["kind"] == "artifact" else row["kind"]: row["n"] for row in counts
                }
                state["model_enabled"] = model is not None or settings.get(db)["triage_endpoint_id"] is not None
                return state
        except (OSError, UnicodeError):
            return _error("preferences_unavailable")

    @app.post("/api/settings/learned/hypotheses")
    def change_hypothesis(data: HypothesisAction):
        try:
            with connect(db_path) as db:
                db.execute("BEGIN IMMEDIATE")
                learned.resolve(db, db_path, **data.model_dump())
        except (OSError, UnicodeError):
            return _error("preferences_unavailable")
        return preferences()

    @app.get("/api/settings/agents")
    def list_agents():
        with connect(db_path) as db:
            db.execute("BEGIN")
            return [settings.get_agent(db, name) for name in agent_cli.NAMES]

    @app.get("/api/settings/agents/{name}")
    def get_agent(name: str):
        with connect(db_path) as db:
            db.execute("BEGIN")
            return settings.get_agent(db, name)

    @app.put("/api/settings/agents/{name}")
    def save_agent(name: str, data: AgentEdit):
        with connect(db_path) as db:
            db.execute("BEGIN IMMEDIATE")
            return settings.save_agent(db, name=name, **data.model_dump())

    @app.post("/api/settings/agents/{name}/test")
    def test_agent(name: str):
        with connect(db_path) as db:
            db.execute("BEGIN")
            agent = settings.get_agent(db, name)
        if not agent["path"]:
            raise settings.AgentError("agent_unconfigured")
        return local_agent.probe(name, agent["path"])

    @app.get("/api/settings/learned")
    def get_preferences():
        return preferences()

    @app.put("/api/settings/learned")
    def update_preferences(edit: PreferenceEdit):
        return preferences(edit)

    if (FRONTEND_DIST / "index.html").is_file():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True))
    return app


app = create_app()
