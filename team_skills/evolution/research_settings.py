"""Explicit, revocable tenant permission for a dedicated cloud research Agent."""
from __future__ import annotations

import os
import re
from uuid import uuid4

from team_ma.queries import research_connection
from team_ma.schemas import MA_BASE_URLS
from team_skills.config import DEFAULT_SKILLS_CONFIG
from team_skills.evolution.research_reader import public_links
from teamevolver.logging_runtime import register_secrets
from teamevolver.security import SecretBox, SecretRepository

MA_BASE_URL = MA_BASE_URLS["volcengine-managed-agents"]
DEFAULT_MODEL = "doubao-seed-evolving"
LEGACY_DEFAULT_MODEL = "doubao-seed-2-1-lite-260915"
OPTIONS = ("research_enabled", "research_sources", "research_binding", "research_depth",
           "research_model_id", "research_goal",
           "research_agent_id", "research_environment_id", "research_connection_id")
_PINNED = (*OPTIONS, "research_secret_ref", "research_connection_revision", "research_connection_secret_ref",
           "research_namespace")
SOURCES = {"references", "projects", "web", "papers"}
_RESOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,199}")
_CONNECTION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_PRIVATE = re.compile(
    r"(?i)(?:\b(?:sk-|ghp_|ark-|tevc_|tevt_)[a-z0-9_-]{8,}|"
    r"(?:api[_ -]?key|access[_ -]?token|password|密码|密钥|口令)\s*[:=：]|bearer\s+|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff])"
)


def binding(settings):
    if "research_binding" in settings:
        return settings["research_binding"]
    return "manual" if settings.get("research_agent_id") or settings.get("research_environment_id") else "auto"


def normalize(settings, patch):
    values = {k: patch.get(k, settings.get(k, DEFAULT_SKILLS_CONFIG[k])) for k in OPTIONS}
    if type(values["research_enabled"]) is not bool:
        raise ValueError("研究开关必须为布尔值")
    for name, label, pattern in (
        ("research_agent_id", "Agent ID", _RESOURCE),
        ("research_environment_id", "Environment ID", _RESOURCE),
        ("research_connection_id", "MA 连接 ID", _CONNECTION),
    ):
        raw = values[name]
        if not isinstance(raw, str) or (raw.strip() and not pattern.fullmatch(raw.strip())):
            raise ValueError(f"研究 {label} 格式错误")
        values[name] = raw.strip()
    # An older client submitting both IDs continues to opt into explicit binding.
    values["research_binding"] = binding(patch) if any(k in patch for k in (
        "research_binding", "research_agent_id", "research_environment_id")) else binding(settings)
    if values["research_binding"] not in ("auto", "manual"):
        raise ValueError("请选择自动配置或手动指定研究资源")
    if values["research_binding"] == "auto":
        values.update(research_agent_id="", research_environment_id="")
    elif values["research_enabled"] and not (values["research_agent_id"] and values["research_environment_id"]):
        raise ValueError("请明确指定研究 Agent ID 和 Environment ID")
    if values["research_depth"] not in ("standard", "deep"):
        raise ValueError("研究深度必须为 standard 或 deep")
    sources = values["research_sources"]
    if (not isinstance(sources, list) or any(not isinstance(s, str) or s not in SOURCES for s in sources)
            or len(set(sources)) != len(sources) or (values["research_enabled"] and not sources)):
        raise ValueError("启用研究需选择有效且不重复的来源")
    model = values["research_model_id"]
    if not isinstance(model, str) or (model.strip() and not _MODEL.fullmatch(model.strip())):
        raise ValueError("请填写有效的方舟 MA 模型 ID 或接入点 ID")
    goal = values["research_goal"]
    if not isinstance(goal, str) or len(goal.strip()) > 1000 or _PRIVATE.search(goal):
        raise ValueError("目标与验收标准最多 1000 字，请移除邮箱和凭证")
    public_links(goal, strict=True)
    values["research_model_id"] = model.strip()
    values["research_goal"] = goal.strip()
    return values


def secrets(tx):
    master = os.environ.get("TEAMEVOLVER_SECRET_MASTER_KEY") or os.environ.get("TEAMEVOLVER_ROOT_API_KEY")
    if not master:
        raise ValueError("保存或使用方舟研究凭证前需配置服务端密钥")
    return SecretRepository(tx, SecretBox(master))


async def enabled(conn, settings):
    """Legacy research settings and stale connection grants must never launch a paid cloud Session."""
    if settings.get("research_enabled") is not True or not settings.get("research_grant"):
        return False
    try:
        options = normalize(settings, {})
    except ValueError:
        return False
    if options["research_binding"] == "auto" and not settings.get("research_namespace"):
        return False
    if connection_id := options["research_connection_id"]:
        binding = await research_connection(conn, connection_id)
        return bool(binding and binding["revision"] == settings.get("research_connection_revision")
                    and binding["secret_ref"] == settings.get("research_connection_secret_ref"))
    return bool(settings.get("research_secret_ref"))


async def update_research(tx, conn, tenant, settings, patch, revision):
    if not (set(OPTIONS) | {"research_api_key"}).intersection(patch):
        return patch
    if type(revision) is not int:
        raise ValueError("更新研究设置需要当前 revision")
    clean = dict(patch)
    if "research_enabled" not in clean:
        clean["research_enabled"] = await enabled(conn, settings)
    clean.update(normalize(settings, clean))
    connection_id = clean["research_connection_id"]
    if "research_api_key" in clean:
        key = clean.pop("research_api_key")
        if not isinstance(key, str) or len(key) > 8192 or (key and not re.fullmatch("[!-~]+", key)):
            raise ValueError("方舟 API Key 格式错误")
        if connection_id and key:
            raise ValueError("请在 MA 连接和独立方舟 API Key 中选择一种研究凭证")
        register_secrets({"research_api_key": key})
        clean["research_secret_ref"] = (await secrets(tx).store(
            conn, tenant_id=tenant, plaintext=key, purpose="research-ma",
        )).ref if key else ""
    clean.update(research_connection_revision=0, research_connection_secret_ref="")
    if clean["research_enabled"]:
        if connection_id:
            binding = await research_connection(conn, connection_id)
            if not binding:
                raise ValueError("请选择本租户已启用的火山方舟北京 MA 连接")
            clean.update(research_connection_revision=binding["revision"],
                         research_connection_secret_ref=binding["secret_ref"])
            ref = binding["secret_ref"]
        else:
            ref = clean.get("research_secret_ref", settings.get("research_secret_ref"))
        if not ref or not await secrets(tx).describe(conn, secret_ref=ref):
            raise ValueError("请填写方舟 API Key 或选择包含有效凭证的 MA 连接")
    if clean["research_enabled"] and clean["research_binding"] == "auto":
        clean["research_namespace"] = settings.get("research_namespace") or uuid4().hex
    if (clean["research_enabled"] and not settings.get("research_grant")) or any(
        clean.get(k, settings.get(k)) != settings.get(k, DEFAULT_SKILLS_CONFIG.get(k)) for k in _PINNED
    ):
        # Re-enabling does not renew permission for jobs from an earlier grant.
        clean["research_grant"] = uuid4().hex
    return clean


async def _authorized_ref(services, conn, config):
    if config.get("research_enabled") is not True or not config.get("research_grant"):
        return ""
    row = await services.extras["config_repo"].read_tenant_module(conn, "skills")
    current = {**row.config, "research_binding": binding(row.config)}
    if (current.get("research_grant") != config.get("research_grant")
            or current.get("research_setup_job_id") != config.get("research_setup_job_id")
            or (current.get("ma_evidence_ranges") or []) != (config.get("ma_evidence_ranges") or [])
            or any(current.get(k, DEFAULT_SKILLS_CONFIG.get(k)) != config.get(k, DEFAULT_SKILLS_CONFIG.get(k))
                   for k in _PINNED)
            or not await enabled(conn, current)):
        return ""
    return current["research_connection_secret_ref" if current.get("research_connection_id") else "research_secret_ref"]


async def still_allowed(services, tenant, config):
    if config.get("research_enabled") is not True or not config.get("research_grant"):
        return False
    async with services.tx.tenant_tx(tenant) as conn:
        return bool(await _authorized_ref(services, conn, config))


async def research_token(services, tenant, config) -> str:
    """Resolve only the credential authorized for this exact research grant, inside the Worker."""
    async with services.tx.tenant_tx(tenant) as conn:
        ref = await _authorized_ref(services, conn, config)
        if not ref:
            raise ValueError("研究授权已失效，请核对连接与研究设置")
        repository = services.extras.get("secret_repo") or secrets(services.tx)
        try:
            token = await repository.resolve(conn, secret_ref=ref)
        except (KeyError, ValueError):
            raise ValueError("无法读取方舟研究凭证") from None
    if not token or not re.fullmatch("[!-~]{1,8192}", token):
        raise ValueError("方舟研究凭证格式错误")
    register_secrets({"research_api_key": token})
    return token
