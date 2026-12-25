> **历史文档提示**：本文件记录 v2.1 到 v2.2 的设计修订，文件元数据显示最后修改于 2026-12-13。当前设计稿为 v3.0，当前代码与基准状态见 DESIGN.md 和 ../PROGRESS.md。本报告的一致性自检只适用于当时的文档快照，不代表当前全仓库审查结果。
# PerfPilot v2.1 → v2.2 工程架构审查与修订报告

> 本文档为 [DESIGN.md](file:///d:/桌面/洞洞板自动规划/DESIGN.md)（v2.2.0）的配套审查交付件，对应任务要求中的 **A. v2.1 问题审查表**、**C. 修改记录**、**D. 尚未解决的问题** 与 **E. 一致性自检**（完整 v2.2 设计文档见 **B**：[DESIGN.md](file:///d:/桌面/洞洞板自动规划/DESIGN.md)）。

---

## A. v2.1 问题审查表

| 编号 | 问题名称 | 严重等级 | v2.1 原文位置 | 问题原因 | v2.2 修订方式 |
| :---: | :--- | :---: | :--- | :--- | :--- |
| **R-01** | `FootprintDef` 残留逻辑属性（与逻辑器件混淆） | **P0** | §3 M2、§4.1、§4.4 A | `FootprintDef` 仍含 `default_is_polarized`、`default_swappable_pin_groups`，未能与电气/逻辑属性彻底解耦（电阻/二极管同外形不同极性，NE5532/NE555 同封装不同子单元） | 引入独立逻辑层 `PartDefinition`，清空 `FootprintDef` 逻辑字段，由 `ComponentInstance` 分别绑定 `part_def_id` 与 `footprint_id`；同步更新 ER 图、`ProjectDocument.parts` 与 API |
| **R-02** | 4 类布线缺少完整空间占用与统一物理线段原语 | **P0** | §4.3 B、§4.7 B | 4 层网格缺少正面跳线层、背面绝缘线层与焊点层，未统一描述导线高度、叠层上限、弯折半径与焊锡半径 | 扩展为 **7 层物理空间占用模型**（新增 `top_wire_occupancy`、`bottom_insulated_occupancy`、`solder_joint_occupancy`），定义统一 `PhysicalSegment` 与 4 类布线碰撞/DRC 参与矩阵 |
| **R-03** | `NetTieDef` 电气拓扑边界不够严谨 | **P0** | §3 M5、§4.5 C | 未从图模型严格区分“单焊盘直接导电桥”与“0Ω 电阻器件跨接”，易误用合并 Net ID 掩盖真实网络边界 | 明确区分 `conductive_graph`（直接导电图）与 `component_terminal_graph`（器件端口图）；永久保留原始 `net_id`，用 6 维对照表规范 DRC、布线与焊接指南行为 |
| **R-04** | `Hole`、`Pad`、`LeadTerminal`、`WireTerminal`、`SolderJoint` 概念混用 | **P0** | §4.3 B、§4.7 B | 混用 `start_pad / start_hole / target_pad`，未严格区分机械孔互斥、铜环表面贴焊与焊点过载 | 在 §4.3 B 建立五类物理微观实体模型与 6 条铁律，明确单孔互斥、表面贴焊上限、物理空间冲突与电气短路的判定边界 |
| **R-05** | `PlacementItem` 与 `MountingVariant` 字段类型不一致 | **P0** | §4.4 B vs §4.7 A | §4.4 B 已升级多矩形 `body_rects_mm: list<RectMM>`，但 §4.7 A 仍为单数 `occupied_body_rect_mm: RectMM` 且缺变换后 `courtyard` | §4.7 A 统一改为 `occupied_body_rects_mm: list<RectMM>` 并补齐 `occupied_courtyard_mm: RectMM` |
| **R-06** | `signal_integrity` 评分存在过度承诺 | **P1** | §1.3、§3 M5、§4.8 B | 仅基于几何距离/去耦距离/分区计算，未建模回流阻抗、回路面积与寄生 RLC，不宜冠以专业 SI 名称 | 全文更名为 **`signal_layout_score`**，策略名同步改为 `signal_layout_first`；明文声明其为启发式布局分，专业 SI 留作 V2+ 独立模块 |
| **R-07** | DRC 对封装天然相邻引脚处理过于宽泛 | **P1** | §3 M5、§4.8 B | 简单排除 DIP/排针相邻引脚虽减少误报，但未区分实际误触、布线引入风险、封装天然风险与焊点过载 | 建立 4 类 `risk_origin` 分级：实际接触必报硬 `error`；布线引入报 `warning`+扣分；封装天然相邻记 `info` 并**强制写入万用表 `must_not_short` 必检清单**；焊点过载单独校验 |
| **R-08** | 布局与布线的硬约束/软目标优先级表述分散 | **P1** | §3 M4、§4.8 | 硬约束与软目标未集中列表对照，需再次强调 `partial` 绝不可误作可焊接方案 | 在 §3 M4 显式列出硬约束 vs 软目标分层体系，规定硬约束为不可妥协门禁，`partial` 恒为 `software_solderable = false` |
| **R-09** | 未区分“软件约束通过”与“真实样机实焊通过” | **P1** | §4.8 A–B | 仅用 `solderable` 一词容易把软件 DRC 通过等同于现实必可焊通 | 拆分为 `DrcAndScoreReport.software_solderable` 与 `LayoutCandidate.prototype_verification`（含 `prototype_verified`、烙铁/焊锡/通电记录），新增 `record_prototype_verification` 接口 |
| **R-10** | 缺少 1:1 镜像打印比例校准与物理引脚互换标注规范 | **P1** | §3 M6、§4.9 | 未防范打印机“自动适应页面”缩放风险；双运放换脚后未规定焊台必须显式标出物理引脚号 | 新增 `PrintCalibrationSpec`（50mm X/Y 标尺、10 孔 = 25.40mm 校验线、100% 打印警告）与 `pin_label_policy`（`U1 物理 7 脚（原网表 Pin 1）`） |
| **R-11** | 缺少 `schema_version` 迁移与回滚规范 | **P1** | §4.2 | 仅有版本号字段，未定义旧工程如何升级、不兼容字段怎么处理、失败如何回滚 | 新增 §4.10 完整版本迁移机制（写前无损备份、链式迁移、`_unmapped_legacy_fields` 保留、语义歧义阻断、失败原子回滚） |
| **R-12** | 9 项数据结构边界条件未明文收口 | **P1** | §4.2–4.8 | 包括 `active_candidate_id` 引用校验、`BoardSpec` 尺寸自洽、`NetDef` 误伤 NC/单脚网、评分阈值硬编码、弯脚半径、烙铁头进入方向、`value/part_number` 合并字段等 | 新增 §4.11 边界校验不变量；补齐 `ComponentInstance.nc_pins`、`value`/`part_number` 拆分、`SolderAccessZone`、`ScoringConfig` 版本化配置、`BentLeadBridge.min_bend_radius_mm` |
| **R-13** | `SolveJob` 与 API 读写副作用语义需收紧 | **P1** | §5.2–5.3 | 未明确进度单调性、取消/失败保留策略、重试语义、`upsert_footprint` 乐观锁以及 `suggest_constraints` 零副作用约束 | 补齐 `SolveJob` 严格单调进度、`save_partial_on_cancel`、重试新建 `job_id`；`suggest_constraints` 严守零写副作用纯 `read`；`upsert_footprint / upsert_part_definition` 明确 `scope` 与 `expected_revision` |
| **R-14** | 基准测试覆盖面偏窄 + §7 版本号笔误 | **P2** | §6、§7 | 仅有 5 组电路，缺故障注入、随机稳定性、1:1 打印实测、双模式 NetTie 与物理冲突专项；§7 残留 “v2.0 Schema” 笔误 | 扩充 §6 为“T1~T5 核心电路 + 10 类专项测试矩阵”（含输入、预期与量化验收标准）；修正 §7 为 v2.2 |

---

## C. 修改记录（v2.1 → v2.2）

| 序号 | 修改内容 | 修改原因 | 影响模块 | 涉及 API / JSON Schema 变更 | 旧工程文件兼容性影响 |
| :---: | :--- | :--- | :--- | :---: | :--- |
| **C-01** | 新增 `PartDefinition` 实体与 `ProjectDocument.parts`；从 `FootprintDef` 移除 `default_is_polarized / default_swappable_pin_groups`；`ComponentInstance` 拆分 `value`（必填）与 `part_number`（可选）并新增 `part_def_id / nc_pins / subunit_assignments / instance_overrides` | 彻底解耦逻辑器件与纯物理封装，杜绝共用 DIP-8 封装导致跨芯片误换脚 | M1, M2, M4, M5, M6, M7 | **是**（JSON Schema 结构拆分；新增 `upsert_part_definition`） | **破坏性（Major/Minor 迁移需映射）**：v2.1 工程升级至 v2.2 时，需将原 `FootprintDef` 极性/可换脚与 `ComponentInstance` 型号信息迁移为 `PartDefinition`，歧义项触发 §4.10 人工确认 |
| **C-02** | 扩展 4 层网格为 **7 层物理空间占用模型**；新增五类微观实体（`Hole / Pad / LeadTerminal / WireTerminal / SolderJoint`）与统一 `PhysicalSegment` 原语；`RoutingSolution` 增加 `solder_joints` 与 `physical_segments` | 完整表达 4 类连线的空间占用、焊点负载、叠线高度与孔/焊盘分离规则 | M4, M5, M6 | **是**（`RoutingSolution`、`BoardSpec` 新增字段） | **向后兼容迁移**：缺省 `solder_joint_max_attachments = 3`，`solder_joints` 与 `physical_segments` 可由旧版 `placements + routing` 确定性重建 |
| **C-03** | 重构 `NetTieDef` 语义为双图模型（`conductive_graph` vs `component_terminal_graph`），新增 6 维语义对照与 `SolderingStep.phase = "net_tie_bridge"` | 防止错误合并原始 `net_id`，精准区分单焊盘直接导电与 0Ω 电阻器件跨接 | M3, M4, M5, M6 | **是**（`NetTieRealization` 新增 `implementation`、`SolderingStep.phase` 枚举扩展） | **向后兼容迁移**：旧版 `NetTieDef` 按 `implementation` 字段平滑映射 |
| **C-04** | `PlacementItem` 修正 `occupied_body_rects_mm: list<RectMM>` 并增加 `occupied_courtyard_mm: RectMM` | 修复 v2.1 与 `MountingVariant.body_rects_mm` 类型不一致 | M4, M5, M8 | **是**（字段更名与新增） | **向后兼容迁移**：由 `origin + rotation + variant` 经 `geometry_kernel` 重新计算生成 |
| **C-05** | `signal_integrity` → `signal_layout_score`、`signal_first` → `signal_layout_first`；`solderable` → `software_solderable`；新增 `PrototypeVerification` 与 `ScoringConfig` | 避免过度承诺 SI 仿真与绝对可焊性，使评分阈值版本化可配置 | M5, M7, M8 | **是**（字段更名；新增 `record_prototype_verification` 接口） | **向后兼容迁移**：直接重命名键并注入默认 `ScoringConfig(v2.2)` |
| **C-06** | 强化 DRC 焊接层 4 类 `risk_origin` 分级；`SolderAccessZone` 增加烙铁头进入方向与最小清除半径 | 既不因 DIP 相邻引脚刷屏误报，也不漏检真实接触与天然高危相邻脚检查 | M2, M5, M6 | **是**（`DrcViolation` 新增 `risk_origin`；`solder_access_zones` 结构细化） | **向后兼容迁移**：旧版 `GridPoint` 迁移为 `{ pad_offset, approach_cone_side: "any", min_clear_radius_mm: 2.0 }` |
| **C-07** | `SolderingGuide` 新增 `print_calibration`（50mm/25.4mm 校准标尺）与 `pin_label_policy`（物理引脚优先标注） | 防打印机自动缩放导致纸模孔距错位；防双运放换脚后对照缺口焊错 | M6, M8 | **是**（`SolderingGuide` 新增必填字段） | **向后兼容迁移**：旧指南标为 `is_outdated = true`，按当前方案一键重建即可 |
| **C-08** | 新增 §4.10 `schema_version` 迁移回滚规范与 §4.11 数据边界校验不变量（`NetDef` 允许 `single_pin_floating`、`BoardSpec` 几何自洽等） | 提升工程持久化健壮性与边界合法性，避免误伤 NC/单脚测试网 | M1, M2, M7, 存储层 | **是**（`NetDef` 新增 `net_status`） | **向后兼容迁移**：旧版 `nodes.length == 1` 自动标为 `single_pin_floating` |
| **C-09** | 完善 `SolveJob` 单调进度、`save_partial_on_cancel`、重试新建 `job_id` 与全表接口权限/副作用一致性；扩展 §6 为 10 类专项测试矩阵；修正 §7 版本笔误 | 确保异步作业与 Agent 并发写操作语义严谨无歧义，强化工程验收体系 | M4, M7, 测试体系 | **是**（`SolveJob` 新增 `parent_job_id / save_partial_on_cancel`；接口表补齐 `scope / expected_revision`） | **无影响**（运行时作业与测试规范变更，不影响静态工程文件） |

---

## D. 尚未解决的问题（诚实标注待确认项）

以下 6 项涉及真实物理工艺实验数据或工程实现阶段标定，在当前文档阶段**刻意不编造拍脑袋常数**，需在 V1.0 原型与实物实焊阶段确认收口：

1. **焊锡扩散半径（`estimated_fillet_radius_mm`）与 `solder_joint_max_attachments` 经验阈值**
   - **原因**：不同尺寸烙铁头（刀头 K vs 尖头 I）、焊锡丝直径（0.6mm vs 0.8mm）与镀锡铜线粗细（0.5mm vs 0.8mm）会导致实际焊点体积差异显著；当前暂定默认 `solder_joint_max_attachments = 3` 仅作为初始经验值。
   - **需确认信息**：在 V1.0 实焊 T2/T3 淘宝标准 1.8mm 焊盘板时实测“1 根引脚 + 2 根 0.5mm 镀锡线”与“1 根引脚 + 1 根 0.8mm 线 + 1 根 30AWG OK 线”的可焊极限与相邻连锡率，据此标定默认参数。
2. **`ScoringConfig` 各子项归一化阈值与惩罚斜率**
   - **原因**：例如“每增加 1 根正面跳线扣多少分”“背面 OK 线与正面跳线的相对惩罚比”目前缺乏大样本对比验证，过早写死公式可能导致排序失真。
   - **需确认信息**：在 V1.0 求解器跑通 T1~T5 及随机稳定性测试后，人工盲评多组生成结果并校准 `ScoringConfig` 初始参数表。
3. **绝缘导线同格最大叠层数（`max_stacked_insulated_wires`）与热/机械风险**
   - **原因**：30AWG OK 线（外径 ~0.58mm）在背面叠加 2~3 层很容易贴平，而 24AWG 硅胶线（外径 ~1.5mm）在正面叠加 2 层就已达 3mm 高度。
   - **需确认信息**：是否将叠层上限按 `wire_outer_diameter_mm` 累计总高度（如正面 `≤ 2.5mm`、背面 `≤ 1.5mm`）替代单一层数 `≤ 2`，待 V1.0 几何内核编码前拍板。
4. **立创 EDA 标准版与专业版“导出标准网表”的具体方言差异**
   - **原因**：立创 EDA 标准版与专业版导出的 Protel / KiCad / JSON 网表在封装字段名、位号格式与引脚编号上存在细节差异，且软件版本更新会微调导出格式。
   - **需确认信息**：从用户常用立创 EDA 版本导出 3 份真实样例网表（含运放、排针、淘宝模块）作为 M1 解析器黄金测试用例。
5. **非矩形复杂器件是否需要引入多边形碰撞（`body_polygon_mm`）**
   - **原因**：v2.2 采用 `body_rects_mm: list<RectMM>`（多子矩形并集）平衡精度与 V1.0 开发成本，但对于带圆弧散热片或斜角 SMA 底座仍为外接矩形近似。
   - **需确认信息**：在收集电赛常用 30~50 种器件封装清单后，评估是否有真实器件无法用 2~3 个子矩形准确包络，决定是否推迟至 V2。
6. **V2.0 专业 `si_analyzer` 的建模边界与输入成本**
   - **原因**：洞洞板缺少完整参考地平面，手工走线高度与介质厚度不均，高频（如 >10MHz）寄生电感/电容难以仅凭 2D 网格精确仿真。
   - **需确认信息**：后续若做 V2.0 `si_analyzer`，需明确其适用频率上限（例如仅针对音频/低频精密模拟回路面积与共阻抗压降估算，而不盲目涉足射频传输线仿真）。

---

## E. 一致性自检报告

对升级后的 [DESIGN.md](file:///d:/桌面/洞洞板自动规划/DESIGN.md)（v2.2）执行了全文关键词检索与跨章节交叉核对，自检结果如下：

| 自检维度 | 检查方法与内容 | 核对结果 |
| :--- | :--- | :---: |
| **1. 版本号一致性** | 全文检索 `v2.0 / v2.1 / 2.1.0`：标题、§4.2 `schema_version`、§7 V1.0 均已统一为 `v2.2 / 2.2.0`（仅在 §4.10 链式迁移示例与 §6.2 故障注入用例中按需提及旧版本 `2.0.0/2.1.0`，以及 §7.4 的 V2.0 长期里程碑） | **通过** |
| **2. 旧术语彻底清理** | 全文检索已废弃名称：`signal_integrity`（0 处）、`signal_first`（0 处）、`occupied_body_rect_mm` 单数（0 处）、`default_is_polarized / default_swappable_pin_groups`（0 处）、`part_number / value` 合并写法（0 处）、无前缀的 `` `solderable` ``（0 处） | **通过** |
| **3. ER 图与数据结构对齐** | 核对 §4.1 Mermaid ER 图与 §4.2–4.9 字段表：`ProjectDocument` 均包含 `parts (PartDefinition)` 与 `footprints (FootprintDef)`；`ComponentInstance` 同时引用二者；`LayoutCandidate` 包含 `PrototypeVerification`；`RoutingSolution` 展开为 `PhysicalSegment` | **通过** |
| **4. 逻辑与物理彻底解耦** | 核对 §3 M2、§4.4 A/B、§4.5 A：`FootprintDef` 零逻辑电气属性，`PartDefinition` 独立承载 `is_polarized / swappable_pin_groups / swappable_subunits`，`ComponentInstance` 通过 `part_def_id + footprint_id` 绑定 | **通过** |
| **5. 物理层、微实体与 DRC 映射** | 核对 §4.3 B（5 类微实体）、§4.3 C（7 层占用）、§4.7 B（4 类布线参与矩阵）与 §3 M5（4 层 DRC）：每类布线写入图层、终端模式、跨线规则与 DRC 检验项完全一一对应 | **通过** |
| **6. 双图 NetTie 跨章节闭环** | 核对 §3 M4/M5/M6、§4.5 C 六维对照表、§4.9 `SolderingStep.phase` 与 §6.2 第 5 类测试：`single_pad_bridge` 与 `zero_ohm_resistor` 在 `conductive_graph`、`component_terminal_graph`、DRC、布线与焊接步骤中的语义 100% 一致 | **通过** |
| **7. API 权限、副作用与异步契约** | 核对 §5.1–5.3：所有写操作均要求 `expected_revision`；`suggest_constraints` 与 `run_drc_evaluate` 均为零副作用 `read`；`upsert_part_definition`、`upsert_footprint`、`record_prototype_verification` 均已补齐入表；`SolveJob` 进度单调、取消/失败/重试语义闭环 | **通过** |
| **8. 约束遵守检查** | 确认未提前生成任何实现代码文件，仅产出纯设计文档与审查报告 | **通过** |
