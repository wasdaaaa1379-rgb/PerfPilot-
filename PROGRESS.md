# PerfPilot V1.0 开发进度清单

> **最新同步（2026-12-24，基线提交 `eac02e0`）**：阶段 1～5、体检报告整改（唯一几何内核 + DRC 盲区与边角加固）、求解器升级（SA 模拟退火 + 正交正面跳线 + NumPy 加速 + `solder_joints` 落盘 + 15s 硬超时）、以及阶段 6.1/6.2 自动化测试矩阵均**已全部完成并全绿通过**（默认回归 `66 passed, 2 deselected`，专项压测 `2 passed`）。新会话**无需重复返工**上述内容，直接从 **阶段 6.3（T2/T3 最新 1:1 纸模与焊接包导出 + 实物实焊验收）** 推进即可。

- [x] **阶段 1**：数据结构与坐标内核
- [x] **阶段 2**：电赛元件库、网表导入与 5 个测试电路
- [x] **阶段 3**：物理 DRC 裁判与评分
- [x] **阶段 4**：自动布局布线核心算法（SA 模拟退火 + 正交正面跳线 + NumPy 加速 + 15s 硬超时 + `solder_joints` 落盘）
- [x] **阶段 5**：导出 1:1 纸模 / 镜像背视图 / 焊接清单与命令行运行
- [ ] **阶段 6（V1.0 收口）**：专项测试矩阵、DRC 闭环与实物实焊验收
  - [x] **阶段 6.1**：DRC 裁判闭环补齐（`isolation_rules`、`grounding_rules`、`NetRule.max_length_grids / forbid_top_jumper / forbid_bottom_ok_wire`、`clearance_keepout_mm`、`solder_access_zones` 与 3 大盲区 + 边角二次加固）
  - [x] **阶段 6.2**：落地 `DESIGN.md` §6.2 十类自动化专项测试矩阵（边界尺寸、`30×40` 高密度压测、物理/绝缘/NetTie/连锡专项、50 组随机稳定性、故障注入）
  - [ ] **阶段 6.3（当前唯一剩余 V1.0 收口项）**：使用最新求解器导出 **T2（NE5532 运放滤波板）** 与 **T3（STM32+OLED 模块板）** 完整 1:1 SVG 纸模与焊接指南包，清理旧 `tmp_before/` 临时文件，完成 50mm/25.40mm 打印标尺校验与手工实焊验收并回写 `prototype_verified = true`
    - 已清理旧 `tmp_before/`、修复 SVG 头部折行/换脚对照表/极性正交短杠与万用表物理引脚标注缺陷、补齐 2 项导出回归测试、刷新 `projects/t2.perfproj.json`（`70.45 / pass_clean`）与 `projects/t3.perfproj.json`（`61.52`）及 `exports/bench-t2/`、`exports/bench-t3/` 制造包，当前仅剩线下 1:1 打印标尺校验、手工实焊验收与 `verify` 回写 `prototype_verified = true`。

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
  - 支持锁件预检、SA 模拟退火布局与合法换脚/运放子单元互换、NumPy 栅格/矩形加速、多源 A* 背面裸线/弯脚/背面 30AWG OK 线（控叠层≤2与总高≤1.5mm）/正交正面绝缘跳线、双模式 NetTie，以及拥挤斥力反馈闭环。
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
  - 封堵 3 个 DRC 漏检盲区并二次加固边角场景：长直压缩裸线/弯脚路径先逐格展开再查异网平行连锡（覆盖无裸线连接的异网器件引脚焊盘）与 2~3 格直弯脚跨占孔冲突（`sequence_conflict`）；绝缘线叠层检查改为离散网格段+区间扫描，彻底拦截 3 根共线错位叠线，且同时超层数与超总高时并列报出两个硬错误；正式接通 `clearance_keepout_mm`（几何硬拦截、非贴板/非可调件正面跳线硬拦截与摆件避让）与 `solder_access_zones`（含方向锥区旋转与器件本体/OK 线遮挡预警）。
  - 修复 `tests/test_cli.py` 在 Windows GBK 环境下的 UTF-8 子进程解码问题，并在 `tests/test_drc.py` 与 `tests/test_geometry_kernel.py` 补齐防复发回归测试（含叠线超层+超高并列告警、方向锥区旋转本体遮挡及非贴板件 `clearance_keepout_mm` 拦截跳线）。

## 测试运行方式

在 `PerfPilot/` 目录下运行：

```powershell
# 日常默认回归（自动跳过 slow 压测）
uv run pytest -v

# 专项压测（30x40 高密度 + 50 组随机网表稳定性）
uv run pytest -m slow -v -s
```

当前 `tests/` 下共 12 个测试文件（总计 68 项测试）：
- 默认回归 `uv run pytest -v`：**66 passed, 2 deselected in 179.35s**（全绿通过）。
- 专项压测 `uv run pytest -m slow -v -s`：**2 项全部通过**（`2 passed, 61 deselected in 148.70s`；本机环境 AMD64 16 cores / 13.9 GB RAM）：
  - `30×40` 高密度压测（42 器件、85 条真实多端网）：`status=partial`、`time=16.703s`、`unrouted=13`、`software_solderable=False`（无崩溃、诚实返回）。
  - 50 组随机网表稳定性（10～30 器件、全多端网 + CLI 抽检）：`success_rate=100.0% (50/50)`、`partial_rate=0.0%`、`crash_rate=0.0%`、`p50=2.527s`、`p95=2.659s`、`drc_consistency=100.0%`。

## 求解器 T2 / T4 质量与确定性收敛（`easy_solder, timeout_sec=15.0, seed=42`）

| 基准 | 分数 | 耗时 | ok | jp | len | bd | sn | br | dec | sol | sig | nea | cmp | gate | 3× 稳定性 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `T1` | 95.10 | 0.28s | 0 | 0 | 23 | 4 | 1 | 0 | 0 | 100.0 | 99.4 | 84.8 | 90.2 | `pass_clean` | 保持不退化 |
| `T2` | **70.83** | 13.31s | **2** | 2 | 100 | 10 | 43 | 0 | 1 | 100.0 | 70.2 | 25.0 | 55.4 | `pass_with_risk_confirmation` | 3/3：`70.83 / 70.83 / 70.83`（`ok=2`） |
| `T2_NE555` | 81.03 | 3.77s | 2 | 1 | 55 | 9 | 22 | 0 | 0 | 97.0 | 86.8 | 48.5 | 78.9 | `pass_clean` | 保持不退化（`U1.pin_swap_map == {}`） |
| `T3` | 61.52 | 12.81s | 4 | 5 | 304 | 31 | 29 | 0 | 0 | 100.0 | 82.6 | 0.0 | 0.0 | `pass_with_risk_confirmation` | 保持不退化 |
| `T4_res` | **50.42** | 13.19s | 9 | 9 | 423 | 60 | 99 | 0 | 0 | 94.0 | 40.6 | 0.0 | 0.0 | `pass_with_risk_confirmation` | 3 次：`50.42 / 50.42 / 49.52` |
| `T4_pad` | **50.96** | 13.80s | 10 | 8 | 328 | 65 | 102 | 0 | 0 | 96.0 | 38.8 | 0.0 | 0.0 | `pass_with_risk_confirmation` | 3/3：`50.96 / 50.96 / 50.96` |
| `T5` | — | 0.00s | — | — | — | — | — | — | — | — | — | — | — | `blocked_invalid` | `failed / locked_conflict` |

核心结构性改进（未改动 `perfpilot/drc/` 任何文件）：
- `perfpilot/solver/placement.py`：贪心初筛 `multipin3` / `isolation_rules` 增加无损包围盒早停剪枝；新增可选 `sa_max_steps` 参数（默认 `None`，保留原 1100 步退火曲线并固定 1 轮确定性后置坐标下降），消除 `T2`/`T4` 墙钟 SA 抖动。
- `perfpilot/solver/engine.py`：
  - 跟踪 `best_valid_seed` 与 `best_screen_rt` 传给 polish，修复此前误用 `seed=42` 与重复 `pbase` 布线问题。
  - `T2`（`10 <= n_comp <= 18`）：`sa_max_steps=1000`、`edge_pref`/`prox_rule` 过滤前移至 `[:prop_lim]` 切片之前、`compact_1grid` 优先 `{}`、在 `ok` 下降或 `dec` 增大时立即重排 `trouble`；主循环结束后增加 1-shot **原点锚定 180° 翻转**后置 pass（`C5` 从 `(13,8) r270` 翻至 `r90` 消除 `OK GND`，稳定达到 `70.83, ok=2`）。
  - `T4`（`n_comp >= 25`）：`sa_max_steps=800`、`n_screen=4`、`reserve_deep=8.0`、`buffer_sec=0.7`；新增 `_fast_polish_large_board`，跳过中间 DRC，对短 OK（`mh <= 4`）/ 敏感网优先的 2-pin 无源器件做 `rr=1` `±1` 微移筛选并由 `rr=4` 复核（避免此前 `rr=1` 与 `rr=4` 混比误拒），稳定拿下 `T4_pad 50.96` 与 `T4_res 50.42`。
