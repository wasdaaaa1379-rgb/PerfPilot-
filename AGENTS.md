# PerfPilot 项目级开发规范（AGENTS.md）

> 本文档为 **PerfPilot（洞洞板智能自动规划系统）** 的根目录工程铁律，依据 `docs/DESIGN.md`（v2.2.0）、`docs/REVIEW_v2.1_to_v2.2.md` 与当前阶段 1～5 实际代码制定。所有 Agent 与开发者在本仓库工作时必须严格遵守。

---

## 一、核心边界与版本范围

1. **严格限定 V1.0 范围**：当前只开发与维护 `docs/DESIGN.md` 定义的 V1.0 核心物理闭环（`schema_version = "2.2.0"`）。严禁在未获明确指令时提前引入 React 前端（M8）、FastAPI/MCP 网关（M7）、VLM 识图或 3D 渲染。
2. **保护已完成成果（阶段 1～5）**：
   - 已完成的阶段 1～5 模块（`models/`、`geometry_kernel.py`、`library/`、`ingestion.py`、`benchmarks.py`、`drc/`、`solver/`、`export/`、`storage.py`、`cli.py`）禁止擅自重构或为了适配规范/Skill 而修改业务代码。
   - **修改现有代码前必须先说明原因和影响**（明确指出改动文件、影响范围、回滚方式及对 DRC/Schema 的影响），获确认后再动手。
   - 发现未提交工作区修改（`git status`）时，严禁擅自覆盖、重置或丢弃。
3. **工具链与包管理**：
   - 统一使用 `uv` 管理 Python 3.11+ 环境与依赖（核心依赖：`pydantic>=2`, `numpy`, `networkx`, `typer`, `pytest`）。
   - `pyproject.toml` 已配置 `package = false` 与 `pythonpath = ["."]`（用于规避 Windows 中文路径 `.pth` 编码问题），勿随意破坏该配置。

---

## 二、洞洞板物理、几何与工艺铁律

1. **唯一几何与镜像内核**：
   - 所有网格坐标（正面朝上，左上角第 1 个可焊孔中心为 `(0, 0)`，`x` 向右、`y` 向下）、毫米换算（`pitch_mm = 2.54`）、0/90/180/270° 顺时针旋转、翻书式镜像（`x_back = cols - 1 - x_front, y_back = y_front`）、矩形碰撞、线段相交、叠线扫描与遮挡计算，**必须统一调用 `perfpilot/geometry_kernel.py`**。
   - 严禁在 `solver/`、`drc/`、`export/` 或其他模块中私自手写坐标换算、旋转公式或矩形碰撞逻辑，严禁反向依赖（如 `solver` 从 `drc` 导入几何函数）。
2. **五类微观物理实体与单孔互斥**：
   - 严格区分 `Hole`（机械钻孔）、`Pad`（背面环形铜箔焊盘）、`LeadTerminal`（器件金属引脚）、`WireTerminal`（导线起止端头）与 `SolderJoint`（实体焊点）。
   - **单孔容量严格为 1**：`LeadTerminal` 与 `WireTerminal(through_hole)` 严禁共孔；正面跳线只能插入空 `Hole`。
   - **背面表面贴焊**：仅 `WireTerminal(bottom_pad_surface)` 可附着于已插脚的 `Pad` 铜环背面，且单焊盘总附着数受 `solder_joint_max_attachments`（默认 `3`）约束。
3. **7 层物理空间占用模型**：
   - `1. hole_occupancy`、`2. bottom_pad_net`、`3. top_body_occupancy`、`4. top_wire_occupancy`、`5. bottom_bare_occupancy`、`6. bottom_insulated_occupancy`、`7. solder_joint_occupancy`。
   - 4 类走线（`BottomBareTrace`、`BentLeadBridge`、`TopInsulatedJumper`、`BottomInsulatedWire`）必须按 `PhysicalSegment` 原语投影到对应图层，不得混淆。
   - 绝缘线叠层受双重硬约束：正面绝缘跳线默认叠层 `≤ 2` 且总高度 `≤ 2.5mm`；背面 30AWG OK 线默认叠层 `≤ 2` 且总高度 `≤ 1.5mm`。
4. **逻辑与物理彻底解耦**：
   - `FootprintDef` 仅承载纯几何信息（零逻辑/电气属性）；`PartDefinition` 独立承载极性（`is_polarized`）、可换引脚组（`swappable_pin_groups`）与可换逻辑子单元（`swappable_subunits`）。
   - `ComponentInstance` 拆分必填 `value: str` 与可选 `part_number: str | None = None`，并显式声明 `nc_pins`；`PlacementItem` 使用 `occupied_body_rects_mm: list[RectMM]` 与 `occupied_courtyard_mm: RectMM`。
5. **网络连通与双图 NetTie 语义**：
   - 严禁通过合并原始 `net_id` 伪造连通；必须严格区分 `conductive_graph`（直接导电图）与 `component_terminal_graph`（器件端口图）。
   - `NetTieDef` 区分 `single_pad_bridge`（单焊盘直接导电桥）与 `zero_ohm_resistor`（0Ω 电阻器件跨接）。
   - 正确区分 `nc_pins` 与单脚悬空网（`single_pin_floating`），严禁将 `partial` 求解结果误标为 `software_solderable = true`。
6. **四层硬门控 DRC 红线**：
   - DRC 覆盖 `geometry`、`electrical`、`soldering`（含 4 类 `risk_origin` 分级）与 `craft_sequence` 四层。
   - 严禁绕过或弱化硬门控（`pass_clean` / `pass_with_risk_confirmation` / `blocked_invalid`）；`blocked_invalid` 必须阻断焊接指南与 SVG 导出。
7. **焊接指南与 1:1 出图规范**：
   - 焊接指南必须基于依赖 DAG 生成（两段式留脚防堵孔、禁止先弯脚堵住未插器件孔）。
   - 发生引脚或子单元互换时，必须通过 `format_pin_label` 显式标出芯片**物理引脚号**。
   - 正/反镜像 SVG 必须内置 50mm X/Y 标尺、10 孔间隔 25.40mm 校验线、`TOP-L` 角标及“严禁适应页面”警告；方案变更后依赖 `candidate_content_hash`（RFC 8785 + SHA-256）标记旧指南过期；导出路径严格限制在 `<workspace>/exports/<project_id>/` 沙箱内。

---

## 三、开发与沟通工作流

1. **先说明、后修改**：每次修改代码前，先用中文向用户说明计划、修改原因及影响范围。
2. **变更必测**：代码改动后必须在 `PerfPilot/` 目录下运行 `uv run pytest -v` 验证，不得跳过或放宽断言。
3. **进度同步**：阶段性任务完成后同步更新 `PROGRESS.md`。
4. **配套项目 Skills**（位于 `.agents/skills/`）：
   - `perfpilot-engineering`：洞洞板领域规范、物理/DRC/导出全链路研发指引。
   - `python-engineering-standards`：Pydantic v2、NumPy、NetworkX、Typer 与模块边界编码规范。
   - `python-automated-testing`：PerfPilot `pytest` 测试矩阵、回归测试与 Windows UTF-8 兼容规范。
   - `software-architecture-review`：架构依赖审查、反偷工减料审计与改动影响评估规范。
