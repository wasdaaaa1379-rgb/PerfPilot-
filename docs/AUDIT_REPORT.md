# AUDIT_REPORT 历史审计快照与现状更正

> 本报告主体记录旧版代码状态，文件元数据显示其最后修改时间为 2026-12-13。2026-12-24 的源码与进度已有变化，主体中的 P0/P1 问题清单不能直接当作当前待办。

## 2026-12-24 静态核对

以下现状由源码核对和 2026-12-24 的自动化测试得到。当天运行默认回归为 61 passed、6 failed、2 deselected。没有验证实物打印或焊接。

- numpy 当前被 geometry_kernel.py 和 solver/placement.py 导入，因此主体中“全仓库没有 import numpy”的描述已过期。
- solver/pathfinder.py 当前存在，solver/router.py 调用 PathFinder 并写入焊点列表。
- 本次 CLI smoke check 曾发现 pathfinder.py 第 404 行存在函数名语法错误，现已修正。修正后 py_compile 与 CLI help 均能通过。
- 当前源码中可以找到隔离规则、清除区域和烙铁可达区的 DRC/求解器调用点。
- 标准 CLI 导入入口为 JSON、CSV 和 KiCad 风格 .net。标准导出器写出 SVG、Markdown 和 JSON。
- 当前基准库包含 T1 至 T6。T3 为 15 条网络，T4 为 24 条网络，旧测试中的 35/55 是过期断言。
- 当前仍待实物验证的主要事项见 PROGRESS.md，包括 T2/T3 纸模校准和实焊。
- 2026-12-24 默认回归实际为 61 passed、6 failed、2 deselected。旧的全绿记录不是当前回归结果，失败测试与分类见 PROGRESS.md。
- 历史测试数字和新进度表中的部分求解结果存在差异。任何对外发布的分数都应绑定到具体工程文件与可复现命令。

下面保留 2026-12-13 的旧版审计原文，供追溯当时的问题使用。旧文中“本次审计”等措辞只指原审计任务，其代码清单、测试结果和问题判断均是历史快照。阅读当前状态时请以本页更正和 PROGRESS.md 为准。

---
下面是对 **PerfPilot** 的第三方“抓假体检”报告。本次审计**未修改任何业务代码**，所有临时验证脚本在取证后均已彻底删除，工作区保持 100% 原状。

先给你吃颗定心丸，再泼冷水：**这套代码不是那种 `return True` 的纯空壳骗子工程，近 1 万行代码里核心主链路是真能跑通的；但里面确实藏着不少“文档吹得很高大上、代码里偷偷降级或只建字段不写逻辑”的缩水实现，甚至还有 3 个能逃过 DRC 裁判的真实物理漏洞。**

---

### 1. 【查空壳与占位符】：全量文件清单与“隐形缩水”抓假

扫描 [perfpilot/](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot) 下共 **33 个 Python 文件，总计 9,888 行**（注：仓库实际已写到阶段 5 的导出、存储与 CLI）：

| 所属阶段 | 文件（点击跳转） | 行数 | 核心职责（大白话） |
| :--- | :--- | :---: | :--- |
| **入口** | [\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/__init__.py) / [\_\_main\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/__main__.py) | 19 / 6 | 顶层导出包与 `python -m perfpilot` 命令行入口 |
| **阶段 1** | [geometry_kernel.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/geometry_kernel.py) | 311 | 孔位↔毫米换算、0/90/180/270°顺时针旋转、翻书式背面镜像、矩形与线段距离计算 |
| **阶段 1** | [models/\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/__init__.py) | 265 | 汇总导出全部 Pydantic v2 数据模型 |
| **阶段 1** | [common.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/common.py) | 121 | `GridPoint`、`RectMM` 基础坐标类型与 RFC 8785 (JCS) + SHA-256 哈希工具 |
| **阶段 1** | [board.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/board.py) | 191 | 洞洞板尺寸公差规格、5 类微观实体（孔/焊盘/引脚/线头/焊点）与 7 层占用结构 |
| **阶段 1** | [parts.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/parts.py) | 225 | 逻辑器件 `PartDefinition`（引脚/极性/换脚规则）与纯物理封装 `FootprintDef` 解耦模型 |
| **阶段 1** | [netlist.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/netlist.py) | 201 | 网表容器、器件实例（含 `value`/`part_number` 拆分）、网络定义与 `NetTieDef` |
| **阶段 1** | [constraints.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/constraints.py) | 128 | 分区、去耦就近、靠边、隔离、接地、锁件与工艺偏好约束模型 |
| **阶段 1** | [layout.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/layout.py) | 362 | 器件落位、4 类走线、统一 `PhysicalSegment`、DRC 报告、评分配置与实焊验证记录 |
| **阶段 1** | [guide.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/guide.py) | 173 | 焊接指南、1:1 打印校准规格、无环 DAG 工序校验与物理引脚标签格式化 |
| **阶段 1** | [project.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/project.py) | 311 | 顶层 `.perfproj.json` 工程文档、8 条换脚合法性不变量校验与方案内容哈希计算 |
| **阶段 2** | [library/\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/__init__.py) / [boards.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/boards.py) | 15 / 51 | 淘宝 2×8 / 5×7 / 7×9 / 9×15cm 四种独立焊盘洞洞板预设 |
| **阶段 2** | [footprints.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/footprints.py) | 509 | 19 种纯几何封装（电阻卧/立焊、DIP-8、排针、SMA、BluePill、OLED、ADS1115 等） |
| **阶段 2** | [library/parts.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/parts.py) | 353 | 22 种逻辑器件定义（如 NE5532 允许双运放互换、NE555 同封装禁止互换） |
| **阶段 2** | [ingestion.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/ingestion.py) | 522 | JSON / CSV / KiCad `.net` 网表解析、NC 与单脚悬空网区分、强制人工核对门禁 |
| **阶段 2** | [benchmarks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/benchmarks.py) | 550 | T1~T5 电赛基准测试电路生成器（含 T2_NE555 对照与 T4 双模式 NetTie） |
| **阶段 3** | [drc/\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/__init__.py) / [grid_state.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/grid_state.py) | 16 / 400 | 把落位和 4 类走线展开成 `PhysicalSegment` 并投影到 7 层占用表 |
| **阶段 3** | [checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py) | 1099 | 四层 DRC 具体检查逻辑（几何碰撞、双图开短路/NetTie、连锡分级、工序冲突） |
| **阶段 3** | [scoring.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/scoring.py) / [evaluator.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/evaluator.py) | 178 / 150 | 12 项客观指标统计、4 项启发式子分计算、硬门控三态判定与候选方案排序 |
| **阶段 4** | [solver/\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/__init__.py) / [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py) | 14 / 529 | 锁件预检与器件自动摆件算法 |
| **阶段 4** | [router.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py) / [engine.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/engine.py) | 806 / 209 | 多源正交 A* 背面裸线/OK 线/正面跳线/弯脚转换，以及拥挤斥力迭代外循环 |
| **阶段 5 (超前)** | [export/\_\_init\_\_.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/__init__.py) / [guide_builder.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/guide_builder.py) / [svg_renderer.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/svg_renderer.py) / [exporter.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/exporter.py) | 30 / 679 / 439 / 226 | 依赖 DAG 焊接指南生成、1:1 正/反镜像 SVG 纸模渲染与沙箱目录导出 |
| **阶段 5 (超前)** | [storage.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/storage.py) / [cli.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/cli.py) | 438 / 362 | 单文件保存、快照回滚、`2.0.0→2.2.0` 版本迁移与 Typer 命令行工具 |

#### 显式占位符扫描结果
- `TODO` / `FIXME` / `NotImplementedError`：**0 处**。
- `pass`：全库仅 **2 处**，在 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L105-L124) 的 `except ValueError: pass` 中，用于筛掉不合法的换脚组合，属于正常异常捕获，不是空函数。

#### 抓出的“隐形偷工减料”（表面建了模型，实际没干活）
1. **`numpy` 挂羊头卖狗肉**：[pyproject.toml](file:///d:/桌面/洞洞板自动规划/PerfPilot/pyproject.toml#L8) 和 [DESIGN.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/docs/DESIGN.md#L119) 写明用 NumPy 做 7 层空间占用矩阵加速，但全仓库 33 个文件里 **`import numpy` 为 0 处**！底层全是纯 Python 字典和双重 `for` 循环，直接导致大板子奇慢无比。
2. **大批高级物理/电气约束字段“只建模、零读取”（配了等于白配）**：
   - **烙铁头可达区 `solder_access_zones`**：[footprints.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/footprints.py#L41-L44) 填了数据，但 DRC 和求解器 **0 次读取**，高大模块把旁边焊盘挡死烙铁伸不进去根本不会报警；
   - **拔插/拧螺丝附加禁布区 `clearance_keepout_mm`**：[footprints.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/library/footprints.py#L309) 给接线端子定义了禁布区，但碰撞检测与 DRC **0 次读取**；
   - **模数隔离 `isolation_rules`、接地拓扑 `grounding_rules`、线长上限 `NetRule.max_length_grids`**：T4 在 [benchmarks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/benchmarks.py#L477-L478) 里煞有介事地配了“模拟区与数字区至少隔 3 格”和“单点接地规则”，结果整个 `solver/` 和 `drc/` **压根没有任何一行代码读过这几个字段**！
   - **落盘焊点列表 `RoutingSolution.solder_joints` 漏填**：[router.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py#L794-L805) 布完线只填了 `physical_segments`，`solder_joints` 永远返回空列表 `[]`。
3. **“SA 模拟退火布局”被偷偷降级成了“单遍贪心顺序摆件”**：[DESIGN.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/docs/DESIGN.md#L88) 写的是“SA 模拟退火布局 ↔ A* 布线闭环”，但 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L300-L528) 里既没有退火温度，也没有随机挪动/交换已摆器件的回溯机制，就是按体积排个序从头到尾**贪心摆一遍**——前面器件一旦占错坑把通道堵死，单轮内绝不挪窝。
4. **换脚枚举偷懒写死**：[placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L101-L124) 的 `_candidate_pin_swaps` 只取 `swappable_pin_groups[0]`（且写死 `len == 2`）和 `swappable_subunits[0]` 的前两个子单元，以后加一颗四运放（如 LM324）或多组可换脚芯片直接失效。
5. **T3 / T4 测试集“单脚悬空网注水”**：[benchmarks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/benchmarks.py#L329-L336) 的 T3 号称 35 条网络，其实有 **21 条是不用连线的单脚悬空网（`GPIO_TP_1..21`）**，真正要布线的只有 **14 条**；[benchmarks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/benchmarks.py#L457-L466) 的 T4 号称 55 条网络，其中 **31~32 条是单脚悬空网**，真正要连线的只有 **23~24 条**。
6. **文档版本小打架**：[AGENTS.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/AGENTS.md#L3) 第 1 条要求 `schema_version="2.1.0"`，而 [DESIGN.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/docs/DESIGN.md#L230) 与代码 [common.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/common.py#L12) 实际做的是 `"2.2.0"`。

---

### 2. 【查几何唯一性】：违反“唯一几何内核”铁律抓现行

对照 [AGENTS.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/AGENTS.md#L5) 第 3 条铁律（*“严禁在其他文件里自己写坐标公式”*）：

- **做得干净的地方**：**翻书式背面镜像**（`x_back = cols - 1 - x_front` 与毫米镜像）守住了红线，导出器和 SVG 渲染器 100% 调用了 [geometry_kernel.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/geometry_kernel.py#L147-L194)，全库其他文件没有私自手写镜像公式。
- **🔴 抓到现行的违规点**：
  1. **重灾区 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py)（3 处私自重写几何内核公式）**：
     - 第 [359-361 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L359-L361)：为省函数调用开销，在循环里直接手写孔位转毫米公式 `ox_mm = board.edge_margin_mm.left + ox * board.pitch_mm`、`oy_mm = board.edge_margin_mm.top + oy * board.pitch_mm`（原封不动抄了 `geometry_kernel.grid_to_mm`）；
     - 第 [62-67 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L62-L67) 与 [380-390 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L380-L390)：`_rotate_rect_tuple` 自己手写四角点旋转取极值 + 毫米平移（重复实现 `geometry_kernel.transform_local_rect_to_board_mm`）；
     - 第 [50-59 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L50-L59)：`_tuple_sets_overlap` 自己手写矩形碰撞不等式（重复实现 `geometry_kernel.rect_sets_overlap`）。
  2. **几何函数放错模块 [checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py)**：
     - 第 [70-86 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py#L70-L86) 私自实现线段与毫米矩形相交 `_segment_intersects_rect_mm`，第 [145-159 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py#L145-L159) 手写二维叉乘求线段交点坐标；结果导致布线器 [router.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py#L11) 居然反向去 `from perfpilot.drc.checks import _segment_intersects_rect_mm`！这些纯 2D 几何计算本该全部收归 `geometry_kernel.py`。
  3. **零散手写换算**：[router.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py#L96) 内联 `abs(pt.x - t.x) + abs(pt.y - t.y)` 与第 [576 行](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py#L576) `* board.pitch_mm`；[svg_renderer.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/svg_renderer.py#L163) 画校准孔 `hx = px + i * board.pitch_mm`；[guide_builder.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/export/guide_builder.py#L443) 算留脚长度 `* project.board.pitch_mm`。

---

### 3. 【查 DRC 是不是“放水裁判”】：故意注入 3 类物理错误实测 + 3 个漏检盲区

我们在 T1 合法解的基础上，用临时脚本**强行注入你指定的 3 类物理错误**（第 3 类同时测了开路和背面裸锡短接），真实调用 `evaluate_candidate` 的原样返回如下：

```text
=== 故意错误 1：把 R2 与 R1 强行叠在完全相同的坐标与姿态上 ===
drc_passed          = False
software_solderable = False
solderability_status= blocked_invalid
overall_score       = None
violations:
  - [ERROR | blocking_error | layer=geometry] code=body_overlap: Component body collision between R2 and R1 (coords=[(7, 3), (7, 3)])
  - [ERROR | blocking_error | layer=geometry] code=hole_overload: Hole x=7 y=3 has 2 mechanical occupants (capacity 1) (coords=[(7, 3)])
  - [ERROR | blocking_error | layer=geometry] code=hole_overload: Hole x=7 y=6 has 2 mechanical occupants (capacity 1) (coords=[(7, 6)])
  - [ERROR | blocking_error | layer=electrical] code=short_circuit: Electrical short circuit between VCC_5V and GND (coords=[(7, 6)])
  - [ERROR | blocking_error | layer=electrical] code=open_circuit: Net GND is not fully connected in conductive_graph (coords=[(1, 3), (7, 6), (4, 5)])
  - [WARNING | confirm_required | layer=soldering] code=solder_joint_at_limit: SolderJoint at x=7 y=6 has 3 attachments (at critical limit 3) (coords=[(7, 6)])

=== 故意错误 2：把穿孔飞线强行塞进已有元件引脚的孔 + 两根穿孔线塞进同一孔(15,15) ===
drc_passed          = False
software_solderable = False
solderability_status= blocked_invalid
overall_score       = None
violations:
  - [ERROR | blocking_error | layer=geometry] code=hole_overload: Hole x=7 y=6 has 2 mechanical occupants (capacity 1) (coords=[(7, 6)])
  - [ERROR | blocking_error | layer=geometry] code=hole_overload: Hole x=15 y=15 has 2 mechanical occupants (capacity 1) (coords=[(15, 15)])
  - [WARNING | confirm_required | layer=soldering] code=solder_joint_at_limit: SolderJoint at x=7 y=6 has 3 attachments (at critical limit 3) (coords=[(7, 6)])

=== 故意错误 3A：故意掐断 V_DIV 分压网络（开路） ===
drc_passed          = False
software_solderable = False
solderability_status= blocked_invalid
overall_score       = None
violations:
  - [ERROR | blocking_error | layer=electrical] code=open_circuit: Net V_DIV is not fully connected in conductive_graph (coords=[(7, 3), (6, 3)])

=== 故意错误 3B：故意在背面用裸锡把 VCC_5V 和 GND 焊盘直接短接 ===
drc_passed          = False
software_solderable = False
solderability_status= blocked_invalid
overall_score       = None
violations:
  - [ERROR | blocking_error | layer=geometry] code=bare_conductor_crossing: Bare conductor contact/crossing between tr_0004 (GND) and tr_deliberate_short (VCC_5V) (coords=[(1, 3)])
  - [ERROR | blocking_error | layer=electrical] code=short_circuit: Electrical short circuit between VCC_5V and GND (coords=[(1, 3)])
```
*(注：为节省篇幅，上面仅折叠了每组都相同的 4 条 `INFO | advisory` 级天然相邻排针脚提示，错误与警告未删一字。)*

**结论前半句**：面对正面硬刚的叠件、共孔、断线、短接，DRC **绝不放水**，全部把 `software_solderable` 拍死为 `False`、`overall_score = None`。

**⚠️ 结论后半句（审计员额外抓出的 3 个真放水盲区，均已写脚本实测证实！）**：
1. **盲区 A — 长直平行裸走线漏报连锡风险**：布线器把直线压缩成了首尾两个拐点（比如 `(0,20)->(12,20)` 只存首尾两点），而 [checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py#L802-L832) 查平行连锡时**忘了展开中间经过的焊盘**！我们实测把 `VCC` `(0,20)->(12,20)` 和 `GND` `(2,21)->(10,21)` 紧贴平行走 9 格裸锡，DRC 居然**零警告直接判 `pass_clean`**！
2. **盲区 B — 2~3 格直弯脚跨越已插元件孔漏检**：[checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py#L1025) 写的是 `for wp in br.path_points[1:-1]:`，直弯脚只有 `[起点, 终点]` 两个点，切片 `[1:-1]` 永远是空列表 `[]`！中间哪怕插着别的器件引脚把路挡死，也测不出 `sequence_conflict`。
3. **盲区 C — 3 根共线错位重叠的绝缘 OK 线逃过“最多叠 2 层”上限**：[checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py#L417-L429) 用“两两重叠区间中点”统计叠层数。把 3 根 OK 线按 `(0,22)->(10,22)`、`(0,22)->(8,22)`、`(2,22)->(10,22)` 共线叠在一起，在 `x=2..8` 明明叠了 3 层，但两两中点分别落在 `x=4, 5, 6` 三个不同孔上，每个孔只记了 2 根，实测**成功骗过 DRC 零报错**！

---

### 4. 【查求解器真本事】：`pytest` 实跑与 T1~T5 真实成绩单

#### A. `uv run pytest -v` 实测结果
- **结果**：`48 passed in 186.28s (0:03:06)`（10 个测试文件共 48 项全部通过，但总耗时高达 **3 分 06 秒**，几乎全耗在反复跑 T4 上）。
- **顺手抓到一个 Windows 隐患**：[test_cli.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/tests/test_cli.py#L20-L26) 调 `subprocess.run(..., encoding="utf-8")` 测 `--help` 时没传 `PYTHONIOENCODING=utf-8`，在非 UTF-8 管道环境下会因 Windows 默认 GBK 输出导致中文帮助信息解码报错失败。

#### B. T1 ~ T5 真实求解成绩单（`strategy_profile="easy_solder"` 默认基准）

| 电路编号 | 规模（真连线网 / 总网数） | `solve_status` | 真实耗时 | `drc_passed` | `software_solderable`（风险等级 / 总分） | 背面裸线 | 弯脚复用 | 正面飞线 | 背面 OK 线 | 未布通网 |
| :--- | :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: |
| **T1 分压+LED** | 5 器件（4 真网 / 5 总网） | `success` | **0.215 s** | `True` | `True`（`pass_clean` / **93.24 分**） | 5 | 1 | 0 | 0 | 0 |
| **T2 运放滤波板** | 16 器件（12 真网 / 14 总网） | `success` | **1.999 s** | `True` | `True`（`pass_with_risk_confirmation` / **3.86 分**） | 12 | 4 | 0 | **11** | 0 |
| *T2_NE555 对照* | *4 器件（4 真网 / 6 总网）* | *`success`* | *0.416 s* | *`True`* | *`True`（`pass_with_risk_confirmation` / 73.41 分）* | *5* | *1* | *0* | *2* | *0* |
| **T3 STM32模块板** | 20 器件（14 真网 / 35 总网） | `success` | **4.490 s** | `True` | `True`（`pass_with_risk_confirmation` / **15.20 分**） | 31 | 2 | 0 | **13** | 0 |
| **T4 模数混合(0Ω)** | 35 器件（23 真网 / 55 总网） | `success` | **28.254 s** | `True` | `True`（`pass_with_risk_confirmation` / **0.00 分**） | 38 | 4 | 0 | **19** | 0 |
| **T4 模数混合(单焊盘)** | 35 器件（24 真网 / 55 总网） | `success` | **27.591 s** | `True` | `True`（`pass_with_risk_confirmation` / **0.00 分**） | 34 | 4 | 0 | **25** | 0 |
| **T5 故意锁件冲突** | 3 器件（3 真网 / 3 总网） | `failed` | **0.001 s** | `False` | `False`（`blocked_invalid` / `None`） | 0 | 0 | 0 | 0 | 0* |

*(注：T5 因锁件 `U1` 与 `U2` 刚摆上去就重叠，在摆件阶段直接短路退出返回 `failed` 并附 `locked_conflict`，未进入布线器填 `unrouted_nets`，由 DRC 同步报出 3 条 `open_circuit` 硬错误。)*

#### C. 随机抽取 T2（运放板）3 个器件的真实落位与引脚坐标
- **`R4`（10kΩ 电阻）**：`variant=axial_flat_3`（卧焊跨 3 格），`origin=(7, 5)`，`rotation=90°`，`pin_swap_map={}`，引脚坐标：`{'1': (7, 5), '2': (7, 8)}`
- **`J3`（信号输出排针）**：`variant=standard`，`origin=(11, 2)`，`rotation=0°`，`pin_swap_map={}`，引脚坐标：`{'1': (11, 2), '2': (12, 2), '3': (13, 2)}`
- **`J2`（信号输入排针）**：`variant=standard`，`origin=(0, 1)`，`rotation=90°`，`pin_swap_map={}`，引脚坐标：`{'1': (0, 1), '2': (0, 2), '3': (0, 3)}`
- *(附 T2 换脚核查：整板 `R1, R5, R6, C3, C4` 共 5 颗无极性阻容发生了 `{'1': '2', '2': '1'}` 换脚；核心双运放 `U1` 落在 `(2, 2)`、`0°`，引脚 `1~(2,2)..8~(5,2)`，并未触发 A/B 运放子单元互换。)*

#### D. 对求解器真本事的大白话狠评
**“能连通、不撒谎，但焊起来要命！”**
1. **严重依赖背面飞 OK 线擦屁股**：因为贪心摆件器不会挪动已摆器件留走线通道，而且正面绝缘跳线（`TopInsulatedJumper`）寻路太蠢（只看紧邻 1 格空孔拉直线，T1~T4 正面飞线全是 **0 根**），导致稍微一堵就无脑改走背面 30AWG OK 线。**T2 才 12 条真网络就飞了 11 根背面 OK 线，总分被扣到只剩 3.86 分；T4 飞了 25 根 OK 线 + 18 处平行连锡高危警告 + 19 个焊盘挂满 3 根线，总分直接扣成 `0.0` 分！** 真拿这份图去电赛焊板，剥 25 根 30AWG 细漆包线能把人焊哭。
2. **15 秒超时限制形同虚设**：`solve_project` 默认 `timeout_sec=15.0`，但 T4 实际跑了 **28 秒**。原因是 [engine.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/engine.py#L90) 只在每轮外循环开头看一眼时间，[placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py#L358-L493) 内层几十万次 Python 循环里根本没有超时打断。

---

### 5. 【红绿灯总评】与最优先返工 Top 3

#### 阶段 1 ~ 4 红绿灯评级
- **阶段 1（数据结构与坐标内核）**：🟢 **扎实可用**
  - Pydantic v2 强校验、逻辑器件与物理封装彻底解耦、RFC 8785 规范化哈希、翻书式镜像与 [geometry_kernel.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/geometry_kernel.py) 本身写得非常规范。（小瑕疵：[project.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/models/project.py#L280-L286) 在模型层把引脚共孔直接抛异常炸掉，导致带共孔冲突的失败方案无法存盘交给 CLI 诊断；[AGENTS.md](file:///d:/桌面/洞洞板自动规划/PerfPilot/AGENTS.md#L3) 版本号需同步为 `2.2.0`。）
- **阶段 2（电赛元件库、网表导入与 5 个测试电路）**：🟡 **逻辑太简陋需加强**
  - 常用淘宝板型、封装库、NE5532/NE555 同封装防误换脚对照、强制核对门禁都落地了；但 **T3/T4 靠二三十条单脚悬空网凑网络规模**，且 KiCad `.net` 导入在 [ingestion.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/ingestion.py#L288-L350) 里只靠前缀字符串硬猜封装，换个器件名就全退化成电阻。
- **阶段 3（物理 DRC 裁判与评分）**：🟡 **逻辑太简陋需加强**
  - 大框架（四层架构、双图 NetTie 隔离校验、三态门控阻断导出）是对的，常规硬冲突也拦得住；但存在上面实测抓获的 **“折点压缩漏检平行连锡与弯脚跨孔”、“共线错位 3 层叠线漏检”、“`solder_access_zones` 与 `clearance_keepout_mm` 未接通”** 三处硬伤。
- **阶段 4（自动布局布线核心算法）**：🟡 **逻辑太简陋需加强（严重偏弱，擦边 🔴）**
  - 虽然没有伪造 `success`，但**把 SA 模拟退火偷换成了单遍贪心摆件**、**在 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py) 私自手写几何公式违背开发铁律**、**完全没用上 NumPy 且内层超时失灵**、**`isolation_rules`/`grounding_rules`/`solder_joints` 空转**，导致 T2（3.86 分）和 T4（0.0 分）虽然软件判通，但背面满屏 OK 线与连锡警告，离“电赛好用易焊”差距很大。

---

#### 最优先需要返工的前 3 个问题（按紧迫度排序）

1. **【P0 · 堵住 DRC 裁判的 3 个真漏检盲区】**
   - 在 [checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py) 和 [grid_state.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/grid_state.py) 中，对 `BottomBareTrace` 和 `BentLeadBridge` 的 `path_points` **先展开成逐格连续焊盘点**，再做平行连锡（`routing_solder_bridge_risk`，同时纳入无裸线连接的器件引脚焊盘）和弯脚跨占孔（`sequence_conflict`）检查；把绝缘线叠层检查改为**按离散网格段/区间扫描累计重叠层数**，堵死共线错位 3 层叠线逃逸漏洞，并把 `solder_access_zones` 和 `clearance_keepout_mm` 真正接进 DRC。
2. **【P0 · 重构阶段 4 摆件与跳线算法，把 T2/T4 从“满背飞 OK 线的 0 分板”救回来】**
   - 把 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py) 升级为真正的**模拟退火（SA）局部交换/平移回溯优化**（结合拆线重布 Rip-up & Reroute，并真正接入 `isolation_rules`、`grounding_rules` 和完整换脚组合），同时给正面绝缘跳线加上正交 A* 绕障能力，把 T2/T3/T4 的背面 OK 线数量压回 0~3 根以内，并在内层循环接入 `timeout_sec` 硬中断与 NumPy 栅格加速。
3. **【P1 · 清剿私自手写的几何公式 + 补齐空转字段】**
   - 删除 [placement.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/placement.py) 里私自手写的 `edge_margin + x * pitch_mm`、`_rotate_rect_tuple`、`_tuple_sets_overlap`，以及把 [checks.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/drc/checks.py) 里的线段-矩形/线段交点几何函数统一迁回 [geometry_kernel.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/geometry_kernel.py)（如需批量加速，也在 `geometry_kernel.py` 内统一提供 NumPy 向量化接口）；同时在 [router.py](file:///d:/桌面/洞洞板自动规划/PerfPilot/perfpilot/solver/router.py) 补齐 `RoutingSolution.solder_joints` 输出，并给 T3/T4 补上真实多端连接网络替换掉凑数的单脚悬空网。
