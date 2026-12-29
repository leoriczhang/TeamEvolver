"""Issue client credentials under the caller's interactive console identity."""

import asyncio
import hashlib
import os
import secrets

from fastapi import APIRouter, Path, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from teamevolver.security.agent_principal import normalize_user_id

from ..client_credentials import TOKEN_HASH, ClientCredentialRepository


def create_router(services):
    router = APIRouter(tags=["client-credentials"])
    repo = ClientCredentialRepository(services.tx)

    def identity(request):
        user = getattr(request.state, "console_user", None) or {}
        if (getattr(request.state, "tenant_source", "") != "console" or not user.get("tenant_id")
                or "sessions.use" not in user.get("capabilities", [])):
            raise HTTPException(403, "TENANT_CONSOLE_LOGIN_REQUIRED")
        try:
            ident = normalize_user_id(user["id"])
        except ValueError as exc:
            raise HTTPException(400, "INVALID_CLIENT_USER_ID") from exc
        if ident != user["id"]:
            raise HTTPException(400, "INVALID_CLIENT_USER_ID")
        return user["tenant_id"], ident

    @router.get(
        "/api/client-credentials/skill-package", summary="下载当前用户的 te-connect Skill",
        description="生成当前用户的长期个人 Key，并返回预填租户、用户、部署地址和自动更新配置的接入包。",
    )
    async def skill_package(request: Request):
        tenant_id, user_id = identity(request)
        raw_key = "tevc_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        await repo.issue(tenant_id, user_id, "前端下载接入包自动创建", digest, None)

        from .agent_connect import configured_certificate_pin, configured_https_url, configured_public_url
        https_url = configured_https_url()
        advertised = https_url or configured_public_url()
        connection = {
            "url": advertised or str(request.base_url).rstrip("/"),
            "tenant": tenant_id,
            "tenant_name": getattr(getattr(request.state, "tenant", None), "display_name", "") or tenant_id,
            "user_id": user_id,
            "key": raw_key,
            "fingerprint": configured_certificate_pin() if https_url else "",
        }
        update_repository = os.environ.get("TEAMEVOLVER_CLIENT_UPDATE_REPOSITORY", "").strip()
        if update_repository:
            connection["update"] = {
                "repository": update_repository,
                "root_sha256": os.environ.get("TEAMEVOLVER_CLIENT_UPDATE_ROOT_SHA256", "").strip(),
                "allow_http": os.environ.get("TEAMEVOLVER_CLIENT_UPDATE_ALLOW_HTTP", "") == "1",
            }
        from ...tenants.api.agent_package import tenant_skill_package
        data = await asyncio.to_thread(tenant_skill_package, connection)
        return Response(data, media_type="application/zip", headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="te-connect-{tenant_id}.zip"',
        })

    @router.get(
        "/api/client-credentials", summary="列出自己的 TE 客户端凭证",
        description="控制台登录后按当前租户查询凭证编号和过期时间。不返回 Key 或摘要。",
    )
    async def list_credentials(request: Request):
        return {"items": await repo.list(*identity(request))}

    @router.post(
        "/api/client-credentials", status_code=201, summary="登记自己的 TE 客户端凭证",
        description=(
            "控制台登录后提交 label、token_hash 和可选 days（1–90，默认 90；null 为长期有效）。"
            "客户端保有原始凭证。"
        ),
    )
    async def issue_credential(request: Request):
        tenant_id, user_id = identity(request)
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "INVALID_CLIENT_CREDENTIAL") from exc
        if not isinstance(body, dict) or set(body) - {"label", "token_hash", "days"}:
            raise HTTPException(400, "INVALID_CLIENT_CREDENTIAL")
        label, digest, days = body.get("label"), body.get("token_hash"), body.get("days", 90)
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 120
                or not isinstance(digest, str) or not TOKEN_HASH.fullmatch(digest)
                or (days is not None and (type(days) is not int or not 1 <= days <= 90))):
            raise HTTPException(400, "INVALID_CLIENT_CREDENTIAL")
        return {**await repo.issue(tenant_id, user_id, label.strip(), digest, days),
                "user_id": user_id, "tenant_id": tenant_id}

    @router.delete(
        "/api/client-credentials/{credential_id}", summary="撤销自己的 TE 客户端凭证",
        description="只撤销当前用户、当前租户内指定 ID 的客户端凭证。",
    )
    async def revoke_credential(request: Request, credential_id: str = Path(description="列表中的凭证 ID。")):
        if not await repo.revoke(*identity(request), credential_id):
            raise HTTPException(404, "CLIENT_CREDENTIAL_NOT_FOUND")
        return {"revoked": True}

    return router
