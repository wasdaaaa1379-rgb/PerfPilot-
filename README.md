# PerfPilot

面向电子与嵌入式学生的洞洞板规划工具原型。当前提供本地命令行流程，用已核对的网表生成摆件与布线候选、运行 DRC，并导出正面和镜像背面 1:1 SVG 纸模及焊接指南。

## 当前状态

截至 2026-12-27，仓库中已有以下实现

- JSON、CSV、KiCad 风格 .net 网表导入，并要求用户核对不确定的器件与引脚信息（含 SMD 封装与同型号/复用 IC 映射强制核对门禁，以及 `RV` 电位器识别）
- 洞洞板器件库（含 `ic_lm311` / `ic_opa2140` 等模拟器件）、自动布局布线（含方向一致/单向信号流布局、背面直轨与防 1 格楼梯微折布线、30×40 高密度能力恢复）、DRC、方案保存与命令行导出（正式导出阶段启用实时 DRC 门禁，并以 4 类原始走线作为几何单一真相源（DRC 与导出实时重建派生 `physical_segments`））
- 正面和镜像背面 SVG、Markdown 焊接指南、JSON 指南数据，以及 100% 离线单文件 Three.js + ArcballControls 3D 视图 `board_3d.html`（含哑光黑胶壳「杜邦飞线」与四类手焊线材图层、多弯/微折正面跨线自动呈现为正面杜邦飞线、X 光透视滑块、默认 2.4× 旋转速度与 1.4×/2.4×/3.4× 三档灵敏度、球面翻转视角切换与仅显示阻断/待确认风险的 3D DRC 告警锥；注：已定案保留 3D 杜邦胶壳醒目示意外观，并在 3D 界面与文档中显式注明实物焊接、物料表与 DRC 均按 30AWG OK 细线（0.55 mm，无胶壳）执行）
- 平面高墙物理布线规则（正面跨线优先直线与规整大直角，多弯/微折自动呈现为正面杜邦飞线）与 T1 至 T6 合成基准电路自动化测试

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

2026-12-27 在软件收口基线（`CMD-024`）上实测，全部 93 项自动化测试均已通过（不含实物打印、焊接、上电与桌面浏览器实机手感验证）：

- 全量默认回归（`uv run pytest -v --tb=short`）：`91 passed, 0 failed, 2 deselected`，耗时 `303.62s`（0:05:03）。
- 专项压测（`uv run pytest -m slow -v -s`）：`2 passed, 0 failed, 91 deselected`，耗时 `155.94s`（0:02:35）；其中 30×40 高密度压测为 `partial`（`unrouted=6`，`13.984s`），50 组固定种子（`20261214..+49`）随机网表稳定性压测为 `100.0% (50/50)` 成功、`0.0% (0/50)` `partial`、`0/50` 失败、无崩溃、`p50=2.570s`、`p95=3.230s`、`drc_consistency=100.0%`。

全量回归命令为

    uv run pytest -v

专项压测命令为

    uv run pytest -m slow -v -s

6 组求解器基准实测指标（T1 98.98 / T2 83.17 / T2_NE555 90.14 / T3 82.65 / T4_res 67.30 / T4_pad 59.34）及历史测试记录见 PROGRESS.md。软件自动化测试全绿仅覆盖代码逻辑与软件 DRC（软件 DRC ≠ 实物焊接验证），T2/T3 打印比例校准、实物焊接、通断/上电测试与同学独立试用均未完成（`prototype_verified` 为 `false`）。
## 文档入口

- docs/DESIGN.md 说明产品边界、现有架构和规划方向
- PROGRESS.md 记录开发进度、遗留验收项和历史测试结果
- docs/AUDIT_REPORT.md 保留旧版审计快照，开头包含现状更正
- docs/REVIEW_v2.1_to_v2.2.md 是旧版架构修订记录，不代表当前代码审查结果


