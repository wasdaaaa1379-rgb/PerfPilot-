---
name: perfpilot-engineering
description: >-
  PerfPilot 洞洞板智能自动规划系统专属工程规范。在设计、审查或修改 PerfPilot 的坐标几何、元件库、网表导入、7层网格求解器、四层 DRC、1:1 SVG 导出、焊接指南或单文件存储迁移时使用。
---

# PerfPilot 项目专属工程规范（`perfpilot-engineering`）

本 Skill 依据 `docs/DESIGN.md`（v2.2.0）与现有 `perfpilot/` 代码实现编制，用于约束所有与洞洞板领域逻辑相关的设计与开发工作。

## 1. 核心架构分层与模块映射

| 模块 | 对应代码路径 | 核心职责 |
| :--- | :--- | :--- |
| 唯一几何内核 | `perfpilot/geometry_kernel.py` | `grid_to_mm`、`mm_to_grid`、旋转、`front_to_back_*` 翻书镜像、多矩形/线段碰撞、叠线区间扫描、遮挡掩码 |
| 数据契约 (v2.2.0) | `perfpilot/models/` | `PerfModel`、`BoardSpec`、5 类微观实体、`PartDefinition`、`FootprintDef`、`CanonicalNetlist`、`PhysicalSegment`、`SolderingGuide`、`ProjectDocument` |
| 元件与封装库 (M2) | `perfpilot/library/` | `boards.py`（2×8/5×7/7×9/9×15cm）、`footprints.py`（纯几何封装）、`parts.py`（纯逻辑器件） |
| 网表导入 (M1) | `perfpilot/ingestion.py` | JSON/CSV/KiCad `.net` 解析、`nc_pins` 与 `single_pin_floating` 区分、强制核对门禁 |
| 基准测试集 | `perfpilot/benchmarks.py` | T1~T5 标准电赛电路（含 NE555 对照与 T4 双模式 NetTie） |
| 硬门控 DRC (M5) | `perfpilot/drc/` | `grid_state.py`（7 层投影）、`checks.py`（4 层检查）、`scoring.py`（12 项指标+可配置评分）、`evaluator.py`（三态门禁） |
| 自动求解器 (M4) | `perfpilot/solver/` | `placement.py`（布局与换脚）、`router.py`（4 类走线与 R&R）、`engine.py`（反馈闭环与策略编排） |
| 导出与向导 (M6) | `perfpilot/export/` | `guide_builder.py`（DAG 焊接指南+万用表清单）、`svg_renderer.py`（1:1 正/镜像背 SVG）、`exporter.py`（沙箱落盘） |
| 存储迁移与 CLI | `perfpilot/storage.py`、`perfpilot/cli.py` | `.perfproj.json` 原子写盘、乐观锁、`2.0.0→2.1.0→2.2.0` 迁移回滚、Typer 命令 |

## 2. 洞洞板物理布局规则

1. **坐标系与镜像基准**：
   - 正面朝上，左上角第 1 个可焊孔中心为 `(0, 0)`，`x` 向右、`y` 向下，默认孔距 `pitch_mm = 2.54`。
   - 翻书式背面镜像：`x_back = cols - 1 - x_front`、`y_back = y_front`（左右翻转、上下不变），只能通过 `geometry_kernel` 的 `front_to_back_*` 系列函数计算。
2. **器件姿态与防碰撞**：
   - `PlacementItem` 必须记录变换后的 `occupied_body_rects_mm: list[RectMM]` 与 `occupied_courtyard_mm: RectMM`。
   - V1.x 一律按 2D 正投影防碰撞处理，不做架高模块下方塞器件；贴板件（`is_flush_mounted`）、可调件（`is_adjustable`）与 `clearance_keepout_mm` 必须参与几何避让与 DRC 检查。
   - 逻辑换脚（`swappable_pin_groups`）与子单元互换（`swappable_subunits`）必须严格受 `PartDefinition` 定义约束（例如 `NE5532` 可换双运放单元，同为 DIP-8 的 `NE555` 严禁换脚）。

## 3. 网络连通与布线规则

1. **四类物理布线原语**（统一展开为 `PhysicalSegment`）：
   - `BottomBareTrace`：背面裸锡/镀锡铜线，同网可交汇成树，异网零交叉、零接触，须校验拐角展开后的平行连锡风险。
   - `BentLeadBridge`：器件留脚弯折跨接，须校验最小弯折半径及 `2~3` 格直弯脚跨越已插元件孔的 `sequence_conflict`。
   - `TopInsulatedJumper`：正面绝缘跳线，端头必须插入空 `Hole`（禁止与 `LeadTerminal` 共孔），避开贴板件与可调件；受控交叉叠层 `≤ 2` 且总高 `≤ 2.5mm`。
   - `BottomInsulatedWire`：背面 30AWG OK 线/漆包线，可受控跨越背面裸线，通过离散网格段区间扫描校验叠层 `≤ 2` 且总高 `≤ 1.5mm`。
2. **双图网络拓扑与 NetTie**：
   - `conductive_graph` 表达直接导电连接；`component_terminal_graph` 表达含 0Ω 电阻跨接在内的器件端连接。
   - `NetTieDef` 分为 `single_pad_bridge`（允许指定多网汇于同一 `Pad`）与 `zero_ohm_resistor`（两网在铜箔上必须保持隔离，仅通过 0Ω 电阻器件连接）。
   - 禁止通过合并 `net_id` 绕过图校验；保留原始 `net_id` 并在 `unrouted_nets` 中诚实记录未布通网络。

## 4. 四层硬门控 DRC 与可焊性判定

1. **四层检查顺序**：`geometry` → `electrical` → `soldering` → `craft_sequence`（见 `perfpilot/drc/checks.py`）。
2. **焊接风险分级（`risk_origin`）**：
   - `actual_contact`：真实异网物理接触 → `error`（`blocking_error`）。
   - `routing_introduced`：布线引入平行近距连锡风险 → `warning`（`confirm_required` + 扣分）。
   - `footprint_inherent`：DIP/排针天然相邻异网脚 → `info`（`advisory`），自动写入万用表 `must_not_short` 必检清单。
   - `joint_overload`：焊盘附着超过 `solder_joint_max_attachments` → `error` / `warning`。
3. **三态门控**：
   - `pass_clean`（`software_solderable=True`）
   - `pass_with_risk_confirmation`（`software_solderable=True`，导出时须显式列明未确认风险）
   - `blocked_invalid`（`software_solderable=False`，`overall_score=None`，硬拦截导出）
   - `partial` 求解结果恒为 `software_solderable=False`。

## 5. 焊接指南、出图与存储迁移规则

1. **依赖 DAG 焊接顺序**：先低矮元件/背面贴焊，后高大模块/可调件；两段式留脚弯焊不得先弯脚堵住尚未插装器件的空孔。
2. **换脚标注**：存在换脚或子单元互换时，焊接指南必须调用 `format_pin_label` 标明芯片物理引脚号（如 `U1 物理 7 脚（原网表 Pin 1）`）。
3. **1:1 校准与防过期**：SVG 必须包含 X/Y 50mm 标尺、10 孔 = 25.40mm 校验线、`TOP-L` 角标、极性镜像符号与“严禁适应页面”警告；方案变更通过 `compute_candidate_content_hash`（RFC 8785 + SHA-256）使旧指南失效。
4. **安全与并发**：所有写盘使用 `.perfproj.json` 原子写入与 `expected_revision` 乐观锁；迁移前自动创建 `.snapshots/` 备份并在失败时原子回滚；导出目录严格限制于 `<workspace>/exports/<project_id>/`。

## 6. 变更前检查清单

- 修改已有业务代码前，必须先向用户说明**修改原因、涉及文件与影响范围**，严禁擅自重构已完成模块（阶段 1～5）。
- 任何几何计算变更必须先确认是否已收归 `geometry_kernel.py`。
- 变更完成后必须在 `PerfPilot/` 下运行 `uv run pytest -v` 确认全部通过。
