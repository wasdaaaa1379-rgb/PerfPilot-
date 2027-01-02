# PerfPilot 开发进度

> 状态记录日期为 2027-01-02。本轮在阶段 10B（`10B-1`~`10B-4`，`CMD-053`~`CMD-057`）之后，完成了 **`CMD-059` 只读消融诊断与 `CMD-060` 通用换脚内联去重修复**：在 `perfpilot/solver/placement.py` 与 `perfpilot/solver/engine.py` 中基于物理引脚有效网络签名（沿 `part.internal_shorted_pin_groups` 传播，与 `grid_state.py` / `pathfinder.py` 语义一致）对 `_candidate_pin_swaps` 做内联去重（`pin_net_map=None` 时保持全量合法枚举以兼容单测与 Web 检查器），并补齐 `place_components` 热启动与 `_polish_placement_by_routing` 的物理网络签名等价匹配，新增 3 项确定性单元测试。当前测试集共 184 项（较阶段 10B 新增 3 项换脚去重与热启动单测），本轮在最新代码上实跑定向测试（62 项，`150.91s`）、15 块电路固定回归 `-m generalization`（`1 passed`，`190.39s`，`15/15` 软件可焊、`12/15 pass_clean`、全部 15 题 `br_risk=0`，其中 `G12` 恢复为 `pass_clean / 76.06 / br=0 / ok=0`）、专项压测 `-m slow`（`2 passed`，`148.53s`）与全量默认回归（`181 passed, 0 failed, 3 deselected`，`393.41s`）均以退出码 0 通过。本次没有进行打印或实焊，`prototype_verified` 仍为 `false`，自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过。带有“历史记录”标注的数据早于本轮实测，仅作对照参考。

## 三维度状态总览（实现 / 软件验证 / 实物验证）

| 维度 | 当前状态 | 证据与边界说明 |
| --- | --- | --- |
| **实现** | 本地 CLI 原型核心链路、**阶段 10A 本地可视化 Web 工作台**与**阶段 10B 半自动交互式布局与布线工作台**（`10B-1`~`10B-4`，零新增第三方依赖、零外链原生 HTML/CSS/JS）、首块实焊前可信度修复、全局裸排针防短路规则与同源软成对约束、通用 `solder_access_zones` 烙铁可达区本体遮挡感知、阶段 9/9.1 KiCad 复杂符号/多单元器件导入增强与结构性错误硬门禁、常用直插器件库扩充、`ic_74hc00` 门内+整门换脚组合、`T1..T4` 可解与 `T5/T6` 负面基准矩阵、15 块固定回归评测集及统一评分单一真相源已实现 | 覆盖 CLI 与本地 Web 工作台（`perfpilot/web/` + `perfpilot/solver/interactive_edit.py` + `perfpilot/solver/route_invalidation.py`：`WorkbenchService` + `ThreadingHTTPServer` + 零外链静态工作台 `editor.js`/`app.js`，提供网表导入、工程打开/原子保存与 `.snapshots/` 备份、逐项人工核对与显式器件替换、板型/策略求解、2D 正/背面 1:1 SVG 与离线 3D 预览、DRC 孔位高亮定位、5 份正式资料硬门禁导出，以及阶段 10B 半自动交互能力：`LockedPlacement.pin_swap_map` 闭环、4 类走线失效与实时 Prim 飞线、增量局部重布与 `409` 代际防覆盖、Copy-on-Edit 与原自动候选无损保留、正面 2D 拖拽/旋转/1 格微调/变体/换脚/锁定/Undo-Redo 与手工 4 类走线增删微调；交互式分步焊台与既有核心模块大规模重构仍暂缓）、网表导入与人工核对门禁、常用直插器件与封装库、SA 布局与 PathFinder 布线、四层 DRC 与统一评分体系、15 块电路固定回归评测集、离线 3D 视图 `board_3d.html` 及 MIT `LICENSE` |
| **软件验证** | 全量默认回归（181 项）+ 定向测试（62 项）+ 15 块固定回归 `-m generalization`（1 项）+ 专项压测 `-m slow`（2 项）本轮均以退出码 0 通过 | 2027-01-02 `CMD-060` 实测：定向测试（`test_solver.py`、`test_drc.py`、`test_locked_pin_swap.py`、`test_web_interactive_api.py`）`62 passed, 0 failed`（`150.91s`）；15 块电路固定回归 `uv run pytest -m generalization -v -s --tb=short` `1 passed, 183 deselected`（`190.39s`，输出至 `exports/generalization-runs/20270102-093447-26672/`，未覆盖 `exports/generalization-baseline/`；`15/15` 软件可焊、`12/15 pass_clean`、`3/15 pass_with_risk_confirmation`、全部 15 题 `br_risk=0`，`G12` 为 `pass_clean / 76.06 / br=0 / ok=0`）；专项压测 `uv run pytest -m slow -v -s --tb=short` `2 passed, 182 deselected`（`148.53s`，30×40 `partial / 15.973s / unrouted=1`，50 组固定种子随机 `96.0% (48/50)`、`p50=2.462s`、`p95=3.150s`、`drc_consistency=100.0%`）；全量默认回归 `uv run pytest -v --tb=short` `181 passed, 0 failed, 3 deselected`（`393.41s`，总测试集 184 项）；浏览器 UI 未在本轮重跑（沿用阶段 `10B-3`/`10B-4` 同日实测记录） |
| **实物验证** | `prototype_verified = false`（未完成） | 1:1 纸模打印比例校准、实焊样机（优先使用未手工改线且 4 颗 `header_1x1` 排针已按 >= 7.62mm 隔孔生成的 `exports/ne555-pwm-auto/`）、通断与上电验收及同学独立试用均尚未开展（3D 视图保留 3D 杜邦胶壳示意外观，并在 3D 界面与文档中注明实物、BOM 与 DRC 按 30AWG OK 细线 0.55 mm 执行）；自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过 |

## 当前阶段

| 项目 | 状态 |
| --- | --- |
| 本地 CLI、网表导入、工程存储 | 已实现原型 |
| 本地可视化 Web 工作台与半自动交互式布局/布线编辑（`python -m perfpilot web`，阶段 10A + 10B，零新增第三方依赖、零外链） | 已实现原型（含拖拽/旋转/变体/换脚/锁定、实时飞线、增量局部重布、手工 4 类走线增删微调与 Undo/Redo；`10B-3` 5 项与 `10B-4` 4 项真实 Chromium 闭环验收已通过） |
| 布局、布线、DRC 与启发式评分 | 已实现原型 |
| SVG 纸模、Markdown/JSON 焊接指南与离线 3D 视图（`board_3d.html`） | 已实现（软件导出，未完成实机手感与实焊验收） |
| 标准导出流程中的离线交互式 HTML 焊台（`soldering_bench.html`） | 未实现 |
| perfsketch YAML 与 Protel .tel 输入 | 未实现 |
| T2/T3 打印比例检查及实物焊接 | 未完成，属于 V1.0 收口条件 |
| 学生首次使用与复用意愿验证 | 未记录 |

## 已实现能力

- Python 3.11+、uv 管理依赖，命令入口为 `python -m perfpilot`（含 `web` 子命令启动本地可视化工作台 `uv run python -m perfpilot web`，零新增第三方依赖、默认仅监听 `127.0.0.1`、静态页面零外链）
- JSON、CSV、KiCad 风格 .net 网表导入，含器件映射和人工核对门禁
- 常用洞洞板、器件和封装模型（含 `axial_diode_do41` 封装，模拟/逻辑器件库 `ic_lm311` 比较器、`ic_lm358`/`ic_tl072`/`ic_opa2140` 双运放、`ic_lm393` 双比较器、`ic_lm324` 四运放、`ic_74hc00` 四 2 输入与非门，稳压器 `reg_lm317`，二极管 `diode_1n4007`/`diode_1n5819`，以及 `npn_s8050`/`pnp_s8550` 三极管与 `nmos_2n7000`/`nmos_irfz44n` MOSFET 等）
- 导入器防错增强：KiCad `.net` 中 SMD 封装与复用模型映射强制进入人工核对门禁，支持 `(libsource ...)` 符号识别与 `1x5`/`1x8` 排针推断、类型/型号/封装独立解析与交叉校验（阻值如 `7400` 不触发 IC 识别、SMD 二极管如 `SS14 / Diode_SMD:D_SMA` 保留二极管类别、值与符号冲突触发 `unc_model_conflict_*`）、结构性硬错误（`unc_missing_power_unit_*`、`unc_multi_unit_conflict_*`、`unc_model_conflict_*`）与人工确认项分离且不可被 `--confirm-verified` 绕过、有源 IC 单脚悬空电源网（`unc_floating_supply_*`）需显式 `--external-supply-net` / `external_supply_confirmed=True`、二端按键映射到四脚 `tact_switch_6x6` 时跨触点组映射并将多余脚标为 `nc_pins`、多单元 IC（如 `U1A`/`U1B`/`U1C` 或 `U1.1`/`U1.2`）按位号前缀收集后跨单元合并与引脚/混合型号冲突拦截、未用子单元自动归入 `nc_pins`、2/3 脚极性器件（二极管/LED/电解电容/稳压器含 `LM317`/BJT 与 MOSFET）`(pinfunction ...)` 脚序映射与缺失/冲突阻断，以及 `RV` 电位器前缀识别；BOM 保留原型号并明确标注替代模型与 SMD 转接说明
- 四层 DRC 和基于规则的统一候选评分（`CMD-040` 将 DRC 正式评分、求解器快速估值与候选排序统一收口至 `perfpilot/drc/scoring.py` 单一真相源，`ScoreMetrics` 补齐多弯正面跨线/裸线弯折与微折/包围盒格面积 4 项向后兼容字段并接入 `ScoringConfig` 联动）；正式导出阶段启用实时 DRC 与结构性错误门禁，并以 4 类原始走线作为几何单一真相源（DRC、评分与导出均忽略过期 `physical_segments`）；`CMD-027` 精细化手焊桥连物理模型区分未上锡 0.5mm 银线短直穿与真实焊点/拖锡/3 格长并行风险
- 模拟退火布局、PathFinder 协商拥塞布线以及相关启发式优化（2026-12-26/27 增强：多级模拟电路方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度布线能力恢复及压测能力/预算防线；`CMD-027` 增强：中小板紧凑占板面积与卧式阻容搭桥优化、安全 1 格 `solder_bridge` 拖锡连接；`CMD-036` 增强：拆分裸排针按 `header_group_id` 引入 3～5 格 MST 软成对约束与同边对齐，在不削弱异网 >= 7.62mm 防短路底线的前提下便于示波器探头与电源鳄鱼夹成对夹持；`CMD-038` 增强：`_polish_placement_by_routing` 与 `solve_project` 衔接处补齐 `header_group_id` 感知，防拉散并可主动拉回起始间距 > 5 格的同源拆分裸排针；`CMD-044` 增强：在 `placement.py`（贪心 2D bitboard 空间索引、SA 增量更新与末尾局部打磨）和 `engine.py`（候选排序键、打磨触发、故障排序、防退化护栏与豁免预跳过）补齐基于 `solder_access_zone_blocked_by_rect_mm` 的通用器件本体遮挡感知，零电路/位号特例；`CMD-047` 增强：`ic_74hc00` 支持门内输入交换与整门交换组合枚举与校验，合法候选数由 24 增至 64；`CMD-060` 增强：`_candidate_pin_swaps` 新增可选 `pin_net_map` 参数，基于物理引脚有效网络签名（沿 `part.internal_shorted_pin_groups` 传播）在 `max_candidates` 截断前内联去重，并在 `place_components` 热启动与 `_polish_placement_by_routing` 接入等价签名匹配，消除内部短接组内与空闲子单元间的物理冗余换脚，同时 `pin_net_map=None` 保持全量合法枚举兼容）
- .perfproj.json 工程保存、revision 检查、快照、迁移和回滚
- 正面/镜像背面 1:1 SVG、Markdown 焊接指南、JSON 指南数据（`CMD-027` BOM 拆分统计「背面镀锡铜线」与「背面 1 格拖锡连接」），以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与背面银包铜线/背面弯脚/正面跨线四类线材展示、多弯/微折正面跨线自动呈现为正面杜邦飞线、顶栏 X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面轨道翻转动画与严格排除 advisory/info 的 3D DRC 风险锥过滤；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线约束（正面跨线不得跨越任何器件本体与焊盘，禁止 2.5D 叠放/模块下穿线；正面跨线写实化：优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）
- 合成基准电路及测试矩阵：`T1..T4`（含 `T2_NE555`）可解基准 + `T5`（`locked_conflict`）/ `T6`（`board_overflow` / 禁 2.5D 排母下藏件守卫）负面基准（`CMD-039` 补齐 `BENCHMARK_ROLES` 元数据、CLI 说明及端到端阻断导出回归测试）

这些能力属于软件实现记录。它们尚未证明每类器件和每种板型都能按输出结果顺利焊接。

## 未完成事项

### 当前首要目标（实物闭环）

1. 使用基于原始 `projects/ne555_pwm_user.netlist.json` 自动拆分裸排针并自动求解且未经手工改线的 `exports/ne555-pwm-auto/`（`cand_easy_solder_scr2`，`pass_clean / 93.45`，4 颗独立 `header_1x1` 排针异网最小间距 4 格 / 3 空孔 / >= 10.16mm）完成 1:1 纸模打印与 `25.40mm` 校验标尺实测。
2. 按焊接指南完成第一块实物样机，记录器件（焊前核对 `C1` 容量、二极管极性、电位器方向）、线材、工具、耗时、卡点、返工与万用表 19 项导通 / 10 项防连锡及上电结果，并用 `verify` 命令记录实测状态。
3. 后续对 T2（NE5532 运放滤波板）和 T3（STM32 加 OLED 模块板）补充打印与实焊验证，并邀请未参与开发的同学独立完成一次流程。

在完成实物打印、焊接与上电验证之前，不应将 `prototype_verified` 标记为 `true`。

### 后续开发计划（暂不与实物验证混做）

1. **输入与导入可靠性（阶段 9 / 9.1 已落地主体增强与审查修复）**：已完成 KiCad `(libsource ...)` 符号识别、多单元 IC 按位号前缀收集/合并与引脚及混合型号冲突拦截、未用子单元 `nc_pins`、结构性硬错误（`unc_missing_power_unit_*` / `unc_multi_unit_conflict_*` / `unc_model_conflict_*`）与人工确认项分离且不可被 `--confirm-verified` 跳过、类型/型号/封装独立解析与交叉校验（含 BOM 原型号保留与替代模型/SMD 转接说明）、二端按键跨触点组映射、有源 IC 单脚悬空电源网显式外部供电确认、2/3 脚极性器件（含 `LM317` 与 MOSFET）`(pinfunction ...)` 映射与缺失/冲突阻断、8 颗常用直插器件与 `axial_diode_do41` 封装扩充及 CLI `--nets-csv`；后续按真实 KiCad 导出反馈按需补充更多变体与器件。
2. **基准与评估体系（阶段 8A/8B 及 9.1 固定回归收口）**：已完成阶段 8A 既有 3 块真实工程兼容性复核（`CMD-042`）、阶段 8B 15 块电路评测集建设与盲测（`CMD-043`）、`solder_access_zones` 通用本体遮挡感知（`CMD-044`）及阶段 9.1 独立运行目录（`exports/generalization-runs/<run_id>/`）与回归下限断言（`CMD-047`）。15 块电路已转作固定回归集，后续独立泛化评估需另留全新外部网表。
3. **阶段 10A & 10B（本地可视化 Web 工作台与半自动交互式布局/布线，`CMD-050`~`CMD-057` 已完成主体实现）**：已落地 `perfpilot/web/`、`perfpilot/solver/interactive_edit.py` 与 `perfpilot/solver/route_invalidation.py`，覆盖网表导入、工程管理、器件与脚序逐项核对、板型与策略求解、2D SVG/3D 预览、DRC 风险定位、5 份正式资料导出，以及半自动交互编辑闭环（`LockedPlacement.pin_swap_map`、4 类走线失效与实时飞线、增量局部重布与 `409` 代际防覆盖、正面 2D 拖拽/旋转/微调/变体/换脚/锁定/Undo-Redo 与手工 4 类走线微调），所有入口复用现有门禁/DRC/导出逻辑且页面不自动批量确认；交互式分步焊台与既有核心模块大规模重构仍暂缓。

## 当前验证状态

2027-01-02 在完成 **`CMD-059` 只读消融定位与 `CMD-060` 基于物理引脚有效网络签名（含 `internal_shorted_pin_groups` 传播）的 `_candidate_pin_swaps` 内联去重与热启动/打磨等价匹配修复**（较阶段 10B 新增 3 项确定性单元测试，总测试集 184 项）后，当前自动化验证状态如下（自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过）：

1. **定向回归测试（`CMD-060`，本轮实跑）**：
   - 命令：`uv run pytest tests/test_solver.py tests/test_drc.py tests/test_locked_pin_swap.py tests/test_web_interactive_api.py -v --tb=short`（退出码：`0`）
   - 结果：`62 passed, 0 failed, 0 deselected`，耗时 `150.91s`（0:02:30）。涵盖新增 3 项换脚内联去重、无极性器件回归保护与热启动签名匹配单测，以及 `ic_74hc00` 64 组合、锁定换脚、四层 DRC 与 Web 交互 API 测试。
2. **15 块电路固定回归（`-m generalization`，`CMD-060` 本轮实跑）**：
   - 命令：`uv run pytest -m generalization -v -s --tb=short`（退出码：`0`）
   - 结果：`1 passed, 0 failed, 183 deselected`，耗时 `190.39s`（0:03:10）；报告输出至 `exports/generalization-runs/20270102-093447-26672/`，`exports/generalization-baseline/` 修改时间未变（`2027/1/2 12:07:43`）。
   - 汇总指标：`software_solderable = 15/15 (100.0%)`、`pass_clean = 12/15 (80.0%)`、`pass_with_risk_confirmation = 3/15 (20.0%)`（`G03`: `84.39` / `solder_joint_at_limit×1`；`G09`: `87.41` / `solder_joint_at_limit×3`；`G14`: `83.08` / `solder_joint_at_limit×1`）、`blocked_invalid = 0/15`、`0` 崩溃、`solder_access_blocked = 0`、全部 15 题 `routing_solder_bridge_risk = 0`、DRC/导出门禁一致性 `15/15 (100.0%)`、单板耗时 `mean=12.33s`（`median=13.07s`、`p95=13.92s`）。说明：该 15 块电路已转作固定回归集并附加回归下限断言，其中 `G09`/`G14` 在时间预算下仍有轻微候选波动。
   - **已关闭已知问题（原 `G12` 桥连风险退化，`CMD-059` 定位 + `CMD-060` 修复复测）**：
     - 根因（`CMD-059` 受控消融证实）：阶段 9.1（`ed7f522`）放开 `_candidate_pin_swaps` 中与 `swappable_subunits` 交叠的 `swappable_pin_groups` 后，带有 `internal_shorted_pin_groups=[['1','2'],['3','4']]` 的 `switch_tact` 候选换脚由 2 增至 7，其中 5 个仅在内部短接组内互换、对布线/DRC 物理等价，但改变了布局线长计算与 SA 采样空间，确定性偏移了 `G12` `scr1`/`scr2` 布局轨迹并触发 `ok > best_raw_ok + 1` 预过滤，最终留下 `scr5`（`68.91 / br=1`）。
     - 修复后实测（`CMD-060`）：`G12` 恢复为 `pass_clean / 76.06 / br=0 / unrouted=0 / top_jp=13(multi=2) / ok=0 / bare_bends=59(9) / bbox=540 / dt=12.91s`；受去重影响的其余用例 `G05`（`pass_clean / 95.02 / br=0`）、`G10`（`pass_clean / 88.88 / br=0`）、`G15`（`pass_clean / 87.57 / br=0`）均保持 `pass_clean`。
3. **专项压测（`-m slow`，`CMD-060` 本轮实跑）**：
   - 命令：`uv run pytest -m slow -v -s --tb=short`（退出码：`0`）
   - 结果：`2 passed, 0 failed, 182 deselected`，耗时 `148.53s`（0:02:28）。
   - `tests/test_matrix_stress.py::test_cat2_high_density_30x40_stress`：PASSED，`[Cat2 30x40] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | status=partial time=15.973s drc=False unrouted=1 score=None`。
   - `tests/test_matrix_stress.py::test_cat7_random_50_circuits_stability`：PASSED，`[Cat7 50-Random] env=(cpu=AMD64 Family 25 Model 80 Stepping 0, AuthenticAMD (16 cores), ram=13.9 GB) | success_rate=96.0% (48/50) partial_rate=4.0% (2/50) failed=0/50 crash_rate=0.0% p50=2.462s p95=3.150s drc_consistency=100.0%`。该统计为固定种子（`20261214..+49`）随机回归样本下的合成网表结果，不作为独立真实 EDA 泛化证明或用户采用意愿依据。
4. **全量默认回归（`CMD-060`，本轮实跑）**：
   - 命令：`uv run pytest -v --tb=short`（退出码：`0`）
   - 结果：`181 passed, 0 failed, 3 deselected`，耗时 `393.41s`（0:06:33）。
   - 说明：当前测试集共 184 项，默认选择 181 项，跳过 2 项 `slow` 压测与 1 项 `generalization` 固定回归长测。
5. **阶段 9.1 独立审查复现脚本（`ed7f522` / `CMD-048`，同日实测）**：
   - `.\.venv\Scripts\python.exe -B -X utf8 ..\PerfPilot-review-20270102\review_checks.py`（退出码 `0`）：9 份审查网表 11 次 CLI 流程与 `check_hc00()`（`candidate_count=64`, `has_gate_A_input_swap=True`, `validation="ok"`）均符合预期。
6. **阶段 8A 已有 3 块真实工程兼容性复核（`CMD-042`，2027-01-01）**：
   - `ne555_pwm_auto`（`pass_clean / 92.55`）与 `lm358_3stage_comp`（`pass_clean / 89.75`）在新版 `f4ad441` 实时 DRC 下均保持 `pass_clean`；
   - `peak_detector_v24`（旧方案 `blocked_invalid`，含 6 项 `error` 与 3 项 `confirm_required`）经原始网表非破坏完整 CLI 重求解为 `peak_detector_v24_v2`，达成 `pass_clean / 85.44`（`0` 错误、`0` 确认项、`ok=0`、`jp=3`、`max_attach=2`、`bbox 378→315`，7 颗拆分裸排针异网距 `3` 且同源三组 MST 均 `=3`，`board_3d.html` 0 外链且内联 JS 通过 `node --check`；同步记录客观权衡点：`C_p0a/C_p1b` 退耦距 `2→3`、`C_H` `2→4`、`multi_jp 0→2`、`bare_micro 0→2`）。

### 历史记录（旧测试记录）

- **2027-01-02 阶段 10B-4（`CMD-057` / `38e6efc`）基线**：`node --check`（`app.js`、`editor.js`）退出码 `0`；定向测试（6 份测试文件）`38 passed, 0 failed`（`56.75s`）；`10B-3`（5 项）与 `10B-4`（4 项）真实 Chromium 闭环验收通过；默认全量回归 `178 passed, 0 failed, 3 deselected`（`401.88s`，总计 181 项）。

- **2027-01-02 阶段 10A（`CMD-050` + `CMD-051`）基线**：`node --check perfpilot/web/assets/app.js` 退出码 `0`；定向测试 `tests/test_web_workbench.py` + `tests/test_cli.py` `18 passed, 0 failed`（`16.86s`）；默认全量回归 `151 passed, 0 failed, 3 deselected`（`343.39s`，总计 154 项）。

- **2027-01-02 阶段 9.1（`CMD-047` + `CMD-048` / `ed7f522`）基线**：默认回归 `140 passed, 0 failed, 3 deselected`（`338.05s`，总计 143 项）；15 块固定回归 `-m generalization` `1 passed, 0 failed, 142 deselected`（`187.46s`）；`-m slow` `2 passed, 0 failed, 141 deselected`（`143.76s`）。

- **2027-01-02 阶段 9（`CMD-046` + `CMD-046R`）基线**：默认回归 `129 passed, 0 failed, 3 deselected`（`317.18s`，总计 132 项）；独立审查复跑（`PerfPilot-review-20270102/REVIEW.md`）记录默认回归 `129 passed, 3 deselected`（`339.70s`）、15 块泛化 `1 passed`（`190.94s`，`15/15` 软件可焊、`13/15 pass_clean`、`G03` 1 处与 `G09` 3 处 `solder_joint_at_limit`）、`-m slow` `2 passed`（`168.30s`，30×40 `partial unrouted=7`，50 组随机 `94.0% (47/50)`）。

- **2027-01-02 `CMD-044`（`df66a90`）基线**：默认回归 `124 passed, 0 failed, 3 deselected`（`317.64s`，总计 127 项）；`-m generalization` `1 passed, 0 failed, 126 deselected`（`188.33s`，`software_solderable = 15/15`、`pass_clean = 12/15`、`solder_access_blocked` 较 `CMD-043` 基线由 `3 → 0`）；`-m slow` `2 passed, 0 failed, 125 deselected`（`151.19s`，30×40 `partial unrouted=6 14.475s`，50 组随机 `96.0% (48/50)`、`p50=2.369s`、`p95=3.213s`）。

- **2027-01-01 `CMD-040` 基线**：默认回归 `121 passed, 0 failed, 2 deselected`（`271.32s`，总计 123 项）；`-m slow` 压测 `2 passed, 0 failed, 121 deselected`（`143.12s`，30×40 `partial unrouted=6 13.443s`，50 组随机 `100.0% (50/50)`、`p50=2.315s`、`p95=3.060s`、`drc_consistency=100.0%`）。

- **2027-01-01 `CMD-039` 基线**：默认回归 `118 passed, 0 failed, 2 deselected`（`267.75s`，总计 120 项）；`-m slow` 压测沿用同日记录 `2 passed, 0 failed, 110 deselected`（`139.56s`，30×40 `partial unrouted=8 14.112s`，50 组随机 `100.0% (50/50)`、`p50=2.215s`、`p95=3.016s`）。

- **2027-01-01 `CMD-038` 基线**：默认回归 `116 passed, 0 failed, 2 deselected`（`271.37s`，总计 118 项）；`-m slow` 压测沿用同日记录 `2 passed, 0 failed, 110 deselected`（`139.56s`）。

- **2027-01-01 `CMD-036` 基线**：默认回归 `114 passed, 0 failed, 2 deselected`（`285.33s`，总计 116 项）；`-m slow` 压测沿用同日记录 `2 passed, 0 failed, 110 deselected`（`139.56s`）。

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

2027-01-01 在 `CMD-040`（统一评分体系并将多弯正面跨线与 1 格楼梯微折正式计入 DRC 子分）基线上采用 `solve_project(..., strategy_profile='easy_solder', timeout_sec=15.0)` 实测采集的 6 组求解基准快照：

| 基准 | DRC 状态 | 分数（2027-01-01） | 桥连风险 (`br`) | OK 线 (`ok`) | 正面跨线 (`jp`) | 多弯跨线 (`multi_jp`) | 裸线微折 (`bare_micro`) | 耗时 | 备注 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| T1 | pass_clean | 97.32 | 0 | 0 | 0 | 0 | 0 | 0.26s | `easy_solder`, `timeout_sec=15.0` |
| T2 | pass_with_risk_confirmation | 87.38 | 0 | 1 | 1 | 1 | 1 | 13.05s | `easy_solder`, `timeout_sec=15.0` |
| T2_NE555 | pass_clean | 95.65 | 0 | 0 | 0 | 0 | 1 | 5.42s | `easy_solder`, `timeout_sec=15.0` |
| T3 | pass_clean | 84.32 | 0 | 0 | 6 | 0 | 8 | 11.94s | `easy_solder`, `timeout_sec=15.0` |
| T4_res (`zero_ohm_resistor`) | pass_with_risk_confirmation | 71.18 | 0 | 0 | 15 | 5 | 10 | 6.95s | `easy_solder`, `timeout_sec=15.0` |
| T4_pad (`single_pad_bridge`) | pass_with_risk_confirmation | 69.53 | 0 | 0 | 16 | 6 | 7 | 7.70s | `easy_solder`, `timeout_sec=15.0` |

### 历史记录（早期求解器基准）

- **2026-12-29 `CMD-027` 基线实测（`easy_solder`, `timeout_sec=15.0`，尚未将 `multi_jp` 与 `bare_micro` 并入正式 DRC 子分）**：`T1=97.32`（`pass_clean`、`br=0`、`ok=0`、`jp=0`、`sb=0`、`bbox=5x8(40)`、`0.34s`）、`T2=88.05`（`pass_clean`、`br=0`、`ok=1`、`jp=3`、`sb=3`、`bbox=16x11(176)`、`13.33s`）、`T2_NE555=95.95`（`pass_clean`、`br=0`、`ok=0`、`jp=0`、`sb=0`、`bbox=7x6(42)`、`5.92s`）、`T3=86.72`（`pass_clean`、`br=0`、`ok=0`、`jp=6`、`sb=0`、`bbox=20x28(560)`、`12.00s`）、`T4_res=78.54`（`pass_clean`、`br=0`、`ok=0`、`jp=13`、`sb=6`、`bbox=27x33(891)`、`8.14s`）、`T4_pad=75.88`（`pass_with_risk_confirmation`、`br=0`、`ok=1`、`jp=17`、`sb=4`、`bbox=24x33(792)`、`11.56s`）。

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
