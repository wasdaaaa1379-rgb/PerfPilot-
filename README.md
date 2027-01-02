# PerfPilot

面向电子与嵌入式学生的洞洞板规划工具原型。当前提供本地命令行流程，用已核对的网表生成摆件与布线候选、运行 DRC，并导出正面和镜像背面 1:1 SVG 纸模及焊接指南。

## 当前状态

截至 2027-01-02，仓库中已有以下实现

- JSON、CSV（含 CLI `--nets-csv` 网络表文件参数）、KiCad 风格 .net 网表导入，并要求用户核对不确定的器件与引脚信息（含 SMD 封装与复用模型映射强制核对门禁、KiCad 2/3 脚极性器件（二极管/LED/电解电容/稳压器/三极管）`(pinfunction ...)` 脚序映射与缺失/冲突拦截、`LM358`/`LM324`/常见三极管识别、混网裸排针按网自动拆分并保留同源 `header_group_id` 分组与 `--mated-plug` 显式豁免，以及 `RV` 电位器识别）
- 洞洞板器件库（含 `ic_lm311` / `ic_lm358` / `ic_opa2140` / `ic_lm324` 等模拟器件、`npn_s8050` / `pnp_s8550` 三极管及 `header_1x1` / `conn_header_1p`）、自动布局布线（含方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度能力恢复、中小板紧凑占板面积与卧式阻容搭桥、安全 1 格 `solder_bridge` 拖锡连接、异网裸排针至少间隔 2 空孔 / >= 7.62mm 全局防短路规则与同源拆分裸排针 3～5 格软成对约束，以及基于 `solder_access_zone_blocked_by_rect_mm` 的通用器件本体遮挡感知与打磨消除）、四层 DRC（含 `CMD-027` 精细化手焊桥连物理模型、`bare_header_*` 防短路规则、`TestPointPad` 占孔/本体/网络校验与 `dedicated_pin`/`probe_existing_pad` 模式区分、4 类走线端点/弯脚校验与中间焊点附件统计）、方案保存与命令行导出（正式导出阶段启用实时 DRC 门禁，4 类原始走线作为几何单一真相源，`verify` 取消默认通过并绑定候选哈希与 DRC 状态）
- 正面和镜像背面 SVG、Markdown 焊接指南（统一纸模行列坐标、全端点导通万用表清单、`TestPointPad` 正面独立测试针与背面直测焊盘分动作指引、BOM 拆分统计「背面镀锡铜线」与「背面 1 格拖锡连接」）、JSON 指南数据，以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与四类手焊线材图层、多弯/微折正面跨线自动呈现为正面杜邦飞线、X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面翻转视角切换与仅显示阻断/待确认风险的 3D DRC 告警锥；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线规则（正面跨线优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）、`T1..T4`（含 `T2_NE555`）可解基准与 `T5`（锁件冲突）/ `T6`（超板/禁 2.5D 叠放）负面基准、15 块独立陌生电路泛化评测集（`-m generalization`），以及 MIT `LICENSE` 开源协议

以下内容仍属于计划或未完成验收

- 标准导出流程没有生成交互式 soldering_bench.html
- 没有 perfsketch YAML 草图解析器，也没有 Protel .tel 导入器
- 没有浏览器拖拽工作台
- T2、T3 的打印比例和实物焊接验收仍待完成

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

导入 KiCad .net 文件的示例

    uv run python -m perfpilot import path/to/board.net --out projects/demo.perfproj.json --format kicad

format 支持 auto、json、csv 和 kicad。导入结果仍需人工检查器件映射和网表核对项。导出包默认包含 SVG 纸模、Markdown 焊接指南、JSON 指南数据和离线 3D 视图 `board_3d.html`。

## 测试记录

2027-01-02 在完成阶段 8A（`CMD-042` 已有 3 块真实工程兼容性复核与 `peak_detector_v24_v2` 重求解达成 `pass_clean / 85.44`）、阶段 8B（`CMD-043` 15 块独立陌生电路泛化评测基线）及 `CMD-044`（布局与打磨补齐通用 `solder_access_zones` 器件本体遮挡感知与 2 项确定性单测）后，当前测试集共 127 项（默认回归 124 项、`-m generalization` 1 项与 `-m slow` 压测 2 项均于本轮实测通过；自动化测试通过 ≠ 软件 DRC 通过 ≠ 实物打印焊接上电通过，也不含桌面浏览器实机操作验证）：

- 全量默认回归（`uv run pytest -v --tb=short`）：`124 passed, 0 failed, 3 deselected`，耗时 `317.64s`（0:05:17）。
- 15 块独立陌生电路泛化评测（`uv run pytest -m generalization -v -s --tb=short`）：`1 passed, 0 failed, 126 deselected`，耗时 `188.33s`（0:03:08）；`software_solderable = 15/15 (100.0%)`、`pass_clean = 12/15 (80.0%)`、DRC/导出门禁一致性 `15/15 (100.0%)`、`solder_access_blocked` 较 `CMD-043` 基线由 `3 → 0`（`G12` 转 `pass_clean / 76.06`，`G09` 消除本体遮挡，余 `G03`/`G09`/`G14` 各 1 处 `solder_joint_at_limit`），平均耗时 `12.20s`（p95 `13.92s`）。
- 专项压测（`uv run pytest -m slow -v -s --tb=short`）：`2 passed, 0 failed, 125 deselected`，耗时 `151.19s`（0:02:31）；其中 30×40 高密度压测为 `partial`（`unrouted=6`，`14.475s`），50 组固定种子（`20261214..+49`）随机网表稳定性压测（随机回归样本，不代表独立真实 EDA 泛化证明）为 `96.0% (48/50)` 成功、`4.0% (2/50)` `partial`、`0/50` 失败、`0.0%` 崩溃、`p50=2.369s`、`p95=3.213s`、`drc_consistency=100.0%`。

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


