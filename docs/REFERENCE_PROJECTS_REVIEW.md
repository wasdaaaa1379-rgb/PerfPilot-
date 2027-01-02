# 阶段 10B 开源洞洞板参考仓库源码级调研与半自动交互式工作台技术方案

> **调研基线**：PerfPilot `HEAD = origin/master = af47e67e058ad01a6059b53304f527532bc7f9e9`
> **文档日期**：2027-01-02
> **范围说明**：本轮仅做外部参考仓库源码/文档调研、PerfPilot 现有架构源码审计与阶段 10B 半自动交互式工作台技术方案设计，不修改任何 PerfPilot 生产代码、测试或基准工程。当前自动化验证基线保持 `CMD-051`，`G12` 回归问题备忘保留，`prototype_verified` 保持 `false`。

---

## 第 1 章：参考仓库元数据、版本与许可证核查总表

三个外部参考仓库均独立浅克隆（`git clone --depth 1`）于 PerfPilot 主仓库之外的 `D:\桌面\洞洞板自动规划\_reference_repos\` 目录。以下元数据均来自本轮实测 `git symbolic-ref --short HEAD`、`git log -1`、根目录文件清单以及各仓 `LICENSE` / `NOTICE.md` / `package.json` / `README.md` 原文核验：

| 维度 | `perfboard-layout` | `HoleRoute3D` | `Perfboard-AutoRoute-3D` |
| :--- | :--- | :--- | :--- |
| **仓库 URL** | `https://github.com/qieguangel/perfboard-layout.git` | `https://github.com/november-is-your-birthday/HoleRoute3D.git` | `https://github.com/Tomjiang678/Perfboard-AutoRoute-3D.git` |
| **本地独立路径** | `D:\桌面\洞洞板自动规划\_reference_repos\perfboard-layout` | `D:\桌面\洞洞板自动规划\_reference_repos\HoleRoute3D` | `D:\桌面\洞洞板自动规划\_reference_repos\Perfboard-AutoRoute-3D` |
| **默认分支** | `master` | `main` | `main` |
| **最新提交 SHA** | `9fbe29bce4a12a7f8f8d23530cba7e66a584b2e4` | `51fa540f22250e40f074cb3bb9f4ae9ef422f439` | `7a29d54ca9e2131f38f38d887858de233ea136b6` |
| **最新提交日期** | `2026-08-06 00:57:50 +0800` | `2026-11-21 20:19:23 +0800` | `2026-12-09 20:19:07 +0800` |
| **最新提交主题** | `v2.2: 新增 Windows EXE 桌面版` | `v3.5.6：版本号与 CHANGELOG 归档` | `更新文档` |
| **技术栈与构建方式** | 原生 HTML/CSS/JS + Canvas 2D，通过 `build.py` 拼接为单文件 `perfboard-v2.2.html`；外层可选 Electron 43 + `electron-builder` 打包 Windows 便携 EXE | 基于上游 `Perfboard-AutoRoute-3D-Windows` v2.0.0 压缩产物（React + Three.js + Electron `app.asar`）的非官方补丁版；通过 `patches/apply_all.py` 对 `src/` 压缩 bundle 打补丁、`build_asar.py` 重打包 | React 19 + TypeScript 5.8 + Vite 7 + Three.js 0.184 + Web Worker + Electron 33（全部运行代码位于 `apps/web`；`backend/` 与 `packages/` 仅为占位目录） |
| **实际 LICENSE / 清单核验结论** | **无开源许可证**：根目录无 `LICENSE`/`COPYING`；`package.json` 仅设 `"private": true` 且无 `license` 字段；全仓检索 `license\|MIT\|GPL\|Apache\|版权\|许可` 命中 0 条。按著作权法默认「保留所有权利（All Rights Reserved）」。 | **混合许可（核心应用代码无开源授权）**：根目录 `LICENSE` 与 `NOTICE.md` 明确限定 MIT（`Copyright (c) 2026 Kai`）**仅适用**于该仓原创外围脚本、测试夹具与文档（`build_asar.py`、`tools/`、`harness/`、`.github/`、`README.md`、`CHANGELOG.md`、`NOTICE.md`、`docs/`）；**不适用**于 `src/` 下衍生自上游 v2.0.0（当时无 LICENSE）的应用代码及针对其生成的补丁。 | **明确宽松开源许可（MIT License）**：根目录 `LICENSE` 原文为标准 MIT License（`Copyright (c) 2026 Tomjiang678`）；`apps/web/package.json` 声明 `"license": "MIT"`；`README.md` 亦声明 MIT 开源，要求使用、修改或分发时保留原始版权声明与许可证声明。 |
| **合规使用边界** | **严禁复制、摘抄或搬运任何源码**；仅可参考其公开文档与外部可见产品功能、高层架构边界与历史复测教训。 | **严禁复制、摘抄或搬运 `src/` 与 `patches/` 下的应用及补丁代码**；仅可参考其 MIT 文档（`README.md`、`CHANGELOG.md`、`docs/*.md`）中记录的外部功能交互设计与算法思路。 | **允许精读源码与评估算法/模块思想复用或改写**；若在 PerfPilot 中直接移植任何实质算法结构或代码逻辑，必须在对应模块与第三方许可声明中保留 `Copyright (c) 2026 Tomjiang678` 及 MIT License 全文。 |

---

## 第 2 章：三仓库源码级深度对比（重点详审 `Perfboard-AutoRoute-3D`）

本章围绕半自动交互式洞洞板工作台的 8 个核心能力维度展开对比。对具备明确 MIT 许可的 `Perfboard-AutoRoute-3D` 进行源码级逐项核查并标注精确文件路径、行号与函数/接口名；对无明确应用代码开源许可的 `perfboard-layout` 与 `HoleRoute3D`，严格遵守许可红线，仅基于其公开文档与目录职责描述外部可见行为与高层设计思路，不摘抄其实现代码。

### 2.1 八维度能力总览矩阵

| 能力维度 | `Perfboard-AutoRoute-3D`（MIT，源码实核） | `HoleRoute3D`（混合许可，仅文档/高层思路） | `perfboard-layout`（无许可，仅文档/高层思路） |
| :--- | :--- | :--- | :--- |
| **1. 交互编辑** | 3D 视图内指针拖拽、90° 旋转、2 脚/自定义封装单脚弯折调跨距、属性面板改脚距/排距、落点统一碰撞校验；无 2D 视图联动，拖动中无红/绿实时碰撞着色 | 基于上游 3D 交互，新增多选编组整体拖动/旋转、空格顺时针旋转（拔起后允许旋转）、`+90°/-90°` 右键菜单、走锡起点与共线红黄提示、透视双面视图 | 纯 2D Canvas 工作台，支持格点吸附、框选、编组（G/U）、整体拖动/旋转（Ctrl+R）/翻转（H/V）、Multisim 风格双/单击正交焊锡画线与橡皮擦；无 3D 视图、无网表约束 |
| **2. 自动布局** | `autoPlacement.ts` 在 Web Worker 内执行两阶段放置（硬约束优先 + 连通度排序贪心初始放置）与基于真实布线质量预算的局部邻域优化/交换 | 沿用上游自动放置框架，通过缓存引脚孔位与减少字符串构造加速并扩大候选评估预算，补充元件库极性与 TO-92 E-B-C 物理槽位映射 | **无自动布局**（纯手工绘图工具，文档明确声明不做网表与自动布局） |
| **3. 自动布线** | `autoRouter.ts` 在 Web Worker 内跑多轮带拥塞/拐弯/引脚保护代价的 A* + 有限 rip-up & reroute；支持锁定手工线与电源母线；底层走锡 + 跳线两类原语 | 沿用并扩展上游路由器：文档记录参考 freerouting 局部拆线与 VTR PathFinder 拥塞历史，增加铜线树多源寻路、54 秒超时截止与最佳验证态回退 | **无自动布线**（纯手工焊锡/飞线绘制，支持共线焊锡段自动合并） |
| **4. 局部重布** | 移动/旋转/改封装时通过 `updateComponentGeometry.ts` → `invalidateComponentRouting.ts` **按受影响网络整网清线**（保留无关网络）；另存在图剪枝 `removeComponentRoutes.ts` 但未接入主流程；无独立「仅补未连通网」按钮 | 明确提供「继续布线（增量布线）」按钮：保留已有全部走锡与跳线，仅对物理未连通分支补线，并在无待补块时仍重跑 DRC；移动已布线元件时旧线不自动跟随，需用户先清受影响旧线再重布 | 移动器件时已连接焊锡/飞线不跟随，无自动重布；仅支持手工删单段焊锡并自动分裂前后走线 |
| **5. 飞线提示** | **仅用于自动布局内部评分**（`autoPlacement.ts` `buildPlacedAirwires` 计算曼哈顿 MST 长度与交叉数），`renderer3d/boardObjects.ts` **未渲染可视化飞线层**，仅通过 `drc.pinStatuses` 和 `failedNetDetails` 展示断路 | **已实现可视化飞线层**：按实际铜箔连通性计算未连通引脚对，在背面/透视视图以灰色直线渲染，连通后自动消失 | 仅有手工绘制的装饰性「飞线」图元，并非由网表与连通图驱动的 ratsnest 提示线 |
| **6. 元件锁定** | 双轨制：`PlacedComponent.mounted` 锁 UI 拖动/弯脚/转接板编辑；`ComponentLockConstraint`（`lockPosition` / `lockRotation`）在自动放置前覆盖 `mounted`。注意 `useAutoPlacement.ts` 会先重置全部 `mounted=false`，仅保留 `component_lock` 约束 | 沿用上游 `mounted`（放置 `M` / 拔起 `U`）与 AI 锁定约束；拔起后允许旋转，施工 DRC 自动排除 `mounted=false` 的拔起元件 | 无求解器锁定概念；仅支持框选编组（编组后禁止单独选中成员器件） |
| **7. 撤销重做** | 主工程文档（`useProjectDocument.ts`）采用**全文档不可变快照栈**，上限 `MAX_UNDO_HISTORY = 50`，**仅支持 Undo、不支持 Redo**；子模块自定义封装编辑器（`history.ts`）实现了 `{past, present, future}` 60 步 Undo/Redo | 文档记录将主工程撤销上限提升至 **200 步** 并补齐 **Redo（`Ctrl+Shift+Z`）**，整组操作合并为单步撤销，三极管脚序归一化与编辑合并为单步撤销 | 使用 `CommandManager` 命令模式（100 步 Undo/Redo）；架构文档明确总结历史缺陷：部分命令闭包状态错误，重构目标要求改为受影响实体前后快照事务 |
| **8. 网表兼容** | 支持 KiCad S-expression `.net`、嘉立创/立创 EDA Protel 2 `.net`（按内容特征嗅探）与 Multisim 双文本报告（网表 + 交叉引用），配合 `PinProfile` 用户补录工作台处理无脚号器件 | 支持 KiCad `.net`、Protel/Protel2 `.net`、Multisim 双报告，并**新增嘉立创专业版 `.enet`（JSON）**，保留声明脚数与器件类别信息；明确拒绝不含引脚号的 `.cir` SPICE 网表 | **不支持网表导入**，仅支持工具自有布局 JSON 读写与工作区管理 |

---

### 2.2 八维度深度源码/架构剖析

#### 1. 交互编辑（拖拽、旋转、变体/跨距切换、网格吸附、碰撞提示、2D/3D 联动）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - **指针拖拽与相机防冲突**：`apps/web/src/components/Perfboard3DViewport.tsx`（L311–L433）在 `onPointerDown` 中通过 `isMoveShortcutPressed(event, dragMoveModifier)`（L695–L706，支持 `shift`/`alt`/`ctrl`/`none`）判定进入整件拖动或单脚弯折，并调用 `event.currentTarget.setPointerCapture(event.pointerId)` 与 `setOrbitEnabled(false)` 临时冻结 Three.js 轨道控制器，松手或取消时恢复 `setOrbitEnabled(true)`。
  - **网格吸附与两段式提交**：拖动过程中 `onPointerMove`（L357–L382）通过 `getGridPositionFromPointer(event)`（L545）将射线求交结果吸附到整型孔位坐标，直接操纵 Three.js 场景对象 `moveComponentObject`（L655）或 `replaceComponentPreview` 做轻量视觉预览，不触发 React 状态提交；仅在 `onPointerUp`（L383–L417）坐标变化时调用 `onMoveComponent` 或 `onMovePin` 写入文档并记入撤销栈。
  - **跨距调整与单脚弯折**：`apps/web/src/features/layout/manualPlacement.ts`（L26–L81）实现 `bendComponentPin`，允许未放置（`!component.mounted`）的 2 脚可弯脚器件（`isManuallyBendable`）或自定义封装在 `spacingLimits(kind).leadSpacing` 范围内自由拉伸脚距（甚至支持斜向 `dx, dy` 跨孔），属性面板（`useComponentActions.ts` L107–L127 `handleUpdateSelected`）也支持修改 `leadSpacing`、`rowSpacing`、`sameSidePitch` 并重建 `pinOffsets`。
  - **统一落点合法性校验（重要设计模式）**：`apps/web/src/features/layout/placementValidity.ts`（L17–L60）定义 `checkComponentPlacement(project, candidate, options)`，把「越界检查 + 占用格重叠 `componentsOverlap` + 硬禁布区 `region_keepout`」收口为手动拖动与自动放置共用函数。源码注释（L10–L15）明确指出：此前手动拖动、自动放置与 DRC 三条路径各自实现合法性判定，导致「手动能拖入禁布区、自动放置不允许、DRC 却漏报」的口径分裂。
  - **局限**：该仓仅有 Three.js 3D 视口，无 2D 纸模/原理图联动；且 `onPointerMove` 拖动预览期未实时调用 `checkComponentPlacement` 给出红/绿碰撞反馈，只有在 `onPointerUp` 落点后由 `handleMoveComponent`（`useComponentActions.ts` L47–L51）静默拒绝并弹回。
- **`HoleRoute3D`（文档/高层思路）**：基于上游 3D 交互，在 `docs/release-v3.0.0.md` 与 `docs/release-v3.3.0.md` 中记录了多项工程易用性补强：走锡工具提供实时黄/红合法性提示（起点黄环、共线黄、不共线红）；`Ctrl` 多选器件时临时关闭相机平移/旋转以解决视角漂移；支持多选整组拖动/旋转/拔起，并限制「先拔起再旋转」以显式提醒旋转会使既有铜箔失效；透视模式（`T`）同时展示正背面走线与飞线。
- **`perfboard-layout`（文档/高层思路）**：`src/js/` 采用分层模块职责（`datamodel.js`、`hittester.js`、`renderer.js`、`app-events.js`、`app-components.js`、`app-solder.js`、`app-edit.js`、`command.js`），纯 2D Canvas 交互在格点命中与多选/编组变换上反馈直接，但其 `docs/项目核心架构与目标方案.md` 指出：共享可变状态对象缺少显式工具状态机生命周期，容易在 `mousedown`/`mousemove`/`mouseup`/`cancel` 之间遗漏状态清理，因此提出 `ToolController` 统一生命周期抽象。

#### 2. 自动布局

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - 入口位于 `apps/web/src/features/layout/autoPlacement.ts`（`autoPlaceComponents` L123–L158），经 `autoPlacement.worker.ts` 放入 Web Worker 异步执行，通过 `AutoPlacementProgressReporter` 向主线程上报阶段与百分比，并支持 `AbortController` 中途取消（`useAutoPlacement.ts` L53–L104）。
  - **两阶段流程**：
    1. `createInitialPlacement`（L160–L265）：先将已锁定元件（`component.mounted`）登记进占用集 `occupied`，再分两批放置可移动元件——先放带 `component_in_region` / `component_on_board_edge` 硬约束的元件，再按网络连通度（`connectionDegree`）与庭院面积降序放置其余元件。单件候选评分（`findPlacement` L267–L359）结合 `airwireScore`、同网节点复用（面包板）和有限次局部路由预估。
    2. `optimizePlacement`（L482–L554）：在有限路由评估预算（`RouteEvaluationBudget`）下，每轮用 `focusComponents` 聚焦高代价器件，枚举邻域位姿（`generateLocalCandidates` L556–L592，含 2 脚斜向/拉伸变体 `generateDiagonalCandidates`），先用快速成本 `estimateRouteCost` 排序，再调用真实布线 `routeQualityForComponents` 择优，无改进时尝试两件交换 `findImprovingSwap`（L594–L634）。
  - **与 PerfPilot 的差异**：`Perfboard-AutoRoute-3D` 允许 2 脚元件斜向跨孔（`diagonalVectors` L832–L847），且未建模 PerfPilot 的异网裸排针 >= 7.62mm 间距、双运放/逻辑门子单元换脚（`pin_swap_map`）和烙铁可达区 `solder_access_zones`。
- **`HoleRoute3D`（文档/高层思路）**：`docs/release-v3.0.0.md` 记录通过缓存引脚孔位与消除热点字符串构造将自动放置提速约 2.3 倍，并借此扩大了候选评估预算；未改动根本放置模型。
- **`perfboard-layout`（文档/高层思路）**：无自动布局。

#### 3. 自动布线

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - 入口位于 `apps/web/src/features/routing/autoRouter.ts`（`autoRouteBoard` L156–L274），经 `autoRoute.worker.ts` 放入 Web Worker 执行。
  - **走线原语与约束**：洞洞板仅建模两类原语——`BottomTrace`（反面走锡）与 `JumperRoute`（跳线，且在 `renderer3d/boardObjects.ts` L298–L301 中洞洞板跳线仍画在背面不同高度层，通过 `computeJumperCrossLevels` L351–L424 计算避让跨层高度）。
  - **搜索与拆线重布**：每轮先通过 `seedFixedTraces`（L711–L727）与 `seedFixedJumpers`（L730–L750）灌入 `locked: true` 的手工线路和约束生成的 `power_rail` 母线，再用 `seedRoutingKeepouts`（L788–L799）写入禁布区。对每个网络调用 `routeMultiPinNet`（L321–L442），内部结合引脚逃逸候选（`generatePinEscapeCandidates` L276–L319）、带拥塞/拐弯/引脚保护代价的 A*（`routeNetWithAStar` L626–L709），并在单网跳线过多时调用 `ripUpBlockingRoutes`（L946–L984）拆除最多 `MAX_RIP_UPS_PER_FAILURE` 条非锁定阻挡网络并累加 `congestionBias`。
  - **异步防覆盖守卫（值得借鉴）**：`apps/web/src/features/routing/useRoutingActions.ts`（L78–L104）在异步 Worker 返回后，通过引用比对（`current.id === sourceProject.id` 且 `components`/`board`/`routing`/`constraints`/`importState` 均未变化）防止「布线期间用户修改了板面，旧异步结果回来静默覆盖新编辑」的竞态缺陷。
- **`HoleRoute3D`（文档/高层思路）**：MIT 文档 `docs/routing-algorithms.md` 记录了独立设计的跳线缩减流水线：铜线树多源寻路 → 确定性多网络顺序比较 → 逐条跳线试探底层替代路径并局部拆除阻挡自动网络（保护手工线/锁定线/禁布区）→ 累计格点历史拥塞代价 → 全程 54 秒截止时间保护且始终返回已通过完整电气校验的最佳状态，超时不丢原有线路。
- **`perfboard-layout`（文档/高层思路）**：无自动布线，仅手工正交绘制与共线自动合并。

#### 4. 局部重布（移动器件或改线后的增量拆线与受影响网络重布）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - **统一几何变更失效入口**：`apps/web/src/features/project/updateComponentGeometry.ts`（L11–L30）封装所有可能移动引脚坐标的操作（移动、旋转、改脚距、弯脚），通过 `samePinCells(current, updated)`（L32–L41）检测任意引脚落孔是否变化；若变化则调用 `invalidateComponentRouting`（`features/routing/invalidateComponentRouting.ts` L9–L37）。
  - **按网络粒度清线**：`invalidateComponentRouting` 找出所有包含该器件的网表网络 `nets`，保留所有无关网络的走线与跳线，仅清除受影响网络的 `traces`/`jumpers`/`failedNets`，并清空过期的 `drc`/`diagnostics`。这一策略实现简洁且避免局部断头铜箔，但缺点是：
    1. 未检测移动后的**器件本体**是否撞上原本属于「无关网络」的跳线孔或走线；
    2. 仅删除受影响网络，**未自动触发受影响网络的局部重布**，用户仍需手工重跑整板自动布线（此时仅保留带 `locked: true` 的手工线，其它未锁定的自动走线会在重跑时被整板重写）。
  - **未接入的细粒度剪枝模块**：仓库中另存在 `apps/web/src/features/routing/removeComponentRoutes.ts`（L11–L155 `removeRoutesToComponent`），实现了从被删除/移动引脚出发、遇分支（度 > 1）或其余有效端点（`terminalCells`）即停止的图剪枝（`pruneDeletedBranches` L58–L95）及保留走线切分压缩（`splitRetainedTrace` L97–L125）。全仓检索证实该函数目前未被任何生产文件调用，属于预留/历史模块。
- **`HoleRoute3D`（文档/高层思路）**：`docs/release-v3.0.0.md` 与 `README.md` 记录了「继续布线（增量布线）」工作流：保留板上现有全部走锡与跳线（无论自动还是手工），按实际铜箔连通分量识别仍未连通的网络并仅补齐缺失连接，同时返回「新增走锡 N 段、跳线 M 条、仍有 K 个网络未连通」的摘要。但移动已布线元件后，旧线同样不会自动跟随或自动清理，需用户手动删旧线再点继续布线。
- **`perfboard-layout`（文档/高层思路）**：无网表与自动重布；仅在手工删段时支持把一条多段焊锡从中间切分为两条独立走线。

#### 5. 飞线提示（ratsnest 未连通提示线的计算、更新与视觉表达）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - `apps/web/src/features/layout/autoPlacement.ts`（L1370–L1402 `buildPlacedAirwires`）实现了基于 Prim 曼哈顿最小生成树（MST）的飞线集合构建：按网络收集已放置引脚，合并同一板内固有电节点（面包板五孔排），迭代寻找已连通组与未连通组间曼哈顿距离最小的引脚对生成 `Airwire { from, to, net }`。
  - 但检索 `apps/web/src/renderer3d/` 与 `Perfboard3DViewport.tsx` 证实，**该仓未在 3D 视口中渲染实时可视化飞线**，断路反馈仅依赖运行 DRC 后的 `PinRouteStatus`（引脚圆环颜色）与 `failedNetDetails` 文本列表。
- **`HoleRoute3D`（文档/高层思路）**：`README.md`、`docs/release-v3.0.0.md` 与 `docs/release-v3.3.0.md` 记录新增「飞线层」开关：基于实际铜箔（走锡 + 跳线）的连通分量计算每个网络尚未连通的引脚对，以灰色直线在背面/透视视图中绘制；随着手工或自动布线把连通分量合并，对应飞线实时消失。同时 `docs/release-v3.3.0.md` 记录了一个典型交互坑：背面走锡在顶视图被隐藏时，用户点击「继续布线」后只见飞线消失、不见走线，误以为布线失败——因此补充了明确的结果摘要与透视双面显示。
- **`perfboard-layout`（文档/高层思路）**：飞线为手工拉出的虚线连接图元，无网表连通计算。

#### 6. 元件锁定（锁定数据模型、UI 状态、求解器尊重边界）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - 存在两套独立机制：
    1. **元件实例级 `mounted: boolean`**（`types/project.ts` L263）：在 UI 交互中充当放置/锁定开关——`mounted=true` 时禁止 3D 拖拽（`Perfboard3DViewport.tsx` L378）、禁止单脚弯折（`manualPlacement.ts` L32）、禁止修改或移除转接板（`Workspace.tsx` L224–L284、`useComponentActions.ts` L118/L143）。
    2. **约束级 `ComponentLockConstraint`**（`types/project.ts` L368–L374）：显式拆分 `lockPosition: boolean` 与 `lockRotation: boolean`，在 `features/constraints/execution.ts`（L12–L41 `prepareComponentsForConstraints`）中映射为 `mounted` 和运行期临时字段 `rotationLocked`。
  - **关键边界与潜在陷阱**：`useAutoPlacement.ts`（L48–L52）在每次运行自动放置前会**先把所有元件的 `mounted` 统一复位为 `false`**，再调用 `prepareComponentsForConstraints` 仅对显式存在 `component_lock` 约束的元件重新置 `mounted = true`。这意味着用户在 UI 中手工按下 `M` 放置（`mounted = true`）的元件，如果没有配套写入 `component_lock` 约束，在下次自动放置时会被直接冲掉。此外，该仓未建模引脚互换（`pin_swap_map`），因此未涉及锁定与换脚的冲突问题。
- **`HoleRoute3D`（文档/高层思路）**：沿用上游 `mounted`（放置 `M`/拔起 `U`）与约束锁定体系，并在 `CHANGELOG.md`（F18）明确记录施工 DRC 会排除 `mounted=false` 的拔起元件；线路层面通过 `locked` 保护手工走线/跳线不被自动布线或深度优化拆除。
- **`perfboard-layout`（文档/高层思路）**：无锁定求解器概念，仅通过编组控制整体编辑边界。

#### 7. 撤销重做（undo/redo 栈粒度、状态快照 vs 命令模式、内存边界）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - **主工程文档层**：`apps/web/src/features/project/useProjectDocument.ts`（L9, L26–L64）采用**整份 `PerfboardProject` 不可变快照栈**（`undoStackRef: PerfboardProject[]`），容量硬上限 `MAX_UNDO_HISTORY = 50`，在统一提交入口 `commitProject` 中先经 `invalidateDrcIfInputsChanged`（`projectTransitions.ts` L4–L23）自动作废过期 DRC，再把 `current` 压栈；**仅提供 `undo()`，未实现 `redo()`**。
  - **子编辑器历史工具**：`apps/web/src/features/userPackage/model/history.ts`（L1–L38）则提供了标准纯函数式双栈 `{ past, present, future }`，支持 `commitHistory`（默认 `limit = 60`）、`undoHistory` 与 `redoHistory`，新提交清空 `future`。
  - **工程粒度启示**：全文档不可变快照实现极其简单、彻底避免「多实体联动作业（如移动器件 + 清线 + 作废 DRC）撤销漏还原」问题；在洞洞板典型规模（10–60 器件、JSON 数十 KB）下，50–100 步不可变快照的内存占用在数 MB 量级，远优于脆弱的细粒度逆向命令闭包。
- **`HoleRoute3D`（文档/高层思路）**：`docs/release-v3.3.0.md` 与 `CHANGELOG.md` 记录把主工程撤销上限提升至 200 步、补齐 `Ctrl+Shift+Z` 重做，并将多选整组操作和派生数据归一化（如三极管脚序归一化）收敛到单次提交中，避免按一次 `Ctrl+Z` 后被副作用立即覆盖或需连按多次。
- **`perfboard-layout`（文档/高层思路）**：`docs/项目核心架构与目标方案.md`（3.3 节与 4.4 节）记录了命令模式（`src/js/command.js`，100 步）在演进过程中的教训：合并焊锡、拆组、混合拖动等复杂操作若用零散闭包手写 `undo()`，极易在边角路径丢失被合并的原走线或还原错误坐标；最终结论是复杂操作必须统一在执行前/后捕获 `before`/`after` 快照，`redo` 直接恢复 `after` 而不再重跑带副作用算法。

#### 8. 网表兼容（支持格式、引脚/封装映射边界）

- **`Perfboard-AutoRoute-3D`（MIT 源码核查）**：
  - `apps/web/src/features/import/kicadNetlistParser.ts`（L36–L53 `parseImportFiles`）按文件内容而非扩展名自动分发三种格式：
    1. **KiCad S-expression `.net`**：完整解析 `libparts` 引脚名/类型、封装与网表节点，配合 `pinLibraryGenerated.json` 补齐引脚元数据。
    2. **Protel 2 `.net`（嘉立创/立创 EDA）**（`protelNetlist.ts` L1–L90）：嗅探 `PROTEL NETLIST` 或 `DESIGNATOR` 方括号块 + 圆括号网络块；因格式不含 `libparts`，按位号前缀和值/封装关键词推断类别，再查内置器件引脚模型补齐引脚名与电源脚，推断不出时降级为回退占位封装并明确告警。
    3. **Multisim 文本报告（双文件：网表 + 交叉引用）**（`multisim/multisimReport.ts` L1–L90）：按固定列宽与 `RefDes` / 分隔线识别，剥离电源符号与多单元后缀（`U1A` → `U1` + `A`）；对未知型号不猜测脚序，而是送入 `PinProfilesDialog.tsx` 由用户补录物理脚数与「逻辑脚 → 物理脚」映射表（`PinProfile`），补录前拒绝放置。
  - 工程化亮点：`removeFileData`（`kicadNetlistParser.ts` L86）在重新导入同名文件时按 `sourceFile` 清除旧贡献数据，防止同脚残留旧网造成假短路。
- **`HoleRoute3D`（文档/高层思路）**：在 KiCad / Protel2 / Multisim 基础上，于 v3.4+ 增加**嘉立创 EDA 专业版 `.enet`（JSON）**解析（`CHANGELOG.md` L319–L370），保留原理图声明的完整脚数（解决 DIP-8 仅连 1、2 脚时 Protel 误判为 2 脚的问题）与封装几何信息，并明确对无引脚号的 `.cir` SPICE 网表拒绝导入并给出原因。
- **`perfboard-layout`（文档/高层思路）**：不支持任何网表格式。

---

## 第 3 章：PerfPilot 现有核心架构源码级审计（结合半自动交互需求）

本章基于对 PerfPilot `HEAD = af47e67` 19 个核心源码文件的逐行核查，围绕半自动交互式工作台的 5 个关键技术难点给出精确问题定位与架构衔接方案。

### 3.1 `LockedPlacement` 对 `pin_swap_map` 的保护缺口

#### 源码核查证据

1. **数据模型缺失字段**：`perfpilot/models/constraints.py` L95–L101 定义 `LockedPlacement` 仅含 4 个字段，完全不包含 `pin_swap_map`：
   - `refdes: str`、`origin: GridPoint`、`rotation: RotationDeg`、`variant_id: str`。
2. **布局求解器强行清空换脚映射**：
   - `perfpilot/solver/placement.py` L275–L297（`_build_comp_meta`）：当 `is_locked=True` 时，L297 硬编码执行 `swaps_per_var.append([{}] if is_locked else _candidate_pin_swaps(comp, part, var))`，将锁定器件的合法换脚集合截断为唯一空字典 `[{}]`。
   - `perfpilot/solver/placement.py` L1253–L1320（`place_components` 阶段 1）：处理每条 `lp in constraints.locked_placements` 时，L1303 硬编码调用 `_resolve_pin_coords(meta.logical_pins, phys_pts_xy, {})`，随后 L800–L815（`_slot_to_placement_item`）输出 `pin_swap_map={}`。
3. **求解主引擎虽在后处理跳过锁定件，但无法补救初始清零**：
   - `perfpilot/solver/engine.py` L239（`_dip_orient_consistent`）、L1247（`_fast_polish_large_board`）、L1631（局部润色 `locked_set`）均通过 `locked_set = {lp.refdes for lp in project.constraints.locked_placements}` 跳过锁定器件，但上游 `place_components` 已经把该器件的 `pin_swap_map` 归零。
4. **DRC 几何层未校验锁定换脚一致性**：
   - `perfpilot/drc/checks.py` L487–L501（`run_geometry_drc` 第 4 项）仅比对 `pl is None or pl.origin != lp.origin or pl.rotation != lp.rotation or pl.variant_id != lp.variant_id`；若某候选方案中器件位置/旋转/变体相同但 `pin_swap_map` 被篡改或与锁定值不符，`locked_placement_violation` 不会触发。
5. **工程级不变量未校验 `locked_placements` 的 `pin_swap_map` 与变体合法性**：
   - `perfpilot/models/project.py` L96–L224 定义了完整的 `validate_pin_swap_map(part_def, variant, pin_swap_map, instance_overrides)`（覆盖 4.11 节 #5.1–#5.4 逻辑脚存在性、物理脚存在性、子单元/组换脚合法性、单射与共享物理脚规则），但在 `ProjectDocument._validate_project_invariants`（L294–L434）中仅对 `candidate.placements`（L366）调用，未对 `constraints.locked_placements` 执行校验。
6. **Web 服务层尚未暴露锁定状态**：
   - `perfpilot/web/service.py` L1168–L1192 构建 `placements_overlay` 时仅输出 `refdes`、`value`、`variant_id`、`rotation`、`origin_label`、`pins`，未携带 `is_locked`、`pin_swap_map` 与 `constraints.locked_placements`，也无锁定/解锁 API。

#### 实际缺陷后果

当自动求解器或用户在半自动工作台中为双运放（如 `LM358` 子单元 A/B 互换）、四与非门（`74HC00` 子单元互换）、4 脚轻触开关（`switch_tact` 脚对交换）或无极性 2 脚阻容（1↔2 翻转）应用了非空 `pin_swap_map`，随后用户锁定该器件并触发重求解或局部重排时：
- `placement.py` 会静默把该器件的 `pin_swap_map` 抹成 `{}`，导致逻辑脚落到错误物理孔位；
- 若用户此前已按换脚后的孔位保留了部分走线或手工线，会产生错网短路、开路或弯脚源脚不匹配（`bent_lead_source_mismatch`）；
- `compute_candidate_content_hash`（`project.py` L250–L271）将 `effective_constraints`（含 `locked_placements`）纳入哈希，缺少 `pin_swap_map` 也使锁定约束本身无法完整描述器件电气位姿。

#### 向后兼容扩展方案

1. **模型扩展（不破坏旧 `.perfproj.json`）**：
   - 在 `perfpilot/models/constraints.py` 的 `LockedPlacement` 中新增可选字段：
     - `pin_swap_map: dict[str, str] | None = None`
   - 语义约定与旧文件兼容：
     - 旧 `.perfproj.json` 反序列化时缺省为 `None`（零迁移成本，仍保持 `schema_version = 2.2.0` 兼容）。
     - 当 `pin_swap_map` 为显式 `dict`（含 `{}` 或非空映射）时，视为**严格锁定换脚映射**（规范化去掉 `k == v` 的恒等项后比较）；当为 `None` 时，为兼容既有 `benchmarks.py` L522–L523 等历史调用，`placement.py` 默认使用 `{}`，而 `checks.py` 对 `lp.pin_swap_map is None` 不报换脚失配（仅校验 `origin`/`rotation`/`variant_id`）；半自动工作台发起锁定操作时，一律显式写入当前 `PlacementItem.pin_swap_map` 的规范化副本（非 `None`）。
2. **统一校验与不变量闭环**：
   - 在 `ProjectDocument._validate_project_invariants`（`project.py`）中遍历 `self.constraints.locked_placements`：验证 `refdes` 存在、`variant_id` 属于该器件封装，且当 `lp.pin_swap_map is not None` 时调用 `validate_pin_swap_map(part_def, variant, lp.pin_swap_map, comp.instance_overrides)`。
   - 在 `placement.py` `_build_comp_meta`（L275–L297）新增 `locked_pin_swap_map: dict[str, str] | None = None`，当 `is_locked` 时将 `swaps_per_var` 设为 `[dict(locked_pin_swap_map or {})]`，并在 L1303 传入该映射调用 `_resolve_pin_coords`；同时校验锁定器件与其它锁定器件无孔位/本体/裸排针冲突。
   - 在 `drc/checks.py` L487–L501 增加：若 `lp.pin_swap_map is not None`，将 `pl.pin_swap_map` 与 `lp.pin_swap_map` 均按 `{k: v for k, v in m.items() if k != v}` 规范化后比对，不一致则触发 `locked_placement_violation`（`severity="error"`）。

---

### 3.2 移动/旋转/换变体/锁定器件后的线路失效判定与增量保留策略

在 PerfPilot 中，任何单件或多件位姿编辑（拖拽 `origin`、旋转 `rotation`、切换 `variant_id`、修改合法 `pin_swap_map`、锁定/解锁 `is_locked`）必须基于**4 类权威走线单一真相源**重新判定哪些已有线路失效、哪些可保留、哪些网络需要重布。

#### 关键前提：忽略过期缓存，从 4 类权威走线重建状态

- 源码核查证实：`perfpilot/drc/grid_state.py` L82–L265（`expand_routing_to_segments`）与 L283–L583（`project_board_state`）已经贯彻单一真相源原则：
  - 始终从 `bottom_bare_traces`、`bent_lead_bridges`、`top_insulated_jumpers`、`bottom_insulated_wires` 4 个列表重建 `PhysicalSegment` 与 `ProjectedBoardState`；
  - `routing.physical_segments`（L97–L121）仅在 `(source_routing_id, layer, net_id, waypoints)` 完全匹配时提供 `stack_order`，几何变化后自动忽略；
  - `routing.solder_joints`（L512–L543）仅合并非已知路由 ID 的合成夹具项，自动忽略已移动引脚或旧走线的过期缓存。
- 因此，编辑事务中在修改 `placements` 或剔除失效走线后，**必须清空并重算 `routing.physical_segments`（经 `expand_routing_to_segments` + `_assign_stack_orders`）与 `routing.solder_joints`（经 `project_board_state`）**，严禁直接复用编辑前的缓存列表。

#### 逐类对象失效判定矩阵

设本次编辑涉及的器件集合为 $M$，变更前后的位姿分别为 $P_{\text{old}}$ 与 $P_{\text{new}}$（含引脚集合 `old_pins` / `new_pins`、本体矩形 `new_bodies`、禁空区 `new_keepouts`）。

| 路由/附属对象（代码实际类名与位置） | 触发失效的充分条件 | 处理动作与约束说明 |
| :--- | :--- | :--- |
| **`BottomBareTrace`**（注：需求描述简称 `BareMetalTrace`，代码实际类名为 `BottomBareTrace`，`models/layout.py` L82–L105） | 1. 端点脱节：`start_pad` 或 `end_pad` 落在某被移动器件的旧引脚孔，且新布局中该孔不再属于 `tr.net_id`；<br>2. 异网穿透：经 `gk.expand_ortho_grid_path(tr.path_points)` 展开后的任意孔位落入新布局中的异网引脚孔或 NC 阻塞孔（触发 `short_circuit`）；<br>3. 1 格拖锡/裸线相邻冲突：因新落位异网引脚导致 `bare_conductor_crossing` 或 `bare_conductor_clearance` 违例；<br>4. 所属网络中存在任意引脚坐标变化的器件（保守整网失效模式 vs 精准剪枝模式，见下文）。 | 失效则从 `bottom_bare_traces` 移除，并将 `tr.net_id` 记入 `affected_nets`；若未触及任何失效条件则原样保留。 |
| **`BentLeadBridge`**（`models/layout.py` L108–L145） | 1. 源器件失效：`br.source_refdes` 在 $M$ 中且（位置/旋转/变体/换脚导致 `source_physical_pin` 坐标 $\neq$ `path_points[0]`，或新封装 `allow_bent_lead=False`，或长度超过 `max_bent_lead_grids`）；<br>2. 目标脱节：`br.target_pad` 所在旧引脚已移走且新布局无同网可达节点；<br>3. 沿途堵孔：展开后的中间点 `expanded[1:-1]` 落入新器件引脚孔、安装孔或禁布区（`checks.py` L1890–L1905 `sequence_conflict`）；<br>4. 异网穿透：展开路径碰触新异网引脚或与新保留裸线交叉。<br>**特别注意**：`ProjectDocument._validate_project_invariants`（`project.py` L396–L433）会在模型验证阶段对 `BentLeadBridge` 源脚坐标/归属网络不匹配直接抛 `ValueError`，因此编辑提交前**必须先清理失效 `BentLeadBridge`**，否则连保存草稿都会触发验证失败。 | 失效即移除并将 `br.net_id` 加入 `affected_nets`；若需保留为普通走线，需在局部重布阶段重新走 `promote_traces_to_bent_leads`（`lead_router.py` L34–L182）按新位姿安全升级。 |
| **`TopInsulatedJumper`**（`models/layout.py` L148–L169） | 1. 端孔占用/脱节：`start_hole` 或 `end_hole` 被新器件引脚占用（`hole_overload`），或原连接的同网焊盘/走线已消失导致该孔变为孤立点；<br>2. 撞击平面高墙：任一线段与新器件的 `occupied_body_rects_mm`、引脚 ±0.9 mm 保护框或 `clearance_keepout_mm` 相交（`checks.py` L1607–L1680，触发 `jumper_flush_conflict` / `jumper_adjustable_conflict` / `clearance_keepout_conflict`，严格禁 2.5D 叠放）；<br>3. 端孔落入越界/禁布区。 | 失效即移除并将 `jp.net_id` 加入 `affected_nets`；未碰墙且两端仍有效连接同网的跳线可保留。 |
| **`BottomInsulatedWire`**（`models/layout.py` L172–L194） | 1. 端点脱节：`start_pad` 或 `end_pad` 落在被移走的旧引脚且无剩余同网导体连接；<br>2. 焊点超载或异网焊盘短路：端点落入新落位的异网引脚孔；<br>3. 遮挡新器件烙铁可达区（`checks.py` L1559–L1588 `solder_access_blocked`，虽为 `confirm_required` 告警，局部重布时应优先纳入重布候选以消除阻挡）。 | 硬失效（端点脱节/异网接触）直接移除并记入 `affected_nets`；仅触发 `solder_access_blocked` 时可保留并在 DRC 中标示，或由用户一键局部重布时重算。 |
| **`TestPointPad`**（`models/layout.py` L209–L217） | 1. `realization_mode == "dedicated_pin"`（或 `paired_gnd_mode == "dedicated_pin"`）时，测试针孔位被新器件引脚占用（`test_point_hole_conflict`）或其 ±0.65 mm 方框与新器件本体重叠（`test_point_body_conflict`，`checks.py` L559–L645）；<br>2. `tp.pad` 或 `tp.paired_gnd_pad` 在移除失效走线后不再属于对应网络（`test_point_net_mismatch` / `test_point_gnd_mismatch`）。 | 失效测试点移除并在局部重布完成后调用 `router.py` L63–L206 `_realize_test_points` 针对新状态重新生成；未冲突且仍属原网的测试点保持原位。 |
| **全局器件级连带失效（异网裸排针间距）** | 移动/旋转/锁定 `header_interface_mode == "bare_clip"` 排针或邻近其他排针后，任意异网排针引脚间切比雪夫距离 `< 3` 格（`< 7.62 mm`，`checks.py` L36 `BARE_HEADER_MIN_CHEBYSHEV_GRIDS = 3` 及 L389–L485）。 | 属于器件位姿硬错误（`bare_header_insufficient_clearance`），无法靠重布解决；前端拖动即时标红提示，后端落点后由 `run_geometry_drc` 报阻断错误并阻断导出。 |

#### 受影响网络集合与保留走线集合的精确计算流程

1. **受影响器件识别**：比较 $P_{\text{old}}$ 与 $P_{\text{new}}$，仅当器件的引脚物理坐标、本体矩形、`clearance_keepout_mm` 或 `variant_id` 发生变化时纳入变更集合 $M$（纯锁定/解锁不改变几何，不拆任何线，仅更新 `is_locked`、`constraints.locked_placements` 并重算哈希与 DRC）。
2. **第一阶段——失效线路剔除**：
   - 将所有与 $M$ 存在电气连接的网络记为 `pin_moved_nets`（前提是对应器件的引脚坐标实际改变）。
   - 对 4 类走线逐条执行上述碰撞与归属检查：
     - 碰撞到新本体/引脚高墙/异网引脚/占孔的任意线路（即使不属于 `pin_moved_nets`）全部剔除，将其 `net_id` 加入 `collided_nets`；
     - 对 `pin_moved_nets`，**阶段 10B 第一版采用「整网失效剔除 + 保留无关网络」**（与 `Perfboard-AutoRoute-3D` `invalidateComponentRouting.ts` 同口径，但补充了上述跨网碰撞检查和 `BentLeadBridge` / `TestPointPad` 专项清理），保证零悬空残枝和零 `ProjectDocument` 不变量异常；后续可按需升级为图剪枝保留同网未动分支。
   - 令 `affected_nets = pin_moved_nets ∪ collided_nets`，剩余线路构成 `preserved_routes`。
3. **第二阶段——基于 `conductive_graph` 重建连通性与 `unrouted_nets`**：
   - 用 `(P_new, preserved_routes)` 调用 `project_board_state`，按 `checks.py` L926–L967 同口径构建无向连通图 `conductive_graph`（含 `preconnected_groups`、`internal_shorted_pin_groups` 与 4 类保留走线）。
   - 对每个 `net_status != "single_pin_floating"` 且节点数 $\ge 2$ 的网络求连通分量：凡存在 $\ge 2$ 个含器件引脚的连通分量，均生成 `UnroutedNet(net_id, disconnected_components, reason="interactive_edit_invalidated")` 写入 `routing.unrouted_nets`，并依据 `disconnected_components` 计算曼哈顿最小生成树（MST）边作为实时飞线（ratsnest）下发前端。
   - 若 `routing.unrouted_nets` 非空，将候选 `solve_status` 置为 `"partial"`，严格满足 `LayoutCandidate._validate_candidate_consistency`（`layout.py` L423–L433）。

---

### 3.3 实时重新 DRC 链路与性能边界

#### 后端权威 DRC 同口径原则

- PerfPilot 的四层 DRC 全部收口在 `perfpilot/drc/evaluator.py` L33–L141 `evaluate_candidate`：
  1. `run_geometry_drc`（`checks.py` L139–L902）：越界、禁布区、本体/净空冲突（严禁 2.5D 叠放）、异网裸排针 >= 7.62 mm、锁定合规、单孔容量 <= 1、测试点碰撞、裸线交叉/间距、绝缘线叠层数/高度、隔离规则、网络规则；
  2. `run_electrical_drc`（`checks.py` L905–L1269）：结构性网表错误、双图 NetTie 校验、短路、断路与 `unrouted_nets`、接地拓扑；
  3. `run_soldering_drc`（`checks.py` L1272–L1588）：三层连锡风险（封装固有 / 布线引入 / 工艺拥挤）、焊点附着数上限、背面 OK 线推荐上限、`solder_access_zones` 烙铁可达区遮挡；
  4. `run_craft_sequence_drc`（`checks.py` L1591–L1969）：正面跳线 vs 元件高墙/可调件/禁空区、裸线正交、弯脚源脚/长度/分叉/占孔顺序冲突、焊接指南 DAG 顺序校验；
  5. `compute_metrics` / `compute_sub_scores` / `compute_overall_score`（`drc/scoring.py`）。
- **红线**：半自动交互编辑后的任何状态评估，必须直接调用上述 `evaluate_candidate`，不得自建简化版后端 DRC，也不得跳过任何一层检查。

#### 拖动中与落点后的分层策略与性能边界

| 阶段 | 执行位置 | 职责与计算内容 | 口径边界 |
| :--- | :--- | :--- | :--- |
| **拖动中（PointerMove，高频 60fps）** | 浏览器前端（原生 JS，零网络请求） | 1. 孔位整型网格吸附（`pitch_mm = 2.54`）；<br>2. 轻量几何提示：板界外框检测、与其他器件 `occupied_body_rects_mm` / `clearance_keepout_mm` 的 AABB 重叠标红、与 `bare_clip` 异网排针切比雪夫距离 `< 3` 格标红、与既有 `top_insulated_jumpers` 线段相交预警；<br>3. 橡皮筋飞线动态更新（跟随拖动器件新引脚实时重绘受影响网络的草稿连接线）。 | **仅为交互辅助预览，不产生 DRC 结论，不写入工程状态**。前端界面需标注「拖动预览，松手后由后端运行完整四层 DRC」。 |
| **落点后（PointerUp / 按钮提交）** | 本地 Python 后端（`127.0.0.1` HTTP API） | 1. 调用 `geometry_kernel` 精确计算新 `pin_grid_map`、`occupied_body_rects_mm`、`occupied_courtyard_mm`、`board_access_edge`；<br>2. 执行 3.2 节线路失效判定与 `unrouted_nets`/飞线重建；<br>3. 同步调用完整 `evaluate_candidate`（四层 DRC + 评分）；<br>4. 若用户勾选「移动后自动局部重布」，仅对 `affected_nets` 在保留其余线路前提下调用增量 PathFinder，重布完成后再跑一次 `evaluate_candidate`。 | **唯一权威 DRC 真值**；单次 `evaluate_candidate` 仅评估 1 份候选（无退火/布线搜索循环），在 10–30 器件板上毫秒级可返回（具体毫秒数需在阶段 10B-1 实测基准中记录）；若触发增量局部重布，设置独立短超时（如 2–5 秒）且支持前端最新请求序号丢弃过期响应（沿用 `app.js` L14 `previewRequestSeq` 模式）。 |

---

### 3.4 候选方案恢复、编辑草稿、撤销重做与 `storage.py` 持久化边界

#### 现有存储与会话结构核查

- `perfpilot/models/project.py` L274–L293：`ProjectDocument` 持久化 `revision`、`constraints`、`candidates: list[LayoutCandidate]`、`active_candidate_id`、`soldering_guide`、`audit_log`。
- `perfpilot/storage.py`：
  - `save_project`（L114–L163）提供 `expected_project_revision` 乐观并发检查（失配抛 `RevisionConflictError`）、写盘前调用 `create_snapshot`（L95–L111）在 `.snapshots/pre_save_<ts>_<hex>.perfproj.json` 保留原始字节无损备份、递增 `revision` 并追加 `AuditLogEntry`、原子写盘（`_atomic_write_bytes` L74–L87）。
  - `rollback_snapshot`（L189–L227）支持按 `snapshot_id` 原子回滚并保留 `pre_rollback` 备份。
  - `record_prototype_verification`（L424–L496）将 `PrototypeVerification` 强制绑定到 `compute_candidate_content_hash` 与实时 DRC 结果；当 `prototype_verified=True` 且实时 DRC 未通过时拒绝记录（L449–L453）。
- `perfpilot/web/service.py`：
  - `WorkbenchService`（L131–L143）在内存中持有 `self._doc` 与 `self._saved_path`，通过 `threading.RLock` 保护；
  - `run_solve`（L615–L660）将新求解结果**追加**到 `doc.candidates` 并切换 `active_candidate_id`，保留所有历史自动求解候选；
  - `select_candidate`（L662–L670）可随时在 `doc.candidates` 间切换激活候选。

#### 半自动交互编辑的状态分层与持久化设计

1. **绝不静默破坏历史自动求解候选（Copy-on-Edit 派生候选）**：
   - 当用户对某个自动求解候选（如 `cand_easy_solder_1`）发起首次交互编辑（移动/旋转/换变体/换脚/手工删线或画线）时，后端**保留原自动求解候选完整不变**，从其深拷贝派生一个独立的手工修订候选（如 `cand_easy_solder_1_edit1`，并在 `LayoutCandidate` 或操作日志中标记来源，注意若保持 `schema_version = 2.2.0` 零破坏兼容，无需强行改坏必填 schema，直接以 `candidate_id` 命名规范 + `candidate_revision` 递增表达即可），并将 `active_candidate_id` 指向该编辑候选；
   - 同一编辑会话中的后续连续修改原地更新该编辑候选的 `placements`、`routing`、`evaluation`、`candidate_revision` 与 `candidate_content_hash`，同时把前一步快照推入内存撤销栈；
   - 用户随时可在候选方案列表中点击原自动求解候选（`POST /api/candidate/select`）一键切回，或基于原自动候选重新分叉编辑。
2. **双层撤销体系（会话内存 Undo/Redo 栈 vs 磁盘 `.snapshots/`）**：
   - **会话级内存 Undo/Redo 栈（位于 `WorkbenchService` 内，每工程独立，上限 100 步）**：采用类似 `Perfboard-AutoRoute-3D` `history.ts` 的不可变双栈 `{ past, future }`，单条快照仅存储编辑可变切片：`{ candidates, active_candidate_id, constraints_locked_placements, soldering_guide }`（通过 Pydantic `model_copy(deep=True)` 构造，与 `netlist`/`parts`/`footprints` 解耦，内存可控）；每次交互编辑/锁定/局部重布入栈并清空 `future`，`POST /api/edit/undo` 与 `POST /api/edit/redo` 原子恢复并重算实时 DRC 视图；切换或重新打开工程时清空内存栈。
   - **磁盘级持久化（`storage.py`）**：仅当用户显式点击「保存工程」时调用 `save_project`，触发 `.snapshots/pre_save_*` 无损快照与 `revision + 1`；内存编辑期间自动标记 `dirty = true`（通过比较当前内存文档与最近落盘内容的哈希/编辑计数推导），**不自动覆写磁盘上已冻结的工程文件（如 `projects/ne555_pwm_auto.perfproj.json`）**。
3. **`candidate_content_hash` 与 `prototype_verified` 联动红线**：
   - 每次交互编辑或锁定变更后，必须重新调用 `compute_candidate_content_hash`（`project.py` L250–L271）更新当前编辑候选的 `candidate_content_hash`；
   - 只要 `candidate_content_hash` 发生变化：
     1. 必须将编辑候选上的 `prototype_verification` 置为 `None`（保留原历史候选的 `prototype_verification` 不受影响），确保 `prototype_verified` 在界面与导出数据中严格显示 `false`，严禁编辑后的布局继承旧方案的实焊认证；
     2. 若 `doc.soldering_guide` 存在且其 `candidate_content_hash` 不等于新哈希，自动将其 `is_outdated` 置为 `True`（与 `project.py` L436–L455 `is_soldering_guide_outdated` 完全一致）。

---

### 3.5 正式导出硬门禁闭环核查

通过逐行核查 `guide_builder.py`、`exporter.py`、`web/service.py` 与 `web/server.py`，确认现有硬门禁链路如下，并明确半自动编辑态的闭环要求：

1. **导出前双重实时校验（`perfpilot/export/guide_builder.py` L419–L905）**：
   - 第一重门禁（L426–L460）：先调用 `find_structural_netlist_errors(project.netlist, project.parts)`，存在任何结构性硬错误立即抛出 `ExportBlockedError`；再调用实时 `evaluate_candidate`（绝不轻信缓存的 `cand.evaluation`），只要 `not live_eval.software_solderable or live_eval.solderability_status == "blocked_invalid"`，立即抛出 `ExportBlockedError`（附带 `hard_errors` 与 `unrouted_nets` 明细）。
   - 第二重门禁（L874–L895）：生成依赖 DAG 焊接指南 `SolderingGuide` 后，再次调用 `evaluate_candidate(..., soldering_guide=guide)` 校验弯脚折弯顺序无 `sequence_conflict` 且 `software_solderable` 仍为 `True`，否则仍阻断。
2. **原子零文件写盘保证（`perfpilot/export/exporter.py` L235–L292）**：
   - `export_3d_viewer_file`（L235–L247）与 `export_manufacturing_package`（L250–L292）均在解析目标路径与调用 `_atomic_write_text` 之前先执行 `_build_soldering_guide_with_live_eval`。因此一旦门禁抛出 `ExportBlockedError`，导出目录中**写出 0 文件**。
3. **Web API 422 阻断与只读诊断视图隔离（`perfpilot/web/service.py` L693–L810、`perfpilot/web/server.py` L127–L131）**：
   - `WorkbenchRequestHandler._handle_exception`（`server.py` L127–L131）将 `ExportBlockedError` 统一映射为 HTTP `422 Unprocessable Entity`（`{"error": ..., "code": "export_blocked"}`）。
   - `GET /api/preview/3d`（`service.py` L750–L756）与 `POST /api/export`（`service.py` L760–L810）均直接调用 `_build_soldering_guide_with_live_eval`，因此在半自动编辑态只要存在以下任意情形，3D 正式视图与 5 份正式制造资料全部返回 `422` 且写出 0 文件：
     - 存在未布通网络 / 飞线（`routing.unrouted_nets` 非空，或 `run_electrical_drc` 检出 `open_circuit`）；
     - 存在结构性网表硬错误；
     - 存在任意四层 DRC 硬错误（`body_overlap`、`hole_overload`、`bare_header_insufficient_clearance`、`locked_placement_violation`、`jumper_flush_conflict`、`short_circuit`、`solder_joint_overload`、`bent_lead_source_mismatch` 等）。
   - `GET /api/preview/svg`（`service.py` L693–L748）在捕获 `ExportBlockedError` 时降级返回 `diagnostic_only=True` 的只读诊断 SVG（前端 `app.js` L899–L904 显示醒目警告横幅），严禁写盘或开放正式下载。
4. **阶段 10B 必须守住的新增门禁细节**：
   - 半自动交互画布的 2D 编辑视图属于**编辑/诊断画布**（可展示未连通飞线、碰撞标红与只读背面铜箔），**严禁把编辑画布 SVG 直接当作 1:1 正式打印图纸下载**；正式 5 份制造资料必须继续唯一经由 `POST /api/export` → `export_manufacturing_package` 生成；
   - 严禁为了「编辑中方便看 3D」而放松 `/api/preview/3d` 的硬门禁。若未来需要「编辑态草稿 3D 示意」，必须放在独立显式标记的只读诊断端点（且不可导出 `board_3d.html`），绝不能削弱 `/api/preview/3d` 与 `export_3d_viewer_file` 的 `422` 硬门禁。

---

## 第 4 章：结合 PerfPilot 的三类技术取舍结论

本章节结合 PerfPilot 的架构守线（Python 标准库后端 + 零外链原生 HTML/CSS/JS 前端、离线本地单文件存储、7 层手焊物理模型与四层硬门禁 DRC），明确哪些可借鉴、哪些必须围绕 PerfPilot 重写、哪些明确拒绝引入。

### 4.1 可复用模块 / 算法思想

以下内容均来自 MIT 许可的 `Perfboard-AutoRoute-3D`（或公开架构文档中无版权代码依赖的通用设计模式）；若直接移植 `Perfboard-AutoRoute-3D` 的算法结构，需按 MIT 要求保留 `Copyright (c) 2026 Tomjiang678` 及 MIT 许可声明：

| 借鉴项 | 来源与许可依据 | 在 PerfPilot 中的适配方式（零技术栈切换、零联网依赖） |
| :--- | :--- | :--- |
| **1. 统一单点几何变更与受影响网络失效收口（`updateComponentGeometry` + `invalidateComponentRouting` 模式）** | `Perfboard-AutoRoute-3D`（MIT）`features/project/updateComponentGeometry.ts`、`features/routing/invalidateComponentRouting.ts` | 在 PerfPilot 新增 `perfpilot/solver/interactive_edit.py`（Python），把移动、旋转、换变体、换脚、删线、加线统一收口为一个事务函数；先检测位姿/引脚变化，再结合 PerfPilot 的 4 类走线高墙/测试点/弯脚规则剔除失效线路并重建 `unrouted_nets`。 |
| **2. 曼哈顿 MST 实时飞线计算（`buildPlacedAirwires` 算法思想）** | `Perfboard-AutoRoute-3D`（MIT）`features/layout/autoPlacement.ts` L1370–L1402；以及 `HoleRoute3D` MIT 文档对「按实际铜连通分量计算飞线」的描述 | 在 Python 后端基于 `project_board_state` 的 `conductive_graph` 求每个未完全连通网络的引脚连通分量，用 Prim 曼哈顿距离最小生成树计算最少飞线边 `[{net_id, from_grid, to_grid, from_mm, to_mm}]`，随 `/api/state` 下发；前端在原生 SVG 叠加层（`app.js`）以虚线渲染，拖动中在浏览器端对受影响网络实时重绘橡皮筋飞线。 |
| **3. 不可变双栈 Undo/Redo 历史管理（`HistoryState {past, present, future}` 模式）** | `Perfboard-AutoRoute-3D`（MIT）`features/userPackage/model/history.ts` L1–L38；并吸收 `perfboard-layout` 文档对「前后快照优于零散逆向闭包」的工程结论 | 在 Python `WorkbenchService`（`perfpilot/web/service.py`）内为当前会话维护有界不可变快照双栈（上限 100 步），单次提交覆盖「位姿变更 + 失效清线 + 局部重布 + 锁定变更 + DRC 刷新」整体事务，支持 `Ctrl+Z` / `Ctrl+Y` / `Ctrl+Shift+Z`。 |
| **4. 异步求解/重布结果代际防覆盖守卫（`useRoutingActions.ts` 引用/版本校验模式）** | `Perfboard-AutoRoute-3D`（MIT）`features/routing/useRoutingActions.ts` L78–L104；`HoleRoute3D` `CHANGELOG.md` F08/F19 代际校验思路 | 在 `WorkbenchService` 引入单调递增的 `edit_epoch: int`，后端提交长耗时求解或局部重布前记录 `source_epoch`，写回前校验 `self._edit_epoch == source_epoch` 且 `project_id` 一致，防止迟到的求解结果覆盖用户最新拖拽编辑；前端延续 `previewRequestSeq` 丢弃过期渲染响应。 |
| **5. 手动编辑与自动放置共用合法性检查思想（`checkComponentPlacement` 统一判定原则）** | `Perfboard-AutoRoute-3D`（MIT）`features/layout/placementValidity.ts` L17–L60 | 后端落点校验与 `placement.py` 共用基于 `geometry_kernel` 的板界、安装孔、禁布区、本体矩形重叠、`clearance_keepout_mm` 与裸排针 7.62 mm 间距判定函数，消除「手工拖入合法、自动求解不认、DRC 报错」的口径割裂。 |
| **6. 拖拽与视口交互防冲突细节（指针捕获 + 落点提交 + 可配置修饰键）** | `Perfboard-AutoRoute-3D`（MIT）`components/Perfboard3DViewport.tsx` L311–L433 | 在 PerfPilot 原生 SVG 交互画布中，使用 `setPointerCapture` 绑定拖拽过程、拖动中仅操作轻量预览 `<g>` 图层、松手（`pointerup`）才发 `POST` 提交；区分「点击选中」「拖拽移动」「右键/滚轮平移缩放」手势，避免误拖。 |

### 4.2 需要围绕 PerfPilot 重写的模块

以下能力因 PerfPilot 物理建模、工艺规则与四层 DRC 显著严于参考仓库，**不能照搬参考仓库实现**，必须基于 PerfPilot 现有内核重写：

| 模块与归属 | 为何不能直接复用参考仓库 | PerfPilot 内的职责与接口轮廓 |
| :--- | :--- | :--- |
| **1. 4 类手焊走线失效判定与保护器**（新增 `perfpilot/solver/route_invalidation.py`） | 三个参考仓库均只建模「底面走锡 + 跳线」两类原语，没有 `BentLeadBridge` 源脚/折弯长度/堵孔校验、`TopInsulatedJumper` 严格禁 2.5D 叠放高墙、`BottomInsulatedWire` 叠层高度、以及 `TestPointPad` 独立测试针碰撞规则。 | 输入 `(project, old_placements, new_placements, routing)`，输出 `InvalidationResult(preserved_routing, affected_nets, removed_route_ids, invalid_test_points, ratsnest_edges)`；全部几何判断调用 `geometry_kernel.py` 与 `drc/grid_state.py`。 |
| **2. 锁定约束感知的增量局部重布器**（扩展 `perfpilot/solver/pathfinder.py` 与 `perfpilot/solver/router.py`） | `Perfboard-AutoRoute-3D` 的 A* 路由器仅支持底面走锡+背面跨层跳线，不支持 PerfPilot 的 4 类手焊走线优先级（1 格拖锡 → 镀锡铜线 → 原厂长脚弯折 `lead_router.py` → 正面 24AWG 跳线禁穿高墙 → 背面 30AWG OK 线控叠层）、`solder_access_zones` 烙铁可达区避让与 `solder_joint_max_attachments` 焊点附着上限。 | 在 `run_pathfinder_routing` 与 `route_board` 新增可选参数 `target_nets: set[str] | None = None` 与 `fixed_routing: RoutingSolution | None = None`：将保留/手工锁定的 4 类走线预先灌入占用栅格、焊点附着计数、叠层区间与 `occupied_holes`，仅对 `target_nets` 跑多轮协商拥塞寻路，再只对新生成裸线调用 `promote_traces_to_bent_leads`，并重算 `test_point_pads`、`physical_segments` 与 `solder_joints`。 |
| **3. 含 `pin_swap_map` 的锁定约束模型与求解/DRC 联动**（修改 `constraints.py`、`project.py`、`placement.py`、`drc/checks.py`） | 参考仓库未建模逻辑脚与物理脚分离的 `pin_swap_map` 及多单元 IC 子单元交换。 | 扩展 `LockedPlacement.pin_swap_map: dict[str, str] | None = None`；打通 `ProjectDocument` 校验、`placement.py` 锁定槽位构建、`checks.py` `locked_placement_violation` 校验四处闭环。 |
| **4. 半自动交互式 2D SVG 编辑画布**（扩展 `perfpilot/web/assets/app.js` 与 `styles.css`，或拆分为同目录原生零外链模块 `editor_canvas.js`） | `Perfboard-AutoRoute-3D` 依赖 React 19 + Three.js 3D 视口且无 1:1 纸模坐标体系；`perfboard-layout` 无开源许可且无网表/DRC/背面翻书镜像体系。 | 复用 PerfPilot 现有 `svg_renderer.py` 输出的 `data-board-origin-mm`、`coord_mapping` 与 `data-component` 语义，叠加交互层实现正面拖拽/旋转/换变体/换脚/锁定、背面镜像同步查看、实时飞线（ratsnest）与 DRC 高亮联动，零外部框架、零 CDN。 |
| **5. 手工 4 类走线编辑器与合法性校验**（阶段 10B 后期，扩展 `perfpilot/solver/interactive_edit.py` + 前端走线工具） | 参考仓库的手工画线允许跨过元件或未区分「1 格拖锡 / 镀锡铜线 / 正面跳线 / 背面 OK 线」4 类手焊工艺。 | 提供手工添加/删除指定类型的走线接口（正交折线用于背面裸线/拖锡，起止孔用于正面跳线，起止焊盘用于背面 OK 线），落点即跑 `evaluate_candidate` 反馈精确违例与飞线消减。 |

### 4.3 不建议引入的设计

以下设计经核查与 PerfPilot 目标、手焊物理规则或工程约束直接冲突，阶段 10B **明确拒绝引入**：

1. **拒绝引入 React / Vite / TypeScript / Electron 前端构建链或联网 CDN 依赖**：
   - 理由：`Perfboard-AutoRoute-3D` 的前端依赖 React 19、Vite 7、Three.js 0.184、Electron 33 及数百 MB `node_modules`，违背 PerfPilot 现有「Python 标准库 Web 后端 + 零外链原生 HTML/CSS/JS + 零新增第三方依赖 + 纯离线运行」架构守线，且增加构建与维护复杂度。
2. **拒绝引入外部 LLM / AI 自然语言约束联网面板**：
   - 理由：`Perfboard-AutoRoute-3D` 的 `features/ai/` 强依赖外部云 API 与 API Key 管理，违背 PerfPilot 离线本地优先红线，且非当前半自动交互核心痛点。
3. **拒绝采用「2.5D 元件下方走跳线/叠放」或「双层 PCB 过孔思维」**：
   - 理由：PerfPilot 已确立严格的洞洞板平面「一格一物」高墙规则（`checks.py` L290、L1607），背面不存在阻焊层、正面跳线不得穿越任何元件本体或引脚保护区；照搬参考仓库「背面多层悬空跳线跨元件」或 PCB 过孔语义会直接破坏实焊可行性与四层 DRC 一致性。
4. **拒绝把洞洞板 2 脚元件斜向跨孔（任意角度 `diagonalVectors`）默认引入**：
   - 理由：PerfPilot 的封装模型基于标准 `MountingVariant`（预定义直插跨距变体如 `axial_3grid`/`axial_4grid`/`compact_1grid`）与 90° 旋转，支持规范化的纸模打印与 `geometry_kernel` 矩形碰撞；交互编辑应提供「切换合法 `MountingVariant`」而非任意斜向拉脚。
5. **拒绝为了交互顺滑而绕过/弱化后端 DRC，或允许未过 DRC/含飞线状态导出正式资料**：
   - 理由：参考仓库中 `Perfboard-AutoRoute-3D` 与 `HoleRoute3D` 均允许任意状态导出工程或展示 3D，且依赖用户手动点「DRC 检查」；PerfPilot 必须坚持落点即自动执行后端权威四层 DRC，且 3D 正式视图与 5 份正式制造资料在含飞线或 DRC 硬错误时始终返回 `422` 并写出 0 文件。
6. **拒绝将浏览器 `localStorage` 作为唯一主存储或自动覆写磁盘工程**：
   - 理由：PerfPilot 已有 `storage.py` 单文件 `.perfproj.json` + 乐观锁 `revision` + `.snapshots/` 无损备份机制；交互编辑应由后端会话管理草稿并经显式保存写盘，避免 `perfboard-layout` 历史上出现过的「浏览器缓存伪装已保存、文件句柄错写其他工程」问题。

---

## 第 5 章：阶段 10B 分批实施方案与可量化验收标准

阶段 10B 拆分为 **4 个最小可验收、独立交付的子阶段**（`10B-1` 至 `10B-4`）。每批严格限定改动范围、数据契约、向后兼容保证与双重验收门槛（自动化单元测试 + 真实浏览器 Chromium 实机验收）。

### 全局阶段守线（适用于全部 4 个子阶段）

- **技术栈与离线红线**：延续 Python 3.11+ 标准库 `ThreadingHTTPServer` + 零外链原生 HTML/CSS/JS，零新增第三方 Python/JS 运行时依赖，零联网请求。
- **物理规则与 DRC 红线**：保持「一格一物」平面高墙、禁 2.5D 叠放、异网裸排针 >= 7.62 mm、4 类权威走线单一真相源、四层 DRC 零弱化、正式导出 `422` 零文件写出硬门禁。
- **回归与验证红线**：
  - 保留 `G12` 布局质量退化问题备忘，不在 10B 中混做针对 `G12` 的特例调参；
  - 保持 `prototype_verified = false`，任何交互编辑后派生的新候选必须清空 `prototype_verification`；
  - 严禁覆盖冻结基准工程 `projects/ne555_pwm_auto.perfproj.json` 及 `exports/generalization-baseline/`；
  - 每批代码修改后均需在 `PerfPilot/` 下运行 `uv run pytest -v`（并按需运行 `node --check` 校验 JS 语法）。

---

### 子阶段 10B-1：核心模型补缺、锁定 `pin_swap_map` 与后端编辑事务内核

- **目标**：补齐 `LockedPlacement.pin_swap_map` 保护缺口；建立单点几何编辑、线路失效判定、实时飞线（ratsnest）计算、Copy-on-Edit 派生候选与会话 Undo/Redo 的纯后端内核与 HTTP API（暂不动复杂画布拖拽 UI，先打通全套可测试后端契约）。
- **允许修改 / 新增文件范围**：
  - 修改：`perfpilot/models/constraints.py`、`perfpilot/models/project.py`、`perfpilot/solver/placement.py`、`perfpilot/drc/checks.py`、`perfpilot/web/service.py`、`perfpilot/web/server.py`
  - 新增：`perfpilot/solver/route_invalidation.py`、`perfpilot/solver/interactive_edit.py`、`tests/test_locked_pin_swap.py`、`tests/test_interactive_edit_backend.py`
- **核心数据模型与 `/api/*` 契约**：
  - `LockedPlacement` 新增 `pin_swap_map: dict[str, str] | None = None`。
  - `GET /api/state` 扩展字段（向后兼容旧前端）：
    - `placements_overlay[]` 补充 `origin: {x, y}`、`is_locked: bool`、`pin_swap_map`、`available_variants: list[str]`、`available_pin_swaps: list[dict[str, str]]`、`body_rects_mm`、`keepout_rect_mm`、`header_interface_mode`；
    - 新增 `ratsnest: list[{net_id, from_grid, to_grid, from_front_mm, to_front_mm, from_back_mm, to_back_mm}]`；
    - 新增 `edit_session: {can_undo, can_redo, undo_depth, redo_depth, dirty, edit_epoch, source_candidate_id}`；
    - 新增 `locked_placements: list[LockedPlacement]`。
  - 新增 POST 接口：
    - `POST /api/edit/component`：`{refdes, origin?, rotation?, variant_id?, pin_swap_map?, auto_reroute?: false}` → 校验位姿、派生活动编辑候选、剔除失效走线、重算飞线与完整 `evaluate_candidate`，返回最新 `state`；
    - `POST /api/edit/lock`：`{refdes, locked: bool}` → 将当前候选位姿（含规范化 `pin_swap_map`）写入或移出 `constraints.locked_placements`，同步 `PlacementItem.is_locked` 并重算哈希与 DRC；
    - `POST /api/edit/undo`、`POST /api/edit/redo` → 切换内存快照双栈并返回 `state`。
- **向后兼容保证**：
  - `schema_version` 维持 `2.2.0`，既有 `projects/*.perfproj.json`（不含 `LockedPlacement.pin_swap_map`）可无迁移直接加载并通过全部既有测试；
  - 历史自动求解候选永不被原地覆盖，可随时通过 `POST /api/candidate/select` 恢复。
- **自动化单元测试要求**：
  1. 锁定含非空 `pin_swap_map` 的双运放（LM358）、74HC00、4 脚轻触开关、2 脚电阻后重跑 `solve_project`，断言新候选完整保留 `origin`/`rotation`/`variant_id`/`pin_swap_map` 且通过 DRC；
  2. 篡改锁定器件 `pin_swap_map` 断言 `run_geometry_drc` 触发 `locked_placement_violation`，非法换脚断言 `ProjectDocument` 抛 `ValueError`；
  3. 移动/旋转/换变体器件后，分别验证 `BottomBareTrace`、`BentLeadBridge`、`TopInsulatedJumper`、`BottomInsulatedWire`、`TestPointPad` 失效剔除、无关网络保留、`ratsnest` 准确生成、以及 `physical_segments` 缓存不残留；
  4. 编辑态含飞线或碰撞时，断言 `GET /api/preview/3d` 与 `POST /api/export` 均返回 `422` 且导出目录写出 0 文件；
  5. 编辑派生新候选后断言 `candidate_content_hash` 改变、`prototype_verified` 为 `False`、旧 `soldering_guide.is_outdated` 变为 `True`；
  6. 连续 10 步编辑 + Undo + Redo 后状态与哈希逐字段一致，原自动候选未被改动；
  7. 全量 `uv run pytest -v` 100% 通过。
- **退出门槛**：上述全部单元测试与既有全量回归通过，API 契约冻结。

---

### 子阶段 10B-2：受影响网络增量局部重布与锁定线路保护

- **目标**：在不破坏未受影响网络既有走线的前提下，为交互编辑产生的断路/飞线提供快速增量局部重布（「局部重布未连通网」与「单网重布」），并在编辑态支持一键「锁定当前位置重新自动布局其余器件」。
- **允许修改 / 新增文件范围**：
  - 修改：`perfpilot/solver/pathfinder.py`、`perfpilot/solver/router.py`、`perfpilot/solver/interactive_edit.py`、`perfpilot/web/service.py`、`perfpilot/web/server.py`
  - 新增：`tests/test_incremental_reroute.py`
- **核心数据模型与 `/api/*` 契约**：
  - `run_pathfinder_routing` 与 `route_board` 新增可选关键字参数 `target_nets: set[str] | None = None`、`fixed_routing: RoutingSolution | None = None`（默认值 `None` 时行为与既有整板布线完全一致，确保零回归）。
  - 新增 POST 接口：
    - `POST /api/edit/reroute`：`{mode: "unrouted_only" | "affected_nets" | "full_keep_placements", target_nets?: list[str], timeout_sec?: 5.0, expected_edit_epoch?: int}` → 仅对目标网络执行增量 PathFinder + 局部 `promote_traces_to_bent_leads` + 失效测试点补全，写回前核验 `edit_epoch` 防并发覆盖，结束后运行完整 `evaluate_candidate` 并刷新 `ratsnest`。
    - `POST /api/solve` 扩展可选字段 `expected_edit_epoch?: int`：尊重当前 `constraints.locked_placements`（含 `pin_swap_map`），重排未锁定器件并追加为新候选，不删除原候选与当前编辑候选。
- **向后兼容保证**：
  - `target_nets=None` 且 `fixed_routing=None` 时，既有整板布线路径与随机种子结果零漂移；
  - 不修改 `G12` 或任何基准特例参数。
- **自动化单元测试要求**：
  1. 移动单个器件触发 2–3 条网络失效后调用 `reroute(mode="unrouted_only")`，断言无关网络的 4 类走线 ID 与路径点 100% 保持原样，受影响网络重新布通后 `ratsnest` 归零、`evaluate_candidate` 达到 `software_solderable=True`，随后 `POST /api/export` 成功写出 5 份正式文件；
  2. 验证增量重布严格尊重保留走线的焊点附着上限（`solder_joint_max_attachments`）、正面跳线高墙、背面 OK 线叠层上限与裸排针间距，不引入新短路或孔位超载；
  3. 模拟 `expected_edit_epoch` 过期时返回 `409 Conflict` 且不覆盖当前编辑状态；
  4. `uv run pytest -v` 全量通过。
- **退出门槛**：增量局部重布端到端单元测试通过，且既有全量回归零退化。

---

### 子阶段 10B-3：零外链原生交互式 2D 编辑画布、飞线层与 2D/3D 联动

- **目标**：在 `perfpilot/web/assets/` 中以零外链原生 HTML/CSS/JS 实现交互式工作台核心体验：正面 2D 网格拖拽、旋转、变体/换脚切换、锁定开关、实时飞线（ratsnest）叠加、拖动中轻量碰撞预览、落点后实时四层 DRC 反馈、Undo/Redo 快捷键、一键局部重布与候选方案恢复。
- **允许修改 / 新增文件范围**：
  - 修改：`perfpilot/web/assets/index.html`、`perfpilot/web/assets/styles.css`、`perfpilot/web/assets/app.js`、`perfpilot/web/server.py`（仅若新增拆分原生 JS 静态资源路由，如 `/assets/editor.js`）
  - 新增（推荐拆分避免 `app.js` 单体膨胀）：`perfpilot/web/assets/editor.js`、`tests/test_web_interactive_api.py`
- **核心交互契约**：
  - **编辑/只读清晰分区**：在预览与编辑页提供「编辑模式（拖拽/锁定/飞线）」与「只读查图（正面 1:1 / 背面镜像 / 3D 正式视图）」清晰状态指示；编辑态自动在正面/背面 SVG 上按 `coord_mapping` 精确叠加实时飞线层（支持显隐开关）。
  - **器件选中检查器**：选中任意器件后可操作：拖拽移位（网格吸附）、`R` 顺时针旋转 90°、切换兼容 `MountingVariant`、切换合法 `pin_swap_map`、锁定/解锁（含图标徽章），并显示当前坐标、连接网络与相关 DRC 提示。
  - **拖动中轻量反馈 + 落点权威刷新**：拖动中前端基于 `body_rects_mm` / `keepout_rect_mm` / `bare_clip` 7.62 mm 规则实时标红/绿边框并更新橡皮筋飞线；松手后发 `POST /api/edit/component`，按返回结果刷新 SVG、DRC 列表、评分与飞线；工具栏提供「局部重布未连通网」「撤销 (`Ctrl+Z`)」「重做 (`Ctrl+Y` / `Ctrl+Shift+Z`)」「恢复原自动候选」「保存工程」。
  - **3D 视图联动**：仅当编辑后实时 DRC 通过（`software_solderable=true` 且飞线=0）时，切到「3D 视图」自动按新 `candidate_content_hash` 刷新离线 3D 场景；存在飞线或硬错误时，切到「3D 视图」显示后端 `422` 阻断原因，绝不展示过期 3D 画面。
- **向后兼容保证**：
  - 既有导入、逐项人工核对（无批量跳过）、自动求解、候选列表与导出页行为保持不变；
  - 全部静态资源通过 `node --check` 语法校验，无任何 `http://` / `https://` 外链引用。
- **真实浏览器 Chromium 验收用例（必须实机执行并检查控制台 0 报错）**：
  1. 打开已有工程（如副本工程，严禁改写冻结的 `projects/ne555_pwm_auto.perfproj.json`），拖拽一个电阻移动 2 格：断言拖动中无页面滚动抖动、松手后器件落在新孔位、受影响网络出现飞线、顶部 DRC 徽章变为阻断、`3D 视图` 与 `导出` 均返回 `422` 阻断且未写文件；
  2. 点击「局部重布未连通网」：断言飞线归零、无关网络走线保持未变、DRC 恢复可焊状态、切换到 3D 视图正常渲染新位置、点击导出成功生成 5 份正式资料；
  3. 选中含换脚映射的器件点击「锁定」再执行重求解：断言锁定器件坐标、旋转与 `pin_swap_map` 均未偏移；
  4. 连续操作后按 `Ctrl+Z` / `Ctrl+Y` 验证撤销重做与状态同步，再点击候选列表中原自动求解方案验证一键无损恢复；
  5. 确认浏览器 Console 0 errors、Network 0 外部域名请求、`prototype_verified` 徽章保持 `false`。
- **退出门槛**：`node --check` 全过、Python 测试全过、上述 5 项 Chromium 实机验收全过。

---

### 子阶段 10B-4：手工 4 类走线微调（增删裸线/跳线/OK 线）与全链路闭环验收

- **目标**：在半自动交互画布上补齐手工走线微调能力（允许用户删除单条自动走线、在背面绘制正交裸线/1 格拖锡或 OK 线、在正面添加 24AWG 跳线），与「局部重布」「实时 DRC」「飞线消减」和「正式导出硬门禁」形成完整半自动工作台闭环。
- **允许修改 / 新增文件范围**：
  - 修改：`perfpilot/solver/interactive_edit.py`、`perfpilot/solver/pathfinder.py`（若需按手工路线标记保护）、`perfpilot/web/service.py`、`perfpilot/web/server.py`、`perfpilot/web/assets/editor.js`、`perfpilot/web/assets/app.js`、`perfpilot/web/assets/index.html`、`perfpilot/web/assets/styles.css`
  - 新增：`tests/test_manual_routing_edit.py`
- **核心数据模型与 `/api/*` 契约**：
  - 新增 POST 接口：
    - `POST /api/edit/route/add`：`{route_type: "bottom_bare" | "top_insulated" | "bottom_insulated", net_id, points: [{x, y}, ...], routing_method?: "tinned_copper_wire" | "solder_bridge"}` → 校验坐标在板内与正交性（裸线强制正交），写入对应权威列表，重建 `physical_segments`/`solder_joints`/`unrouted_nets`/`ratsnest` 并运行完整 `evaluate_candidate`；
    - `POST /api/edit/route/delete`：`{route_type, route_id}` → 删除指定走线，重建连通图、飞线与实时 DRC。
  - 每次手工加/删线均纳入同一 `Undo/Redo` 内存栈并更新 `candidate_content_hash`（保持 `prototype_verified=false`）。
- **自动化单元测试要求**：
  1. 删除一条已有裸线后断言对应网络出现飞线且导出被 `422` 阻断；手工补回合法正交裸线或正面跳线后断言飞线消失、DRC 恢复通过、导出成功；
  2. 手工绘制一条穿越元件本体高墙的正面跳线或斜向裸线，断言后端 `evaluate_candidate` 立即返回 `jumper_flush_conflict` / `bare_non_orthogonal` 硬错误并阻断 3D 与导出；
  3. 完整运行 `uv run pytest -v`（默认回归全绿），并确认冻结工程 `projects/ne555_pwm_auto.perfproj.json` 与 `exports/generalization-baseline/` 字节零变动。
- **真实浏览器 Chromium 验收用例**：
  1. 在背面镜像视图点选删除一条走线，确认飞线立即可见、DRC 标红、导出被 `422` 拦截；
  2. 使用手工走线工具按孔位补回走线，确认飞线实时消失、DRC 恢复可焊状态；
  3. 使用 Undo/Redo 回退与重放手工改线，确认 SVG、飞线、DRC 与 3D 预览完全一致；
  4. 显式保存到临时工程文件并重新打开，验证 `.snapshots/` 备份生成、刷新页面后编辑候选与历史自动候选均完整保留、`prototype_verified` 仍为 `false`。
- **退出门槛**：全部自动化回归、JS 语法检查与 Chromium 实机闭环验收通过；更新 `PROGRESS.md` 记录阶段 10B 实测结果（仍明确标注软件通过 ≠ 实物实焊通过，保留 `G12` 备忘与 `prototype_verified = false`）。
