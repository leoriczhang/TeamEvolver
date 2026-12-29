"""Build a tenant onboarding ZIP from the published portable Skill."""

import io
import json
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from starlette.exceptions import HTTPException

from ...agent_skill_package import find_skill_package


def tenant_skill_package(connection):
    source = find_skill_package()
    if source is None:
        raise HTTPException(404, "当前部署未安装 te-connect Skill 包。")
    content = io.BytesIO()
    with ZipFile(source) as original, ZipFile(content, "w", compression=ZIP_DEFLATED) as result:
        for item in original.infolist():
            result.writestr(item, original.read(item))
        result.writestr("te-connect/scripts/connection.json", json.dumps(connection, ensure_ascii=False))
        root = os.environ.get("TEAMEVOLVER_CLIENT_UPDATE_ROOT", "").strip()
        if connection.get("update") and root and Path(root).is_file():
            result.writestr("te-connect/scripts/update-root.json", Path(root).read_bytes())
    return content.getvalue()
