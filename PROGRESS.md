# PerfPilot 开发进度

> 状态记录日期为 2026-12-29。当天已在 `CMD-027` 收口基线上重跑全量默认回归、`-m slow` 专项压测与 6 组求解器基准，结果见“当前验证状态”和“求解器基准记录”。本次没有进行打印或实焊，`prototype_verified` 仍为 `false`，自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过。带有“历史记录”标注的数据早于本轮实测，仅作对照参考。

## 三维度状态总览（实现 / 软件验证 / 实物验证）

| 维度 | 当前状态 | 证据与边界说明 |
| --- | --- | --- |
| **实现** | 本地 CLI 原型核心链路已完整实现 | 覆盖网表导入与人工核对门禁、模拟/数字常用器件库、SA 布局与 PathFinder 布线、四层 DRC（含 `CMD-027` 精细化手焊桥连物理模型）、4 类权威走线单一真相源（实时重建 `physical_segments`）、SVG 纸模、Markdown/JSON 指南（BOM 拆分镀锡铜线与 1 格拖锡连接）与离线 3D 视图 `board_3d.html` |
| **软件验证** | 全量 96 项自动化测试通过 | 2026-12-29 实测默认回归 `94 passed, 2 deselected`（`275.43s`），`-m slow` 压测 `2 passed, 94 deselected`（`153.08s`）；其中 50 组随机压测为固定种子（`20261214..+49`）随机回归样本，不代表独立真实 EDA 泛化证明 |
| **实物验证** | `prototype_verified = false`（未完成） | 1:1 纸模打印比例校准、实焊样机、通断与上电验收与同学独立试用均尚未开展（3D 视图已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）；自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过 |

## 当前阶段

| 项目 | 状态 |
| --- | --- |
| 本地 CLI、网表导入、工程存储 | 已实现原型 |
| 布局、布线、DRC 与启发式评分 | 已实现原型 |
| SVG 纸模、Markdown/JSON 焊接指南与离线 3D 视图（`board_3d.html`） | 已实现（软件导出，未完成实机手感与实焊验收） |
| 标准导出流程中的离线交互式 HTML 焊台（`soldering_bench.html`） | 未实现 |
| perfsketch YAML 与 Protel .tel 输入 | 未实现 |
| T2/T3 打印比例检查及实物焊接 | 未完成，属于 V1.0 收口条件 |
| 学生首次使用与复用意愿验证 | 未记录 |

## 已实现能力

- Python 3.11+、uv 管理依赖，命令入口为 python -m perfpilot
- JSON、CSV、KiCad 风格 .net 网表导入，含器件映射和人工核对门禁
- 常用洞洞板、器件和封装模型（含 2026-12-26/27 扩充的模拟器件库：`ic_lm311` 比较器、`ic_opa2140` 精密运放等）
- 导入器防错增强（2026-12-26/27）：KiCad `.net` 中 SMD 封装与同型号/复用 IC 映射强制进入人工核对门禁，修复 `RV` 电位器前缀识别
- 四层 DRC 和基于规则的候选评分；正式导出阶段启用实时 DRC 门禁，并以 4 类原始走线作为几何单一真相源（DRC 与导出实时重建派生 `physical_segments`）；`CMD-027` 精细化手焊桥连物理模型区分未上锡 0.5mm 银线短直穿与真实焊点/拖锡/3 格长并行风险
- 模拟退火布局、PathFinder 协商拥塞布线以及相关启发式优化（2026-12-26/27 增强：多级模拟电路方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度布线能力恢复及压测能力/预算防线；`CMD-027` 增强：中小板紧凑占板面积与卧式阻容搭桥优化、安全 1 格 `solder_bridge` 拖锡连接）
- .perfproj.json 工程保存、revision 检查、快照、迁移和回滚
- 正面/镜像背面 1:1 SVG、Markdown 焊接指南、JSON 指南数据（`CMD-027` BOM 拆分统计「背面镀锡铜线」与「背面 1 格拖锡连接」），以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与背面银包铜线/背面弯脚/正面跨线四类线材展示、多弯/微折正面跨线自动呈现为正面杜邦飞线、顶栏 X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面轨道翻转动画与严格排除 advisory/info 的 3D DRC 风险锥过滤；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线约束（正面跨线不得跨越任何器件本体与焊盘，禁止 2.5D 叠放/模块下穿线；正面跨线写实化：优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）
- T1 至 T6 合成基准电路及测试矩阵

这些能力属于软件实现记录。它们尚未证明每类器件和每种板型都能按输出结果顺利焊接。

## 未完成事项

1. 对 T2（NE5532 运放滤波板）和 T3（STM32 加 OLED 模块板）导出的纸模进行 1:1 打印，测量 X/Y 校准标尺。
2. 按焊接指南完成实物样机，记录器件、线材、板型、工具、耗时、失败点、返工和通断/上电结果。
3. 让未参与开发的同学独立完成一次流程，观察导入映射、镜像理解和焊接步骤中的困惑。
4. 持续维护 T1–T4 基准结果与工程文件（如 `projects/t2.perfproj.json`、`projects/t3.perfproj.json`）的同步，并按实焊反馈校准启发式约束。
5. 再评估交互焊台、草图输入、.tel 导入和图形界面的优先级。

在完成第 1、2 项之前，不应将 prototype_verified 标记为 true。

## 当前验证状态

2026-12-29 在软件收口基线（`CMD-027`，含精细化手焊桥连物理模型区分未上锡 0.5mm 银线短直穿与真实焊点/拖锡/3 格长并行风险、中小板紧凑占板面积与卧式阻容搭桥、安全 1 格 `solder_bridge` 拖锡连接与 BOM 分离统计）上完成以下自动化验证（自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过，也不代表桌面浏览器实机手感验收通过）：

1. **全量默认回归**：
   - 命令：`uv run pytest -v --tb=short`（退出码：`0`）
   - 结果：`94 passed, 0 failed, 2 deselected`，耗时 `275.43s`（0:04:35）。
   - 说明：当前测试集共 96 项，默认选择 94 项，跳过 2 项 `slow` 压测；软件默认回归全绿。
2. **专项压测（`-m slow`）**：
   - 命令：`uv run pytest -m slow -v -s`（退出码：`0`）
   - 结果：`2 passed, 0 failed, 94 deselected`，耗时 `153.08s`（0:02:33）。
   - `tests/test_matrix_stress.py::test_cat2_high_density_30x40_stress`：PASSED，`[Cat2 30x40] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | status=partial time=17.547s drc=False unrouted=7 score=None`。
   - `tests/test_matrix_stress.py::test_cat7_random_50_circuits_stability`：PASSED，`[Cat7 50-Random] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | success_rate=96.0% (48/50) partial_rate=4.0% (2/50) failed=0/50 crash_rate=0.0% p50=2.235s p95=3.386s drc_consistency=100.0%`。该统计为固定种子（`20261214..+49`）随机回归样本下的合成网表结果，不作为独立真实 EDA 泛化证明或用户采用意愿依据。

### 历史记录（旧测试记录）

- **2026-12-27 CMD-024 基线**：默认回归 `91 passed, 0 failed, 2 deselected`（`303.62s`，总计 93 项）；`-m slow` 专项压测 `2 passed, 0 failed, 91 deselected`（`155.94s`，30×40 `partial` `unrouted=6` `13.984s`，50 组随机 `100.0% (50/50)`、`partial_rate=0.0%`、`p50=2.570s`、`p95=3.230s`、`drc_consistency=100.0%`）。

- **2026-12-25 CMD-015 基线**：默认回归 `81 passed, 0 failed, 2 deselected`（`285.76s`，总计 83 项）；`-m slow` 专项压测 `2 passed, 0 failed, 81 deselected`（`150.77s`，30×40 `partial` `unrouted=8` `13.889s`，50 组随机 `100.0% (50/50)`、`p50=2.535s`、`p95=3.255s`、`drc_consistency=100.0%`）；4 份 3D 预览导出（`preview-t1` 0 风险锥 / 4 提示、`preview-t2` 0 风险锥 / 23 提示、`preview-t3` 1 风险锥 / 28 提示、`preview-t4-res` 2 风险锥 / 43 提示）零外链且内联 `<script>` 通过 `node --check`。

- **2026-12-25 CMD-012+CMD-013 基线**：默认回归 `79 passed, 0 failed, 2 deselected`（`259.31s`，总计 81 项）；`-m slow` 专项压测 `2 passed, 79 deselected`（`143.33s`，30×40 `partial` `unrouted=7` `10.687s`，50 组随机 `96.0% (48/50)`、`partial_rate=4.0% (2/50)`、`p50=2.459s`、`p95=3.006s`）。

- **2026-12-25 较早基线（CMD-012 平面高墙规则引入前）**：默认回归 `71 passed, 0 failed, 2 deselected`（`209.30s`）；`-m slow` 专项压测 `2 passed, 71 deselected`（`118.35s`，30×40 `partial` `unrouted=4` `15.158s`，50 组随机 `100.0% (50/50)`、`p50=1.796s`、`p95=2.442s`）。
- **2026-12-24 历史记录**：`uv run pytest -v --tb=short` 结果为 `61 passed, 6 failed, 2 deselected`，耗时 `168.85s`（当时测试集共 69 项，默认 67 项；失败集中在导出、求解器评分及 T3/T4 布线，现已全部修复）。
- **更早历史记录**：默认回归 `66 passed, 2 deselected`，专项压测 `2 passed, 61 deselected`；旧 30×40 高密度案例记录为 42 器件、85 条多端网络、`partial`、13 条未布通、`16.703s`；旧 50 组随机网表记录为成功率 100%、p50 `2.527s`、p95 `2.659s`。

## 求解器基准记录

2026-12-29 在 `CMD-027` 收口基线上采用 `solve_project(..., strategy_profile='easy_solder', timeout_sec=15.0)` 实测采集的 6 组求解基准完整指标：

| 基准 | 求解状态 | DRC 状态 | 分数（2026-12-29） | 桥连风险 (`br`) | OK 线 (`ok`) | 正面跨线 (`jp`) | 1 格拖锡 (`sb`) | 占板包围盒 (`bbox`) | 耗时 | 备注 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| T1 | success | pass_clean | 97.32 | 0 | 0 | 0 | 0 | 5x8(40) | 0.34s | `easy_solder`, `timeout_sec=15.0` |
| T2 | success | pass_clean | 88.05 | 0 | 1 | 3 | 3 | 16x11(176) | 13.33s | `easy_solder`, `timeout_sec=15.0` |
| T2_NE555 | success | pass_clean | 95.95 | 0 | 0 | 0 | 0 | 7x6(42) | 5.92s | `easy_solder`, `timeout_sec=15.0` |
| T3 | success | pass_clean | 86.72 | 0 | 0 | 6 | 0 | 20x28(560) | 12.00s | `easy_solder`, `timeout_sec=15.0` |
| T4_res | success | pass_clean | 78.54 | 0 | 0 | 13 | 6 | 27x33(891) | 8.14s | `easy_solder`, `timeout_sec=15.0` |
| T4_pad | success | pass_with_risk_confirmation | 75.88 | 0 | 1 | 17 | 4 | 24x33(792) | 11.56s | `easy_solder`, `timeout_sec=15.0` |

### 历史记录（早期求解器基准）

- **2026-12-27 CMD-024 基线实测（`easy_solder`, `timeout_sec=15.0`）**：`T1=98.98`（`pass_clean`、`br=0`、`jp=0`、`ok=0`、`1.20s`）、`T2=83.17`（`pass_clean`、`br=0`、`jp=6`、`ok=2`、`13.06s`）、`T2_NE555=90.14`（`pass_clean`、`br=0`、`jp=1`、`ok=1`、`6.97s`）、`T3=82.65`（`pass_with_risk_confirmation`、`br=0`、`jp=7`、`ok=4`、`12.39s`）、`T4_res=67.30`（`pass_with_risk_confirmation`、`br=0`、`jp=17`、`ok=9`、`13.95s`）、`T4_pad=59.34`（`pass_with_risk_confirmation`、`br=0`、`jp=23`、`ok=10`、`15.34s`）。
- **2026-12-25 CMD-015 基线实测分数（`easy_solder`）**：`T1=98.00`、`T2=84.10`、`T2_NE555=89.94`、`T3=80.11`、`T4_res=61.14`、`T4_pad=62.46`。

以下为 2026-12-25 CMD-012 基线完整指标表、较早基线（平面高墙规则前）与 2026-12-24 之前历史对照表，已被上表 2026-12-29 最新实测取代，仅留作趋势参考：

```powershell
uv run python -c "import time; from perfpilot.benchmarks import get_benchmark_project, build_t4_mixed_signal_board; from perfpilot.solver import solve_project; cases = [('T1', get_benchmark_project('T1')), ('T2', get_benchmark_project('T2')), ('T2_NE555', get_benchmark_project('T2_NE555')), ('T3', get_benchmark_project('T3')), ('T4_res', build_t4_mixed_signal_board('zero_ohm_resistor')), ('T4_pad', build_t4_mixed_signal_board('single_pad_bridge'))]; [print(f'{name}: status={c.solve_status} drc={c.evaluation.solderability_status} score={c.evaluation.overall_score} bridge={c.evaluation.metrics.routing_solder_bridge_risk_pairs} jp={c.evaluation.metrics.top_jumper_count} ok={c.evaluation.metrics.bottom_ok_wire_count} att={c.evaluation.metrics.max_solder_joint_attachments} dec={c.evaluation.metrics.max_decoupling_dist_grids} t={time.monotonic()-t0:.2f}s') for name, p in cases for t0 in [time.monotonic()] for c in [solve_project(p)]]"
```

| 基准 | 求解状态 | DRC 状态 | 分数（CMD-012） | 桥连风险 | 正面跨线 | 杜邦飞线/OK线 | 最大焊点附着 | 去耦最大距离 | 耗时 | 稳定性备注 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| T1 | success | pass_clean | 98.00 | 0 | 0 | 0 | 2 | 0.0 | 0.67 秒 | CMD-012 默认种子单次实测 |
| T2 | success | pass_clean | 83.39 | 0 | 5 | 2 | 2 | 1.0 | 13.09 秒 | CMD-012 默认种子单次实测 |
| T2_NE555 | success | pass_clean | 90.16 | 0 | 1 | 1 | 2 | 0.0 | 7.01 秒 | CMD-012 默认种子单次实测 |
| T3 | success | pass_with_risk_confirmation | 79.76 | 0 | 10 | 4 | 2 | 0.0 | 12.00 秒 | CMD-012 默认种子单次实测 |
| T4_res | success | pass_with_risk_confirmation | 62.90 | 0 | 19 | 9 | 3 | 0.0 | 12.89 秒 | CMD-012 单次实测 |
| T4_pad | success | pass_with_risk_confirmation | 65.77 | 0 | 15 | 9 | 3 | 0.0 | 13.00 秒 | CMD-012 单次实测 |

### 历史记录（2026-12-25 较早基线与 2026-12-24 前对照）

| 基准 | 2026-12-25 较早基线分数 / 状态 | 2026-12-24 前分数 / 状态 | 2026-12-24 前 OK 线 / 跳线 | 3 次稳定性（历史记录） |
| --- | --- | --- | --- | --- |
| T1 | 97.57 / pass_clean | 95.10 / pass_clean | 0 / 0 | 记录为不退化 |
| T2 | 84.27 / pass_clean | 70.83 / pass_with_risk_confirmation | 2 / 2 | 70.83 / 70.83 / 70.83 |
| T2_NE555 | 88.42 / pass_clean | 81.03 / pass_clean | 2 / 1 | 记录为不退化 |
| T3 | 79.11 / pass_clean | 61.52 / pass_with_risk_confirmation | 4 / 5 | 记录为不退化 |
| T4_res | 64.83 / pass_with_risk_confirmation | 50.42 / pass_with_risk_confirmation | 9 / 9 | 50.42 / 50.42 / 49.52 |
| T4_pad | 61.66 / pass_with_risk_confirmation | 50.96 / pass_with_risk_confirmation | 10 / 8 | 50.96 / 50.96 / 50.96 |
| T5 | — / blocked_invalid | — / blocked_invalid | — | 锁件冲突 |

### 记录差异与边界说明

- `projects/t2.perfproj.json` 与 `projects/t3.perfproj.json` 中保存的历史候选分数（70.45 / 61.52）早于本轮 2026-12-29 实测，需在后续重新导出工程文件时一并刷新。
- 已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行。
- T2/T3 的打印比例校准、实物焊接、通断/上电测试与同学独立试用均未完成，`prototype_verified` 仍为 `false`；软件测试与 DRC 通过不代表实焊通过。

## 泛化与专项策略

求解器根据器件数量等规模特征调整搜索预算。该做法应作为明确的规模启发式维护，不宣传为完全连续、完全不调参的算法。若启发式影响不同规模的策略选择，应通过未参与调参的电路做验证。精确位号或基准编号专属分支不应新增。
