"""im-agent-tools MCP 能力包：打包结构校验（与 Market 上传校验同口径）。"""

import importlib.util
from pathlib import Path

from app.services.packages import prepare_package

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _load_publisher():
    script = BACKEND_DIR / "scripts" / "publish_im_agent_tools.py"
    spec = importlib.util.spec_from_file_location("publish_im_agent_tools", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_im_agent_tools_package_structure():
    publisher = _load_publisher()
    content = publisher.build_package()
    _, details = prepare_package("mcp", content)
    assert details["meta"]["name"] == "im-agent-tools"
    assert details["connection"]["transport"] == "stdio"
    assert details["connection"]["args"] == ["implementation/server.py"]
    assert set(details["connection"]["env"]) == {"IM_BASE_URL", "IM_APP_KEY"}
    files = set(details["files"])
    assert {
        "mcp.json",
        "connection.json",
        "tools.json",
        "security.json",
        "implementation/server.py",
    } <= files
    assert not details.get("warnings")
