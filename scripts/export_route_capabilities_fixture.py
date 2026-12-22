"""把后端九行路线能力表导出为前端共享测试夹具（#455 复审意见 8）。

为什么不手抄：前端 MSW 桩与组件用例原先在
``frontend/src/test/routeCapabilities.ts`` 手抄九行×17 字段，后端改一行漏同步时
测试仍全绿；夹具改为从 ``all_route_capabilities()`` 生成的提交物，跨端一致性由
``tests/test_api_route_capabilities.py`` 的逐行逐字段 parity 用例钉住。
输出保持 dataclass 字段声明顺序、2 空格缩进与 LF 换行（Windows 默认会把 ``\\n``
翻成 ``\\r\\n``，造成跨平台噪声）；该 JSON 已挂入 ``frontend/.prettierignore``，
不再做二次格式化，确保「生成物＝提交物」。
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from minimax_h3_prompt.route_capabilities import all_route_capabilities

FIXTURE_PATH = (
    Path(__file__).resolve().parents[1]
    / "frontend" / "src" / "test" / "routeCapabilities.generated.json"
)


def render_fixture() -> str:
    """把能力表渲染成确定性 JSON 文本（元组由 json 编码自动转成数组）。"""
    rows = [asdict(capability) for capability in all_route_capabilities()]
    return json.dumps(rows, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="导出前端路线能力测试夹具")
    parser.add_argument("--out", default=str(FIXTURE_PATH),
                        help="输出路径（默认 frontend/src/test/routeCapabilities.generated.json）")
    out = Path(parser.parse_args(argv).out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n" 与 export_openapi 同理：避免 Windows 文本模式写成 CRLF。
    out.write_text(render_fixture(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
