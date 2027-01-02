# PerfPilot

面向电子与嵌入式学生的洞洞板规划工具原型。当前提供本地命令行流程与**本地可视化半自动交互式 Web 工作台**（`uv run python -m perfpilot web`），用已核对的网表生成摆件与布线候选、支持 2D 交互式布局与手工走线微调及增量局部重布、运行四层 DRC，并导出正面和镜像背面 1:1 SVG 纸模、焊接指南与离线 3D 视图。

## 当前状态

截至 2027-01-02，仓库中已有以下实现

- **本地可视化 Web 工作台与半自动交互式布局/布线编辑**（阶段 10A `CMD-050`~`CMD-051` + 阶段 10B `10B-1`~`10B-4` `CMD-053`~`CMD-057`）：通过 `uv run python -m perfpilot web` 启动，零新增第三方依赖（仅 Python 标准库 `ThreadingHTTPServer` 与现有 `perfpilot` 模块），前端使用零外链原生 HTML/CSS/JS；覆盖网表导入（不自动确认）、`projects/` 工程打开/原子保存与 `.snapshots/` 备份、器件/脚序/极性/网络逐项人工核对与显式模型封装替换、洞洞板预设与策略求解（固定 `confirm_verified=False`）、正面/背面镜像 1:1 SVG 与离线 3D 预览、实时 DRC 风险孔位高亮定位与 BOM/5 份正式制造资料导出，以及半自动交互式编辑（`LockedPlacement.pin_swap_map` 闭环、4 类走线失效与实时 Prim 飞线、Copy-on-Edit 与原自动候选无损保留、增量局部重布与 `409` 代际防覆盖、正面 2D 拖拽/旋转/微调/变体/换脚/锁定/Undo-Redo 与手工 4 类走线增删微调）；严格复用现有门禁/DRC/导出逻辑，不提供一键批量确认，结构性硬错误不可跳过
- JSON、CSV（含 CLI `--nets-csv` 网络表文件参数）、KiCad 风格 .net 网表导入，并要求用户核对不确定的器件与引脚信息（含 SMD 封装与复用模型映射强制核对门禁、KiCad `(libsource ...)` 符号识别与 `1x5`/`1x8` 排针推断、类型/型号/封装独立解析与交叉校验、结构性硬错误 `unc_missing_power_unit_*` / `unc_multi_unit_conflict_*` / `unc_model_conflict_*` 不可被 `--confirm-verified` 跳过并在求解/DRC/导出全链路阻断、有源 IC 单脚悬空电源网显式外部供电确认 `--external-supply-net`、二端按键到四脚 `tact_switch_6x6` 跨触点组映射与多余脚 `nc_pins`、多单元 IC 按位号前缀收集后跨单元合并与引脚/混合型号冲突拦截、未用子单元自动 `nc_pins`、2/3 脚极性器件含二极管/LED/电解电容/稳压器含 `LM317`/BJT 与 MOSFET `(pinfunction ...)` 脚序映射与缺失/冲突拦截、BOM 保留原型号并标注替代模型与 SMD 转接说明、混网裸排针按网自动拆分并保留同源 `header_group_id` 分组与 `--mated-plug` 显式豁免，以及 `RV` 电位器识别）
- 洞洞板器件库（含 `axial_diode_do41` 封装、`ic_lm311` / `ic_lm358` / `ic_opa2140` / `ic_lm324` / `ic_tl072` / `ic_lm393` / `ic_74hc00` 等模拟与逻辑器件、`reg_lm317` 稳压器、`diode_1n4007` / `diode_1n5819` 二极管、`npn_s8050` / `pnp_s8550` 三极管、`nmos_2n7000` / `nmos_irfz44n` MOSFET 及 `header_1x1` / `conn_header_1p`）、自动布局布线（含 `ic_74hc00` 门内输入+整门 64 组合换脚枚举与校验、方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度能力恢复、中小板紧凑占板面积与卧式阻容搭桥、安全 1 格 `solder_bridge` 拖锡连接、异网裸排针至少间隔 2 空孔 / >= 7.62mm 全局防短路规则与同源拆分裸排针 3～5 格软成对约束，以及基于 `solder_access_zone_blocked_by_rect_mm` 的通用器件本体遮挡感知与打磨消除）、四层 DRC（含结构性错误与悬空电源检查、`CMD-027` 精细化手焊桥连物理模型、`bare_header_*` 防短路规则、`TestPointPad` 占孔/本体/网络校验与 `dedicated_pin`/`probe_existing_pad` 模式区分、4 类走线端点/弯脚校验与中间焊点附件统计）、方案保存与命令行导出（正式导出阶段启用实时 DRC 与结构性错误门禁，4 类原始走线作为几何单一真相源，`verify` 取消默认通过并绑定候选哈希与 DRC 状态）
- 正面和镜像背面 SVG、Markdown 焊接指南（统一纸模行列坐标、全端点导通万用表清单、`TestPointPad` 正面独立测试针与背面直测焊盘分动作指引、BOM 保留原型号并标注替代模型/SMD 转接且拆分统计「背面镀锡铜线」与「背面 1 格拖锡连接」）、JSON 指南数据，以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与四类手焊线材图层、多弯/微折正面跨线自动呈现为正面杜邦飞线、X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面翻转视角切换与仅显示阻断/待确认风险的 3D DRC 告警锥；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线规则（正面跨线优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）、`T1..T4`（含 `T2_NE555`）可解基准与 `T5`（锁件冲突）/ `T6`（超板/禁 2.5D 叠放）负面基准、15 块电路固定回归评测集（`-m generalization`，默认输出至独立 `exports/generalization-runs/<run_id>/` 目录并附回归下限断言），以及 MIT `LICENSE` 开源协议

以下内容仍属于计划或未完成验收

- 标准导出流程没有生成交互式 soldering_bench.html
- 没有 perfsketch YAML 草图解析器，也没有 Protel .tel 导入器
- 交互式分步焊台与既有核心模块大规模重构暂缓
- T2、T3 的打印比例和实物焊接验收仍待完成（`prototype_verified = false`）

自动化测试通过只能证明已有测试覆盖的代码行为。DRC 按照导入网表和项目约束检查几何、连接与工艺风险，不验证原理图功能、电压电流额定值、温升或整机安全。软件通过也不等于样机已实焊通过。

## 版本说明

这些版本号属于不同范围

- Python 项目元数据版本为 0.1.0
- .perfproj.json 数据格式版本为 2.2.0
- docs/DESIGN.md 中的 v3.0 是设计文档修订号

## 环境与快速试用

需要 Python 3.11 或更新版本，以及 uv。在仓库根目录运行

    uv sync
    uv run python -m perfpilot --help

生成 T1 合成基准工程并运行一次布局、DRC 和导出

    uv run python -m perfpilot benchmark T1 --out projects/demo-t1.perfproj.json
    uv run python -m perfpilot solve projects/demo-t1.perfproj.json --confirm-verified
    uv run python -m perfpilot drc projects/demo-t1.perfproj.json
    uv run python -m perfpilot export projects/demo-t1.perfproj.json --workspace-root .

confirm-verified 表示操作者已检查该工程的网表核对项。真实工程请先确认电源、地、芯片引脚、模块方向和器件映射，再使用确认选项。T1 是合成演示工程，不能作为真实电路验证结果。

启动本地可视化 Web 工作台（默认仅监听 `127.0.0.1:8765`，零外链）：

    uv run python -m perfpilot web --workspace-root . --open

也可通过 `--project projects/demo-t1.perfproj.json` 在启动时预加载已有工程。

导入 KiCad .net 文件的示例

    uv run python -m perfpilot import path/to/board.net --out projects/demo.perfproj.json --format kicad

format 支持 auto、json、csv 和 kicad。导入结果仍需人工检查器件映射和网表核对项。导出包默认包含 SVG 纸模、Markdown 焊接指南、JSON 指南数据和离线 3D 视图 `board_3d.html`。

## 测试记录

2027-01-02 在完成**阶段 10B（`10B-1`~`10B-4` / `CMD-053`~`CMD-057`：半自动交互式布局与布线工作台，含 `LockedPlacement.pin_swap_map` 闭环、4 类走线失效与实时飞线、增量局部重布与 `409` 代际防覆盖、零外链原生 2D 拖拽/旋转/变体/换脚/锁定/Undo-Redo 与手工 4 类走线微调，较阶段 10A 新增 27 项自动化测试）**后，当前测试集共 181 项（自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过）：

- 前端语法检查（`node --check perfpilot/web/assets/app.js` 与 `editor.js`）：退出码均为 `0`。
- 阶段 10B 与 Web 工作台定向测试（`uv run pytest tests/test_manual_routing_edit.py tests/test_web_interactive_api.py tests/test_web_workbench.py tests/test_incremental_reroute.py tests/test_interactive_edit_backend.py tests/test_locked_pin_swap.py -v --tb=short`）：`38 passed, 0 failed, 0 deselected`，耗时 `56.75s`。
- 真实浏览器闭环验收：阶段 `10B-3`（5 项）与 `10B-4`（4 项）真实 Chromium 闭环验收已通过（隔离工作区实测，0 外部请求）。
- 全量默认回归（`uv run pytest -v --tb=short`）：`178 passed, 0 failed, 3 deselected`，耗时 `401.88s`（0:06:41）。
- 15 块电路固定回归（`uv run pytest -m generalization -v -s --tb=short`，因默认整板布局/布线搜索路径零改动，沿用 `ed7f522` / `CMD-048` 同日实测通过记录未重跑）：`1 passed, 0 failed, 142 deselected`（当时总计 143 项），耗时 `187.46s`（0:03:07），报告输出至 `exports/generalization-runs/20270102-045238-19632/`（不覆盖 `exports/generalization-baseline/`）；`software_solderable = 15/15 (100.0%)`、`pass_clean = 13/15 (86.7%)`、`pass_with_risk_confirmation = 2/15 (13.3%)`（`G03`: `solder_joint_at_limit×1`、`G12`: `routing_solder_bridge_risk×8`，保留 `G12` 待验证已知问题备忘）、`solder_access_blocked = 0`、DRC/导出门禁一致性 `15/15 (100.0%)`、平均耗时 `12.14s`（p95 `13.88s`）。该 15 块样例在首次测量后已转作固定回归集，不作为全新独立泛化证明。
- 专项压测（`uv run pytest -m slow -v -s --tb=short`，因默认整板布局/布线搜索路径零改动，沿用 `ed7f522` / `CMD-048` 同日实测通过记录未重跑）：`2 passed, 0 failed, 141 deselected`（当时总计 143 项），耗时 `143.76s`（0:02:23）；其中 30×40 高密度压测为 `partial`（`unrouted=6`，`14.345s`），50 组固定种子（`20261214..+49`）随机网表稳定性压测（固定种子随机回归样本，不代表独立真实 EDA 泛化证明）为 `98.0% (49/50)` 成功、`2.0% (1/50)` `partial`、`0/50` 失败、`0.0%` 崩溃、`p50=2.362s`、`p95=3.095s`、`drc_consistency=100.0%`。

全量回归命令为

    uv run pytest -v

泛化基准命令为

    uv run pytest -m generalization -v -s

专项压测命令为

    uv run pytest -m slow -v -s

6 组求解器基准实测指标（T1 97.32 / T2 87.38 / T2_NE555 95.65 / T3 84.32 / T4_res 71.18 / T4_pad 69.53，已纳入多弯跨线与裸线微折扣分）及历史测试记录见 PROGRESS.md。软件自动化测试全绿仅覆盖代码逻辑与软件 DRC（自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过），T2/T3 打印比例校准、实物焊接、通断/上电测试与同学独立试用均未完成（`prototype_verified` 为 `false`）。
## 文档入口

- docs/DESIGN.md 说明产品边界、现有架构和规划方向
- PROGRESS.md 记录开发进度、遗留验收项和历史测试结果
- docs/AUDIT_REPORT.md 保留旧版审计快照，开头包含现状更正
- docs/REVIEW_v2.1_to_v2.2.md 是旧版架构修订记录，不代表当前代码审查结果


