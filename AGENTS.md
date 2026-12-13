# PerfPilot 开发铁律

1. **严格限定 V1.0 范围**：当前只开发 `docs/DESIGN.md` 中的 V1.0（`schema_version="2.1.0"`），严禁提前做 React 前端、FastAPI 网页接口、MCP、VLM 识图或 3D 渲染。
2. **统一包管理**：统一用 `uv` 管理 Python 依赖（`pydantic>=2`, `numpy`, `networkx`, `typer`, `pytest`）。
3. **唯一几何内核**：所有网格坐标、毫米换算、旋转、翻书式镜像变换，只能统一调用 `perfpilot/geometry_kernel.py`，严禁在其他文件里自己写坐标公式。
4. **严守 DRC 红线**：严禁绕过或弱化硬门控 DRC 物理检查。
5. **对齐 3 处小修正**：
   - `PlacementItem` 使用 `occupied_body_rects_mm: list[RectMM]` 和 `occupied_courtyard_mm: RectMM`；
   - `ComponentInstance` 拆为必填 `value: str` 和可选 `part_number: str | None = None`；
   - 有引脚互换时，焊接指南必须标出芯片物理引脚号。
6. **开发工作流**：每次写代码前先用大白话告诉用户计划，写完必须自己跑通 `pytest` 测试，阶段结束时更新 `PROGRESS.md`。
