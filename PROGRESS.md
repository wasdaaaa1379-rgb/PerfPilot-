# PerfPilot V1.0 开发进度清单

- [x] **阶段 1**：数据结构与坐标内核
- [x] **阶段 2**：电赛元件库、网表导入与 5 个测试电路
- [x] **阶段 3**：物理 DRC 裁判与评分
- [x] **阶段 4**：自动布局布线核心算法
- [x] **阶段 5**：导出 1:1 纸模 / 镜像背视图 / 焊接清单与命令行运行
- [ ] **阶段 6（V1.0 收口）**：专项测试矩阵、DRC 闭环与实物实焊验收
  - [x] **阶段 6.1**：DRC 裁判闭环补齐（`isolation_rules`、`grounding_rules`、`NetRule.max_length_grids / forbid_top_jumper / forbid_bottom_ok_wire` 接入与 `courtyard_overlap` 口径核查）
  - [x] **阶段 6.2**：落地 `DESIGN.md` §6.2 十类自动化专项测试矩阵（边界尺寸、`30×40` 高密度压测、物理/绝缘/NetTie/连锡专项、50 组随机稳定性、故障注入）
  - [ ] **阶段 6.3**：导出 T2 完整 1:1 SVG 纸模与焊接指南，完成 50mm/25.40mm 打印标尺校验与手工实焊验收（回写 `prototype_verified = true`）

---

## 已完成功能与关键文件（阶段 1 ~ 5）

- **工程配置**：`pyproject.toml`（`uv` 管理依赖：`pydantic>=2`、`numpy`、`networkx`、`typer`、`pytest`；已设 `package = false` + `pythonpath = ["."]` 规避 Windows 中文路径 `.pth` 编码问题）。
- **唯一几何与镜像内核**：`perfpilot/geometry_kernel.py`
  - 孔位↔毫米换算（`grid_to_mm` / `mm_to_grid`）、顺时针 0/90/180/270° 旋转、翻书式镜像（`x_back = cols - 1 - x_front, y_back = y_front`）、矩形并集碰撞与线段距离计算。
- **Pydantic v2 核心数据结构**：`perfpilot/models/`
  - `common.py`, `board.py`, `parts.py`, `netlist.py`, `constraints.py`, `layout.py`, `guide.py`, `project.py`
  - 已落实 `AGENTS.md` 3 处修正、全套 4.11 模型不变量校验，以及基于 RFC 8785 + SHA-256 的 `compute_candidate_content_hash`。
- **电赛元件库、网表导入与基准电路**：
  - `perfpilot/library/`（`boards.py`, `footprints.py`, `parts.py`）：淘宝 2×8 / 5×7 / 7×9 / 9×15cm 洞洞板预设，逻辑器件与纯物理封装彻底解耦。
  - `perfpilot/ingestion.py`：支持 JSON / CSV / KiCad `.net`（兼容立创导出）导入、NC 与单脚悬空区分、以及强制核对门禁（支持 `--confirm-verified` / `confirm_verified=True`）。
  - `perfpilot/benchmarks.py`：T1~T5 五套电赛标准电路（含 NE555 对照及 T4 双模式 NetTie）。
- **四层硬门控 DRC 与可配置评分**：`perfpilot/drc/`
  - `grid_state.py`, `checks.py`, `scoring.py`, `evaluator.py`
  - 覆盖几何、双图电气（`conductive_graph` + `component_terminal_graph`）、三档焊接连锡风险与工艺时序检查，严格输出 `pass_clean / pass_with_risk_confirmation / blocked_invalid` 三态结果。
- **自动布局布线求解器**：`perfpilot/solver/`
  - `placement.py`, `router.py`, `engine.py`
  - 支持锁件预检、合法换脚/运放子单元互换、多源 A* 背面裸线/弯脚/背面 30AWG OK 线（控叠层≤2与总高≤1.5mm）/正面绝缘跳线、双模式 NetTie，以及拥挤斥力反馈闭环。
- **1:1 纸模、镜像背视图与焊接指南导出**：`perfpilot/export/`
  - `guide_builder.py`, `svg_renderer.py`, `exporter.py`
  - 依赖 DAG 焊接指南（两段式留脚防堵孔、换脚强制 `format_pin_label` 物理引脚标注、NetTie 显式指引、万用表 `must_be_connected`/`must_not_short` 检查表、`candidate_content_hash` 防过期、硬门控 DRC 拦截 `blocked_invalid` 导出）。
  - 1:1 毫米级正面装配图与翻书式镜像背视图 SVG（严格经 `geometry_kernel` 变换，内置 X/Y 50mm 标尺、10 孔间隔 25.40mm 校验标尺、`TOP-L` 角标、极性镜像符号及“严禁适应页面”警告），支持 `<workspace>/exports/<project_id>/` 沙箱与覆盖策略。
- **本地工程存储、快照回滚与 Schema 迁移**：`perfpilot/storage.py`
  - `.perfproj.json` 原子写盘、乐观版本检查（`RevisionConflictError`）、`.snapshots/` 写前备份与字节级哈希一致回滚、`2.0.0 → 2.1.0 → 2.2.0` 链式迁移（含写前备份、未映射字段保留、风险状态补全与异常原子回滚）以及实焊验收记录 `record_prototype_verification`。
- **Typer 命令行工具**：`perfpilot/cli.py`, `perfpilot/__main__.py`
  - 支持 `uv run python -m perfpilot <import|benchmark|solve|drc|export|migrate|rollback|verify>` 全流程操作。
- **几何内核统一与 DRC 盲区封堵加固**：
  - 所有 2D 几何计算（含线段-矩形相交、线段交点、正交路径展开、离散网格段/区间扫描叠线检测、NumPy 批量矩形重叠与坐标轴计算）已全部统一收归 `perfpilot/geometry_kernel.py`，删除 `placement.py` 私自手写的坐标/矩形函数，切断 `router.py` 对 `drc/checks.py` 的反向依赖。
  - 封堵 3 个 DRC 漏检盲区：长直压缩裸线/弯脚路径先逐格展开再查异网平行连锡（覆盖无裸线连接的异网器件引脚焊盘）与 2~3 格直弯脚跨占孔冲突（`sequence_conflict`）；绝缘线叠层检查改为离散网格段+区间扫描，彻底拦截 3 根共线错位叠线；正式接通 `clearance_keepout_mm`（几何硬拦截+摆件避让）与 `solder_access_zones`（烙铁头可达性预警）。
  - 修复 `tests/test_cli.py` 在 Windows GBK 环境下的 UTF-8 子进程解码问题，并在 `tests/test_drc.py` 与 `tests/test_geometry_kernel.py` 补齐防复发回归测试。

## 测试运行方式

在 `PerfPilot/` 目录下运行：

```powershell
# 日常默认回归（自动跳过 slow 压测）
uv run pytest -v

# 专项压测（30x40 高密度 + 50 组随机网表稳定性）
uv run pytest -m slow -v -s
```

当前 `tests/` 下共 12 个测试文件（总计 63 项测试）：
- 默认回归 `uv run pytest -v`：**61 项全部通过**（`61 passed, 2 deselected in 203.28s`）。
- 专项压测 `uv run pytest -m slow -v -s`：**2 项全部通过**（`2 passed, 61 deselected in 148.70s`；本机环境 AMD64 16 cores / 13.9 GB RAM）：
  - `30×40` 高密度压测（42 器件、85 条真实多端网）：`status=partial`、`time=16.703s`、`unrouted=13`、`software_solderable=False`（无崩溃、诚实返回）。
  - 50 组随机网表稳定性（10～30 器件、全多端网 + CLI 抽检）：`success_rate=100.0% (50/50)`、`partial_rate=0.0%`、`crash_rate=0.0%`、`p50=2.527s`、`p95=2.659s`、`drc_consistency=100.0%`。
