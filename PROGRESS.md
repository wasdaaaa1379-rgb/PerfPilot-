# PerfPilot 开发进度

> 状态记录日期为 2027-01-01。当天已完成 `TestPointPad` 占孔冲突与 Phase 10 测试点混合/直测指引修复、CLI `--nets-csv`、KiCad 2/3 脚极性器件（二极管/LED/电解电容/稳压器/三极管）`(pinfunction ...)` 导入防错、器件库补齐 `ic_lm358` / `pnp_s8550` 与 `LM324` 识别、拆分裸排针同源接口 3～5 格软成对约束（`CMD-036`），以及 MIT `LICENSE` 补齐，并在最新基线上重跑全量默认回归（114 项）；`-m slow` 专项压测（2 项）沿用 2027-01-01 同日历史记录（本轮未重跑），结果见“当前验证状态”。本次没有进行打印或实焊，`prototype_verified` 仍为 `false`，自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过。带有“历史记录”标注的数据早于本轮实测，仅作对照参考。

## 三维度状态总览（实现 / 软件验证 / 实物验证）

| 维度 | 当前状态 | 证据与边界说明 |
| --- | --- | --- |
| **实现** | 本地 CLI 原型核心链路、首块实焊前可信度修复、全局裸排针防短路规则与同源软成对约束及确定性工程 Bug/导入防错修复已实现 | 覆盖网表导入与人工核对门禁（含 CLI `--nets-csv`、KiCad 2/3 脚极性器件（二极管/LED/电解电容/稳压器/三极管）`(pinfunction ...)` 脚序映射与缺失/冲突拦截、`LM358`/`LM324`/常见三极管识别与复用模型提示、混网裸排针按网自动拆分并标记同源 `header_group_id` 与 `--mated-plug` 显式豁免）、模拟/数字常用器件库（含 `ic_lm358` / `pnp_s8550` / `header_1x1` / `conn_header_1p`）、SA 布局与 PathFinder 布线（强制异网裸排针至少间隔 2 空孔 / 中心距 >= 7.62mm，并通过贪心与 SA MST 软成对约束使同源拆分裸排针保持在 3～5 格配对带及共边对齐）、四层 DRC（含 `bare_header_mixed_nets` / `bare_header_insufficient_clearance`、`TestPointPad` 占孔/本体/网络校验与 `dedicated_pin`/`probe_existing_pad` 区分、4 类走线端点/弯脚校验与中间焊点附件统计）、纸模与指南统一行列坐标、全端点导通万用表检查、`verify` 无默认通过与哈希/DRC 绑定、离线 3D 视图 `board_3d.html` 及 MIT `LICENSE` |
| **软件验证** | 全量 116 项自动化测试（默认回归 114 项实测通过；2 项 slow 沿用同日记录） | 2027-01-01 实测默认回归 `114 passed, 2 deselected`（`285.33s`）；`-m slow` 压测沿用 2027-01-01 同日记录 `2 passed, 110 deselected`（`139.56s`，本轮未重跑）；其中 50 组随机压测为固定种子（`20261214..+49`）随机回归样本，不代表独立真实 EDA 泛化证明 |
| **实物验证** | `prototype_verified = false`（未完成） | 1:1 纸模打印比例校准、实焊样机（优先使用未手工改线且 4 颗 `header_1x1` 排针已按 >= 7.62mm 隔孔生成的 `exports/ne555-pwm-auto/`）、通断与上电验收及同学独立试用均尚未开展（3D 视图保留 3D 杜邦胶壳示意外观，并在 3D 界面与文档中注明实物、BOM 与 DRC 按 30AWG OK 细线 0.55 mm 执行）；自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过 |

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
- 常用洞洞板、器件和封装模型（含模拟器件库 `ic_lm311` 比较器、`ic_lm358` 双运放、`ic_opa2140` 精密运放、`ic_lm324` 四运放，以及 `npn_s8050` / `pnp_s8550` 三极管等）
- 导入器防错增强：KiCad `.net` 中 SMD 封装与复用模型映射强制进入人工核对门禁，支持 2/3 脚极性器件（二极管/LED/电解电容/稳压器/三极管）`(pinfunction ...)` 脚序映射与缺失/冲突阻断、`LM358`/`LM324`/常见三极管识别及 `RV` 电位器前缀识别
- 四层 DRC 和基于规则的候选评分；正式导出阶段启用实时 DRC 门禁，并以 4 类原始走线作为几何单一真相源（DRC 与导出实时重建派生 `physical_segments`）；`CMD-027` 精细化手焊桥连物理模型区分未上锡 0.5mm 银线短直穿与真实焊点/拖锡/3 格长并行风险
- 模拟退火布局、PathFinder 协商拥塞布线以及相关启发式优化（2026-12-26/27 增强：多级模拟电路方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度布线能力恢复及压测能力/预算防线；`CMD-027` 增强：中小板紧凑占板面积与卧式阻容搭桥优化、安全 1 格 `solder_bridge` 拖锡连接；`CMD-036` 增强：拆分裸排针按 `header_group_id` 引入 3～5 格 MST 软成对约束与同边对齐，在不削弱异网 >= 7.62mm 防短路底线的前提下便于示波器探头与电源鳄鱼夹成对夹持）
- .perfproj.json 工程保存、revision 检查、快照、迁移和回滚
- 正面/镜像背面 1:1 SVG、Markdown 焊接指南、JSON 指南数据（`CMD-027` BOM 拆分统计「背面镀锡铜线」与「背面 1 格拖锡连接」），以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与背面银包铜线/背面弯脚/正面跨线四类线材展示、多弯/微折正面跨线自动呈现为正面杜邦飞线、顶栏 X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面轨道翻转动画与严格排除 advisory/info 的 3D DRC 风险锥过滤；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线约束（正面跨线不得跨越任何器件本体与焊盘，禁止 2.5D 叠放/模块下穿线；正面跨线写实化：优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）
- T1 至 T6 合成基准电路及测试矩阵

这些能力属于软件实现记录。它们尚未证明每类器件和每种板型都能按输出结果顺利焊接。

## 未完成事项

### 当前首要目标（实物闭环）

1. 使用基于原始 `projects/ne555_pwm_user.netlist.json` 自动拆分裸排针并自动求解且未经手工改线的 `exports/ne555-pwm-auto/`（`cand_easy_solder_scr2`，`pass_clean / 93.45`，4 颗独立 `header_1x1` 排针异网最小间距 4 格 / 3 空孔 / >= 10.16mm）完成 1:1 纸模打印与 `25.40mm` 校验标尺实测。
2. 按焊接指南完成第一块实物样机，记录器件（焊前核对 `C1` 容量、二极管极性、电位器方向）、线材、工具、耗时、卡点、返工与万用表 19 项导通 / 10 项防连锡及上电结果，并用 `verify` 命令记录实测状态。
3. 后续对 T2（NE5532 运放滤波板）和 T3（STM32 加 OLED 模块板）补充打印与实焊验证，并邀请未参与开发的同学独立完成一次流程。

在完成实物打印、焊接与上电验证之前，不应将 `prototype_verified` 标记为 `true`。

### 后续开发计划（暂不与实物验证混做）

1. **输入与导入可靠性（剩余项）**：继续补齐更复杂 KiCad 符号/多单元器件的导入兼容性（2/3 脚极性器件 `(pinfunction ...)` 映射与缺失/冲突拦截、`LM358`/`LM324`/三极管识别及 CLI `--nets-csv` 已完成）。
2. **基准与评估体系**：`T6` 基准定位处置（转为负面用例或替换为可解真实板型）；统一 DRC、求解器与快速估算的评分体系；开展未参与调参电路的求解器泛化与过拟合对照验证。
3. **代码维护与扩展功能**：拆分大型模块（`pathfinder.py`、`placement.py`、`engine.py`、`viewer_3d.py`），在实物反馈后再评估交互焊台、草图输入、`.tel` 导入和图形界面的优先级（`TestPointPad` 占孔冲突与 MIT `LICENSE` 已完成）。

## 当前验证状态

2027-01-01 在完成 `CMD-036`（拆分裸排针同源接口 `header_group_id` 标记及贪心/SA 3～5 格 MST 软成对约束，叠加 `CMD-035` `ic_lm358` 器件库更新）后完成以下自动化验证（自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过，也不代表桌面浏览器实机操作或实焊验收通过）：

1. **全量默认回归**：
   - 命令：`uv run pytest -v --tb=short`（退出码：`0`）
   - 结果：`114 passed, 0 failed, 2 deselected`，耗时 `285.33s`（0:04:45）。
   - 说明：当前测试集共 116 项（较 `CMD-035` 新增 `test_split_bare_header_siblings_stay_paired_within_soft_band_and_safe_clearance` 1 项回归测试，并扩展 `test_split_mixed_bare_headers_and_unsplit_warning_and_mated_plug` 覆盖 `header_group_id`），默认选择 114 项，跳过 2 项 `slow` 压测。
2. **专项压测（`-m slow`，沿用 2027-01-01 同日记录，本轮未重跑）**：
   - 命令：`uv run pytest -m slow -v -s --tb=short`（退出码：`0`）
   - 结果：`2 passed, 0 failed, 110 deselected`，耗时 `139.56s`（0:02:19）。
   - `tests/test_matrix_stress.py::test_cat2_high_density_30x40_stress`：PASSED，`[Cat2 30x40] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | status=partial time=14.112s drc=False unrouted=8 score=None`。
   - `tests/test_matrix_stress.py::test_cat7_random_50_circuits_stability`：PASSED，`[Cat7 50-Random] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | success_rate=100.0% (50/50) partial_rate=0.0% (0/50) failed=0/50 crash_rate=0.0% p50=2.215s p95=3.016s drc_consistency=100.0%`。该统计为固定种子（`20261214..+49`）随机回归样本下的合成网表结果，不作为独立真实 EDA 泛化证明或用户采用意愿依据。

### 历史记录（旧测试记录）

- **2027-01-01 `CMD-035` 基线**：默认回归 `113 passed, 0 failed, 2 deselected`（`246.78s`，总计 115 项）；`-m slow` 压测沿用同日记录 `2 passed, 0 failed, 110 deselected`（`139.56s`）。

- **2026-12-29 全局裸排针防短路规则基线**：默认回归 `107 passed, 0 failed, 2 deselected`（`236.34s`，总计 109 项）；`-m slow` 压测 `2 passed, 0 failed, 107 deselected`（`139.22s`，30×40 `partial unrouted=6 13.181s`，50 组随机 `96.0% (48/50)`、`p50=2.218s`、`p95=3.018s`）。

- **2026-12-29 首块实焊前 4 项可信度修复基线**：默认回归 `102 passed, 0 failed, 2 deselected`（`230.26s`，总计 104 项）；`-m slow` 压测 `2 passed, 0 failed, 102 deselected`（`136.96s`，30×40 `partial unrouted=6 13.072s`，50 组随机 `100.0% (50/50)`、`p50=2.095s`、`p95=2.987s`）。

- **2026-12-29 `CMD-027` 基线**：默认回归 `94 passed, 0 failed, 2 deselected`（`275.43s`，总计 96 项）；`-m slow` 专项压测 `2 passed, 0 failed, 94 deselected`（`153.08s`，30×40 `partial` `unrouted=7` `17.547s`，50 组随机 `96.0% (48/50)`、`partial_rate=4.0%`、`p50=2.235s`、`p95=3.386s`、`drc_consistency=100.0%`）。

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
