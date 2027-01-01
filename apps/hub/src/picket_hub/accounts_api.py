"""First-run setup, sign-up, user administration, grants, the audit log and the registration setting.

Routes of contract 0.6.0. Every change is audited. Account rules live in `auth.Accounts`; this
module maps them to HTTP and checks role, recent sign-in and the setup token.
"""


import hmac
import re
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .auth import MAX_PENDING_USERS, AccountError, Conflict, NotFound, Session, check_password

NEW_NAME = r"^[a-z0-9][a-z0-9._-]{2,31}$"
EMAIL = r"^[^@\s]+@[^@\s]+$"
UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
IDENTIFIER = r"^[a-z0-9][a-z0-9_-]{0,63}$"
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")

Name = Annotated[str, StringConstraints(pattern=NEW_NAME)]
Email = Annotated[str, StringConstraints(pattern=EMAIL, min_length=3, max_length=254)]
NewPassword = Annotated[str, Field(min_length=12, max_length=256)]
DisplayName = Annotated[str, Field(max_length=100)]
Role = Literal["admin", "operator", "viewer"]
Roles = Annotated[list[Role], Field(min_length=1, max_length=3)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SetupAdmin(Strict):
    setup_token: Annotated[str, Field(min_length=1, max_length=128)]
    user_name: Name
    email: Email
    display_name: DisplayName | None = None
    password: NewPassword


class SignUp(Strict):
    user_name: Name
    email: Email
    display_name: DisplayName | None = None
    password: NewPassword


class UserCreate(Strict):
    user_name: Name
    email: Email
    display_name: DisplayName | None = None
    roles: Roles
    initial_password: NewPassword


class UserPatch(Strict):
    display_name: DisplayName | None = None
    email: Email | None = None
    roles: Roles | None = None
    status: Literal["active", "disabled"] | None = None
    enabled: bool | None = None


class Grant(Strict):
    camera_id: Annotated[str, StringConstraints(pattern=IDENTIFIER)]
    actions: Annotated[list[Literal["view_live", "view_archive", "export", "ptz", "review"]],
                       Field(min_length=1, max_length=5)]


class GrantSet(Strict):
    grants: Annotated[list[Grant], Field(max_length=500)]


class Approval(Strict):
    roles: Roles
    grants: Annotated[list[Grant], Field(max_length=500)]


class Registration(Strict):
    registration: Literal["approval", "disabled"]


class PasswordReset(Strict):
    new_password: NewPassword


class PasswordChange(Strict):
    current_password: Annotated[str, Field(min_length=1, max_length=256)]
    new_password: NewPassword


class Reauth(Strict):
    password: Annotated[str, Field(min_length=1, max_length=256)]
    totp_code: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")] | None = None


def one_role(roles: list[str], api_error) -> str:
    """This hub stores one role per user and knows admin and viewer."""
    if len(set(roles)) != len(roles):
        raise api_error(400, "invalid_request", "roles must be unique")
    if "operator" in roles:
        raise api_error(422, "unsupported_role", "this hub has the roles admin and viewer")
    return "admin" if "admin" in roles else "viewer"


def account_routes(api: APIRouter, *, hub_ref, config, ApiError, check_origin, client_key, set_cookie,
                   SessionDep, AnySessionDep) -> None:
    def accounts():
        return hub_ref().accounts

    def audit(request: Request, action: str, outcome: str = "success", actor=None, target=None, actor_name=None):
        accounts().audit(action, outcome, actor=actor, actor_name=actor_name, address=client_key(request),
                         target=target, request_id=request.state.request_id)

    def account_error(exc: AccountError):
        if isinstance(exc, NotFound):
            return ApiError(404, "not_found", "no such user")
        if isinstance(exc, Conflict):
            return ApiError(409, exc.code, str(exc))
        if exc.code in ("unsupported_role", "unsupported_action", "unknown_camera"):
            return ApiError(422, exc.code, str(exc))
        return ApiError(400, exc.code, str(exc))

    def require_admin(session: SessionDep) -> Session:
        if not session.user.is_admin:
            raise ApiError(403, "forbidden", "this needs the admin role")
        return session

    def require_recent_admin(session: Annotated[Session, Depends(require_admin)]) -> Session:
        if session.recent_until <= time.time():
            raise ApiError(403, "recent_sign_in_required", "confirm your password first")
        return session

    def require_recent_session(session: AnySessionDep) -> Session:
        if session.recent_until <= time.time():
            raise ApiError(403, "recent_sign_in_required", "confirm your password first")
        return session

    Admin = Annotated[Session, Depends(require_admin)]
    RecentAdmin = Annotated[Session, Depends(require_recent_admin)]
    RecentSession = Annotated[Session, Depends(require_recent_session)]

    def check_user_id(user_id: str) -> None:
        if not re.fullmatch(UUID, user_id):
            raise ApiError(404, "not_found", "no such user")

    def check_cameras(grants: list[Grant]) -> list[tuple[str, list[str]]]:
        for grant in grants:
            if hub_ref().camera(grant.camera_id) is None:
                raise ApiError(422, "unknown_camera", f"no camera {grant.camera_id}")
        return [(g.camera_id, list(dict.fromkeys(g.actions))) for g in grants]

    def limit_of(request: Request) -> int:
        text = request.query_params.get("limit", "100")
        if not text.isdigit() or not 1 <= int(text) <= 500:
            raise ApiError(400, "invalid_request", "limit must be 1 to 500")
        return int(text)

    # -- first run ---------------------------------------------------------------------------
    @api.get("/setup/state")
    def setup_state():
        required = accounts().user_count() == 0
        return {"setup_required": required, "registration": "disabled" if required else accounts().registration()}

    @api.post("/setup/admin", status_code=201)
    def setup_admin(body: SetupAdmin, request: Request, response: Response):
        check_origin(request)
        hub = hub_ref()
        address = f"ip:{client_key(request)}"
        if accounts().user_count() > 0:
            hub.setup_token_path.unlink(missing_ok=True)
            raise ApiError(409, "setup_complete", "the first administrator already exists")
        wait = hub.setup_throttle.retry_after(address)
        if wait:
            raise ApiError(429, "too_many_requests", "too many wrong setup tokens; try again later",
                           {"Retry-After": str(wait)})
        try:
            expected = hub.setup_token_path.read_text(encoding="utf-8").strip()
        except OSError:
            expected = ""
        if not expected or not hmac.compare_digest(body.setup_token.strip().encode(), expected.encode()):
            hub.setup_throttle.failure(address)
            audit(request, "setup.complete", "denied", actor_name=body.user_name)
            raise ApiError(403, "setup_token_invalid", "the setup token is not correct")
        try:
            user = accounts().create_user(body.user_name, body.password, "admin", body.display_name,
                                          only_if_empty=True, email=body.email, new_name_rules=True)
        except FileExistsError:
            raise ApiError(409, "setup_complete", "the first administrator already exists") from None
        except AccountError as exc:
            raise account_error(exc) from None
        hub.setup_token_path.unlink(missing_ok=True)
        audit(request, "setup.complete", actor=user, target=("user", user.id))
        token, session = accounts().open_session(user)
        set_cookie(response, token)
        return accounts().session_info(session)

    # -- sign-up -----------------------------------------------------------------------------
    @api.post("/signup", status_code=202)
    def sign_up(body: SignUp, request: Request):
        check_origin(request)
        hub = hub_ref()
        if accounts().user_count() == 0 or accounts().registration() != "approval":
            raise ApiError(403, "registration_disabled", "sign-up is not open on this hub")
        address = f"ip:{client_key(request)}"
        wait = hub.signup_throttle.retry_after(address)
        if wait:
            raise ApiError(429, "too_many_requests", "too many sign-ups from this address; try again later",
                           {"Retry-After": str(wait)})
        hub.signup_throttle.failure(address)   # every attempt counts
        try:
            check_password(body.password, body.user_name)
        except AccountError as exc:
            raise ApiError(400, exc.code, str(exc)) from None
        if accounts().pending_count() >= MAX_PENDING_USERS:
            # The queue is full until an admin works through it. Same answer, so nothing is learned.
            audit(request, "user.signup", "denied", actor_name=body.user_name)
            return {"status": "pending_approval"}
        try:
            user = accounts().create_user(body.user_name, body.password, "viewer", body.display_name,
                                          email=body.email, status="pending", new_name_rules=True)
            audit(request, "user.signup", actor=user, target=("user", user.id))
        except Conflict:
            # Same answer and about the same time as a new account: the hash was already computed.
            audit(request, "user.signup", "failure", actor_name=body.user_name)
        except AccountError as exc:
            raise ApiError(400, exc.code, str(exc)) from None
        return {"status": "pending_approval"}

    # -- own account -------------------------------------------------------------------------
    @api.post("/session/reauth")
    def reauth(body: Reauth, request: Request, session: SessionDep):
        hub = hub_ref()
        key = f"user:{session.user.user_name}"
        wait = hub.throttle.retry_after(key)
        if wait:
            raise ApiError(429, "too_many_requests", "too many failed attempts; try again later",
                           {"Retry-After": str(wait)})
        if not accounts().check_password_of(session.user, body.password):
            hub.throttle.failure(key)
            audit(request, "session.reauth", "failure", actor=session.user)
            raise ApiError(401, "invalid_credentials", "the password is not correct")
        audit(request, "session.reauth", actor=session.user)
        return accounts().session_info(accounts().restart_recent_window(session))

    @api.put("/me/password")
    def change_password(body: PasswordChange, request: Request, session: RecentSession):
        hub = hub_ref()
        key = f"user:{session.user.user_name}"
        wait = hub.throttle.retry_after(key)
        if wait:
            raise ApiError(429, "too_many_requests", "too many failed attempts; try again later",
                           {"Retry-After": str(wait)})
        try:
            accounts().change_own_password(session, body.current_password, body.new_password)
        except AccountError as exc:
            if exc.code == "invalid_credentials":
                hub.throttle.failure(key)
                audit(request, "user.password_change", "failure", actor=session.user)
                raise ApiError(401, exc.code, str(exc)) from None
            raise ApiError(400, exc.code, str(exc)) from None
        audit(request, "user.password_change", actor=session.user, target=("user", session.user.id))
        return accounts().session_info(session, must_change_password=False)

    # -- users -------------------------------------------------------------------------------
    @api.get("/users")
    def list_users(request: Request, _admin: Admin):
        status = request.query_params.get("status")
        if status is not None and status not in ("active", "pending", "disabled"):
            raise ApiError(400, "invalid_request", "status must be active, pending or disabled")
        cursor = request.query_params.get("cursor")
        if cursor is not None and not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", cursor):
            raise ApiError(400, "invalid_cursor", "the cursor is not valid")
        users, next_cursor = accounts().list_users(status, cursor, limit_of(request))
        return {"users": users, "next_cursor": next_cursor}

    @api.post("/users", status_code=201)
    def create_user(body: UserCreate, request: Request, admin: RecentAdmin):
        role = one_role(body.roles, ApiError)
        try:
            user = accounts().create_user(body.user_name, body.initial_password, role, body.display_name,
                                          email=body.email, must_change_password=True, new_name_rules=True)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.create", actor=admin.user, target=("user", user.id))
        return accounts().get_user(user.id)

    @api.get("/users/{user_id}")
    def get_user(user_id: str, _admin: Admin):
        check_user_id(user_id)
        try:
            return accounts().get_user(user_id)
        except AccountError as exc:
            raise account_error(exc) from None

    @api.patch("/users/{user_id}")
    def patch_user(user_id: str, body: UserPatch, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        sent = body.model_fields_set
        if not sent:
            raise ApiError(400, "invalid_request", "send at least one field")
        if "status" in sent and "enabled" in sent:
            raise ApiError(400, "invalid_request", "send status or enabled, not both")
        changes = {}
        if "display_name" in sent:
            changes["display_name"] = body.display_name
        if "email" in sent:
            if body.email is None:
                raise ApiError(400, "invalid_request", "email cannot be removed")
            changes["email"] = body.email
        if "roles" in sent:
            if body.roles is None:
                raise ApiError(400, "invalid_request", "roles cannot be null")
            changes["role"] = one_role(body.roles, ApiError)
        if "status" in sent and body.status is not None:
            changes["status"] = body.status
        if "enabled" in sent and body.enabled is not None:
            changes["status"] = "active" if body.enabled else "disabled"
        try:
            user = accounts().update_user(user_id, **changes)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.update", actor=admin.user, target=("user", user_id))
        return user

    @api.delete("/users/{user_id}", status_code=204)
    def delete_user(user_id: str, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        try:
            accounts().delete_user(user_id)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.delete", actor=admin.user, target=("user", user_id))
        return Response(status_code=204)

    @api.post("/users/{user_id}/approve")
    def approve_user(user_id: str, body: Approval, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        role = one_role(body.roles, ApiError)
        try:
            user = accounts().approve(user_id, role, check_cameras(body.grants))
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.approve", actor=admin.user, target=("user", user_id))
        return user

    @api.post("/users/{user_id}/reject", status_code=204)
    def reject_user(user_id: str, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        try:
            accounts().reject(user_id)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.reject", actor=admin.user, target=("user", user_id))
        return Response(status_code=204)

    @api.post("/users/{user_id}/password-reset", status_code=204)
    def reset_password(user_id: str, body: PasswordReset, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        try:
            accounts().reset_password(user_id, body.new_password)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.password_reset", actor=admin.user, target=("user", user_id))
        return Response(status_code=204)

    @api.delete("/users/{user_id}/sessions", status_code=204)
    def revoke_sessions(user_id: str, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        try:
            accounts().revoke_sessions(user_id)
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "user.revoke_sessions", actor=admin.user, target=("user", user_id))
        return Response(status_code=204)

    # -- grants ------------------------------------------------------------------------------
    @api.put("/users/{user_id}/grants")
    def put_grants(user_id: str, body: GrantSet, request: Request, admin: RecentAdmin):
        check_user_id(user_id)
        try:
            grants = accounts().replace_grants(user_id, check_cameras(body.grants))
        except AccountError as exc:
            raise account_error(exc) from None
        audit(request, "grant.replace", actor=admin.user, target=("user", user_id))
        return {"grants": grants}

    @api.get("/grants")
    def list_grants(request: Request, _admin: Admin):
        user_id = request.query_params.get("user_id")
        camera_id = request.query_params.get("camera_id")
        if user_id is not None and not re.fullmatch(UUID, user_id):
            raise ApiError(400, "invalid_request", "user_id is not a UUID")
        if camera_id is not None and not re.fullmatch(IDENTIFIER, camera_id):
            raise ApiError(400, "invalid_request", "camera_id is not valid")
        cursor = request.query_params.get("cursor")
        start = 0
        if cursor is not None:
            if not cursor.isdigit():
                raise ApiError(400, "invalid_cursor", "the cursor is not valid")
            start = int(cursor)
        limit = limit_of(request)
        grants = accounts().list_grants(user_id, camera_id)
        page = grants[start:start + limit]
        more = start + limit < len(grants)
        return {"grants": page, "next_cursor": str(start + limit) if more else None}

    # -- audit -------------------------------------------------------------------------------
    @api.get("/audit")
    def list_audit(request: Request, _admin: Admin):
        q = request.query_params
        for name in ("from", "to"):
            if q.get(name) is not None and not TIMESTAMP.match(q[name]):
                raise ApiError(400, "invalid_timestamp", f"{name} must be a UTC time ending in Z")
        if q.get("actor_user_id") is not None and not re.fullmatch(UUID, q["actor_user_id"]):
            raise ApiError(400, "invalid_request", "actor_user_id is not a UUID")
        if q.get("outcome") is not None and q["outcome"] not in ("success", "failure", "denied"):
            raise ApiError(400, "invalid_request", "outcome must be success, failure or denied")
        cursor = q.get("cursor")
        if cursor is not None and not cursor.isdigit():
            raise ApiError(400, "invalid_cursor", "the cursor is not valid")
        entries, next_cursor = accounts().list_audit(
            start=q.get("from"), end=q.get("to"), actor_user_id=q.get("actor_user_id"), action=q.get("action"),
            outcome=q.get("outcome"), before_id=int(cursor) if cursor else None, limit=limit_of(request))
        return {"entries": entries, "next_cursor": next_cursor}

    # -- registration setting ----------------------------------------------------------------
    @api.get("/settings/registration")
    def get_registration(_admin: Admin):
        return {"registration": accounts().registration()}

    @api.put("/settings/registration")
    def put_registration(body: Registration, request: Request, admin: RecentAdmin):
        accounts().set_registration(body.registration)
        audit(request, "settings.registration", actor=admin.user, target=("setting", "registration"))
        return {"registration": body.registration}

