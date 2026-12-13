# 洞洞板智能自动规划系统（PerfPilot）架构与核心设计文档（v2.2）

> **文档范围**：本项目规划阶段 v2.2 工程设计基线，仅涵盖 **项目目标、技术栈、模块拆分、核心数据结构、物理微观模型、开放协议安全/异步契约、基准测试体系与渐进式里程碑**，不包含具体实现代码。

---

## 一、项目目标与设计原则

### 1.1 背景与学生痛点

在高校硬件/嵌入式学习与全国大学生电子设计竞赛（电赛）中，典型开发链路为：

> **原理图设计 → 面包板搭建验证 → 迁移焊接至洞洞板（追求更稳固连接与更好布局质量）→ 联调测试**

从面包板迁移到洞洞板时，学生普遍面临以下核心痛点：
1. **手工排布费时且易返工**：在 2.54mm 独立焊盘阵列上兼顾器件外形、单孔插装限制、不交叉走线与工整度，往往需要反复画草图甚至“边焊边改”。
2. **物理工艺与软件脱节**：普通 2D 连线工具不理解“1.0mm 单孔塞不下两根线”“剪脚后没脚可弯、先弯脚会反堵未插器件孔”“小板正面被模块占满必须背面走漆包线”等现实约束。
3. **布局电气风险与接地误区**：手焊容易出现电源/地回路过长、去耦电容远离芯片电源脚、运放反馈路径绕远、大电流支路线径不足，或盲目割裂地平面反而恶化回流。
4. **翻板镜像焊反、打印缩放与排错难**：正面插装、翻到背面焊接时极易看反左右坐标或芯片 1 脚朝向；打印机“自动适应页面”会导致 1:1 纸模孔距偏移；虚焊或相邻焊盘连锡缺乏针对性万用表排查表。
5. **器件杂、条件受限**：电赛常混用分立直插件、DIP 芯片、SOP 转接板与五花八门的淘宝成品模块；学生预算有限、实验室可能断网、队友间需要极简文件共享。

### 1.2 项目定位

打造一款 **面向硬件/嵌入式学生的本地优先、物理可焊、布局电气友好、双向开放的洞洞板智能自动规划软件**：
- **核心架构思想**：**“确定性物理与工艺内核为主，AI 语义辅助与 Agent 开放编排为翼”**。即使在完全断网、无大模型的情况下，也能通过网表与人工约束完成严谨的布局布线、DRC 校验与焊台出图。
- **双向开放定位**：向上可插拔任意 LLM/VLM（OpenAI 兼容 API / Gemini / 本地 Ollama），向下通过安全加固的 **MCP Server / OpenAPI REST / Headless CLI** 暴露核心能力，供不同外部 Agent 调用与迭代。

### 1.3 核心目标与诚实能力边界

| 维度 | 目标描述 | 诚实边界与验收约束 |
| :--- | :--- | :--- |
| **物理与微观工艺保真** | 严格区分**机械孔（Hole）、铜焊盘（Pad）、元件引脚（LeadTerminal）、导线端点（WireTerminal）与焊点（SolderJoint）**，建模 7 层空间占用、4 类真实连线、动态立/卧焊姿态，并彻底解耦逻辑器件（`PartDefinition`）与物理封装（`FootprintDef`） | 明确区分 `software_solderable`（通过软件约束检查）与 `prototype_verified`（经真实样机焊接通电验证）；软件 DRC 通过不直接等同于无条件实焊成功 |
| **布局电气感知（非全波 SI 仿真）** | 支持关键网络可选电气参数（电压、电流、频率、边沿、敏感度、线规）、去耦紧贴、通用接地拓扑、双图 `NetTie` 与测试点 | 当前评分称为 **`signal_layout_score`（信号布局启发式评分）**，不包装为专业全波 SI/PI 仿真；接地策略与 `NetTie` 必须经用户显式确认 |
| **可靠输入与防错** | 主通道为标准网表（KiCad `.net` / 立创 EDA 导出的标准网表 / 通用 CSV·JSON）；辅助提供**实验性 VLM 原理图识图** | 明确将 VLM 识图定位为**推荐 `≤15` 器件小电路的辅助入口**；不假定 AI 置信度已校准；对电源网、IC 引脚、极性器件与全部疑点实行**强制人工核对清单** |
| **离线可用与低成本** | 本地优先运行，零数据库依赖，单工程 `.perfproj.json` 支持版本迁移与自动备份，方便 QQ/微信互传与 Git 管理 | 离线模式保障**网表导入、人工约束、求解、DRC 与出图**完整可用；无模型服务时自动关闭/降级 VLM 识图、AI 语义建议与 Agent 闭环 |
| **焊台防错与 1:1 打印交付** | 明确无歧义的翻板镜像规则（含芯片 1 脚/极性/角标/物理引脚号标注）、依赖图驱动的两段式留脚弯焊指南、带 50mm/25.4mm 校验标尺的 1:1 纸模、万用表通断/防短路清单 | 布局一旦修改，旧焊接指南通过哈希与版本号立刻标记过期，避免按旧图焊错 |
| **双向 Agent 开放** | 内置按需触发的轻量 Agent 精修闭环；对外暴露带目录白名单、权限分级、快照回滚、并发版本锁、严格读写语义与异步任务管理的 MCP/REST/CLI | 外部 Agent 无法越权读写宿主任意文件，无法静默覆盖原始网表、锁件或激活方案 |

### 1.4 求解状态、默认执行策略与性能目标

- **目标适用规模**：电赛典型中小型洞洞板电路（`10 ~ 50` 器件/模块、`15 ~ 100` 网络、常见 `5×7cm` / `7×9cm` / `9×15cm`，上限 `30×40` 孔级网格）。
- **明确三态求解结果**（拒绝虚假承诺“任意电路必布通”）：
  - `success`：100% 网络连通且通过全部硬性物理 DRC（`software_solderable = true`）。
  - `partial`：在预算内已给出尽可能优的布局，但存在无法在约束下布通的网络，明确输出 `unrouted_nets` 与结构化 `failure_reasons`；**严禁将 `partial` 误判为可焊接方案（`software_solderable = false`）**。
  - `failed`：硬性约束不可满足（如器件总面积溢出板幅、用户锁件冲突、封装越界）。
- **按需执行与性能预算目标**（工程优化目标，以第六章基准测试集实测 `success_rate / p50 / p95` 校准，而非对任意输入的硬性担保）：
  - 点击规划时**默认先快速生成 1 套基准方案**（`easy_solder`）；
  - 额外多方案对比（`signal_layout_first` 信号布局优先版 / `compact` 紧凑省板版）与内置 Agent 闭环精修（上限 `3~5` 轮）均改为**按需触发**；
  - 局部锁件微调目标 `1 ~ 5 秒`；单套常规电路深度求解目标 `5 ~ 15 秒`（大规模板走异步长任务并支持随时取消）。

### 1.5 V1.x 明确范围边界（不纳入首批实现）

- **不实现双面贴板裸铜走线**：正面仅允许绝缘跳线/飞线与元件本体跨桥；背面允许裸锡/镀锡铜线以及受控的**背面绝缘漆包线 / OK 线**。
- **不实现架高模块正下方塞器件（3D 叠层空间）**：V1.x 一律按 **2D 正投影防碰撞**处理（留作 V2 扩展）。
- **不实现专业全波 SI/PI 电磁仿真**：V1.x 仅提供基于几何/拓扑规则的 `signal_layout_score`；真正的 SI 模块需单独建模回路面积、寄生 RLC、回流阻抗与适用频段（规划在 V2+）。
- **不维护立创 EDA 标准版/专业版两套原生私有文件解析器**：V1.0 统一支持标准网表（KiCad `.net` / 立创导出的 Protel 或 KiCad 标准网表）与通用 CSV/JSON。
- **不做 3D 渲染与多用户云端 SaaS**；条形板（Stripboard）与面包板联排孔板仅在 `BoardSpec.preconnected_groups` 中预留，V1.0 求解器聚焦 2.54mm 独立焊盘洞洞板。

---

## 二、技术栈选型

### 2.1 总体分层架构

```mermaid
flowchart TD
    subgraph UI["前端交互工作台 (V1.1+)"]
        ReactUI["React 18 + TypeScript + Vite"]
        Canvas["2.54mm 交互画布 (正/镜像背视图 · 拖拽锁定 · 焊台勾选)"]
    end

    subgraph GW["接入与安全网关层 (V1.2 加固开放)"]
        Auth["安全中间件 (目录白名单 · Token · 读写权限 · 乐观锁 · 审计)"]
        REST["FastAPI REST + 异步 SolveJob + SSE"]
        MCP["MCP Server (stdio / Streamable HTTP)"]
        CLI["Headless CLI (JSON 管道 · V1.0可用)"]
    end

    subgraph AI["AI 语义与编排层 (V1.2 可选/按需)"]
        ModelGW["统一模型网关 (OpenAI兼容 / Gemini / Ollama / 离线关闭)"]
        AgentLoop["按需 Agent 精修闭环 (有界迭代 · 仅改约束不绕过DRC)"]
    end

    subgraph CORE["确定性物理核心引擎层 (Python · V1.0 核心)"]
        Ingest["标准网表/CSV导入 (+ 实验性VLM入口)"]
        Lib["逻辑器件库(PartDefinition) + 纯几何封装库(FootprintDef)"]
        Geo["统一几何与坐标基核 (geometry_kernel)"]
        Solver["7层物理网格求解器 (SA布局 ↔ A*布线反馈闭环 · NumPy热路径可加速)"]
        DRC["四层硬门控 DRC (双图拓扑校验 + 焊点/连锡分级) + 可配置评分"]
        Export["无歧义镜像 + 1:1校准打印 + 依赖DAG两段留脚焊接向导"]
    end

    subgraph STORE["本地持久化与迁移层 (零数据库)"]
        Migrator["schema_version 迁移器 (写前备份 + 失败回滚)"]
        ProjFile["单文件工程 (.perfproj.json)"]
        Snap["写前快照 (.snapshots/) + 审计日志"]
        LibFiles["本地器件/封装库 (JSON 目录)"]
    end

    ReactUI <--> Auth
    Canvas <--> ReactUI
    ExternalAgent["外部 Agent (Claude Code / Cursor / Dify)"] <--> Auth
    CLI --> CORE
    Auth --> REST & MCP
    REST & MCP --> AgentLoop
    REST & MCP --> CORE
    AgentLoop <--> ModelGW
    AgentLoop <--> CORE
    CORE <--> Migrator
    Migrator <--> STORE
```

### 2.2 分层技术选型清单

| 架构层级 | 推荐技术栈 | 核心用途 | 面向学生与工程落地的选型理由 |
| :--- | :--- | :--- | :--- |
| **后端与接口层** | **Python 3.11+** + **FastAPI** + **Uvicorn** + **SSE** | REST/OpenAPI 服务、异步任务调度（`SolveJob`）与单调进度流 | 嵌入式/硬件学生最熟悉 Python；FastAPI 自动产出 OpenAPI 便于脚本与第三方接入 |
| **强类型契约与几何基核** | **Pydantic v2** + 唯一共享 `geometry_kernel` | 全部核心数据结构定义、边界校验、Schema 迁移，以及全系统唯一的 `GridPoint ↔ mm ↔ 镜像坐标` 变换权威 | 禁止前端、求解器、DRC、导出器各自手写坐标换算；单一契约与单一变换源杜绝偏移与镜像错位 |
| **核心求解内核** | **Python + NumPy + NetworkX**（热路径接口预留 **Numba / Cython / Rust-PyO3**） | 7 层空间占用矩阵、双图电气拓扑校验、布局-布线反馈闭环与 A* 拆线重布 | 起步零编译门槛；栅格碰撞与 A* 接口面向连续数组设计，大规模性能瓶颈时可无痛加速替换 |
| **开放协议与 CLI** | **Official `mcp` Python SDK** + **Typer** | V1.0 提供 Headless CLI JSON 管道；V1.2 开放安全加固的 MCP Server | CLI 保障 V1.0 无 UI 即可跑全套基准回归测试；MCP 原生兼容主流 Agent 生态 |
| **大模型适配层** | **OpenAI Python SDK / LiteLLM** + 结构化校验 | 可选调用 VLM（实验性小电路识图）与 LLM（只读约束草案建议、按需精修） | 兼容 DeepSeek、通义千问、硅基流动、Gemini、Claude 与本地 Ollama；断网或零预算时可完全关闭 |
| **前端交互与出图** | **React 18 + TypeScript + Vite** + **Tailwind/shadcn** + **分层 SVG / Konva** + **Zustand** | 交互画布、正/镜像背切换、拖拽锁定重布、焊台勾选模式、带校准标尺的 1:1 SVG/PDF 打印 | SVG 原生支持 `2.54mm` 严格物理尺寸，V1.0 后端即可直出带 50mm/25.4mm 校验线的 1:1 纸模 |
| **持久化与迁移** | **单文件 `.perfproj.json`** + **`.snapshots/` 备份** + **版本迁移器** + **`uv` 环境** | 工程存储、版本演进回滚、并发乐观锁、自定义器件/封装库 | 零数据库负担，电赛队友微信/QQ 互传即复现，后期可平滑套壳 Tauri 打包桌面端 |

---

## 三、模块拆分

系统划分为 **8 个高内聚模块**，遵循“逻辑与物理彻底解耦、物理内核确定可测、AI 建议只读不越权、DRC 双图严格裁判”的工程边界。

```mermaid
flowchart LR
    M1["M1. 网表导入与强制核对"] --> M2["M2. 逻辑器件库与纯几何封装库"]
    M1 --> M3["M3. 电气属性与AI只读建议"]
    M2 --> M4["M4. 7层物理网格求解器"]
    M3 --> M4
    M4 --> M5["M5. 四层硬门控DRC与可配置评分"]
    M5 -- "结构化诊断" --> M7["M7. 安全网关 · 异步任务 · Agent"]
    M7 -- "经校验的约束微调" --> M4
    M5 --> M6["M6. 镜像校准出图与依赖DAG向导"]
    M7 <--> M8["M8. 交互式前端工作台"]
    M6 --> M8
```

### M1. 网表导入与强制核对模块 (`ingestion`)
- **核心职责**：将外部电路输入归一化为 `CanonicalNetlist`，关联 `PartDefinition` 与 `FootprintDef`，并执行高风险电气项强制核对门禁。
- **关键能力**：
  - **主通道（V1.0）**：解析 KiCad `.net`（同时承接立创 EDA 导出的标准网表）、通用 CSV/JSON 网表与手工编辑输入。
  - **辅助通道（V1.2 实验性）**：VLM 原理图识图（明确定位为 `≤15` 器件小电路辅助草稿），不假定置信度已校准。
  - **悬空/NC 与强制核对门禁**：正确区分 `NC` 引脚（在 `ComponentInstance.nc_pins` 声明，不生成无效网络）与单端点悬空网络（允许保留但标为 `single_pin_floating` 告警，不误杀刻意预留的测试/排针引脚）；强制勾选确认 **电源/地网络、多引脚 IC 编号、极性器件方向与全部存疑项** 后方解锁求解（CLI 回归测试可通过预核对夹具或显式 `--confirm-verified` 放行）。

### M2. 逻辑器件库与纯几何封装库 (`part_and_footprint_lib`)
- **核心职责**：彻底拆分 **逻辑器件定义（`PartDefinition`）** 与 **纯物理几何封装（`FootprintDef`）**，通过 `ComponentInstance` 绑定二者。
- **关键能力**：
  - **`PartDefinition`（纯逻辑/电气层）**：定义引脚功能与电气类型、极性（`is_polarized`）、可互换引脚组（`swappable_pin_groups`）、可互换逻辑子单元（`swappable_subunits` 及互换前提条件）、参考电气额定值与兼容封装列表。例如 `NE5532` 与 `NE555` 分别拥有独立 `PartDefinition`，但都引用同一个纯几何封装 `dip_8_socket`。
  - **`FootprintDef`（纯物理几何层）**：仅包含封装外廓、引脚偏移、安装姿态变体（`MountingVariant`）、`body_rects_mm`（单矩形或多子矩形拼接）、`courtyard_mm`、物理外观极性丝印/缺口、是否贴板（`is_flush_mounted`）、弯脚物理允许性及背面烙铁头可达区域（`solder_access_zones`）。
  - **唯一坐标与旋转权威（`geometry_kernel`）**：全系统唯一负责 `GridPoint ↔ mm ↔ 镜像坐标` 及旋转变换的共享内核，严禁任何其他模块自行计算坐标转换。
  - **参数化封装生成器（V1.1）**：填排数、针数、排距、外廓伸出与高度即可秒建淘宝模块封装并本地复用。

### M3. 电气属性与 AI 只读建议模块 (`semantic_advisor`)
- **核心职责**：管理网络电气属性、通用接地策略与 AI 约束草案生成，离线时优雅关闭 AI 能力。
- **关键能力**：
  - **可选精细电气参数**：按 `net_class` 给合理默认值，按需覆写 `voltage_min/max`、`current_max`、`freq_max`、`edge_rate`、`sensitivity`、`wire_preference`，并强制标注 `attribute_source`（`schematic / user_defined / ai_inferred`）。
  - **通用接地规则（`grounding_rules`）**：支持 `continuous_ground`、`star_ground`、`split_ground`、`single_point_connection` 与 `custom`，绝不预设所有模拟电路都必须割地。
  - **纯只读建议接口（V1.2）**：`suggest_constraints` 严格无写副作用，仅返回 `confirmed_by_user = false` 的约束提案，由用户审阅后通过写接口 `patch_constraints` 落盘。

### M4. 7 层物理网格求解器 (`layout_solver`)
- **核心职责**：在严格区分**硬约束**与**软目标**的前提下，执行**布局-布线协同反馈优化**与 4 类物理连线规划。
- **硬约束与软目标优先级**（硬约束绝不可与软目标做加权妥协）：
  - **硬约束（Hard Constraints，违反即判非法）**：不超板边界；器件 `body_rects_mm / courtyard_mm` 无非法碰撞；机械孔 `Hole` 容量 `≤ 1`（元件引脚与穿孔跳线严禁共孔）；`SolderJoint` 焊点负载不超限；裸导体异网 0 接触、符合 `conductive_graph` 与 `component_terminal_graph` 双图拓扑；正面跳线强制绝缘且避开贴板件与可调件；达到 `success` 必须 100% 连通。
  - **软目标（Soft Objectives，仅在硬约束内按策略权衡）**：极小化导线总长与拐弯数；提升焊接便利性与焊点裕量；极小化正面跳线与背面 OK 线数量；提升布局工整度与接口靠边率；缩短去耦电容与关键敏感路径距离；贴合已确认的接地与电源总线策略；便于后期万用表/示波器调试维护。
- **核心求解机制**：
  - **两级碰撞精度**：SA 布局搜索将 `courtyard_mm + 制造公差` 保守膨胀到整数网格高速粗筛；最终 DRC 执行毫米级精确几何相交判定。
  - **布局-布线协同反馈闭环（Placement-Routing Feedback）**：
    1. 尝试当前布局布线（按网络优先级与电源/地主干顺序）；
    2. 识别未布通网络与高拥挤通道、定位阻塞器件；
    3. 向布局器注入局部拥挤斥力或局部微移扰动（同时尝试合法的引脚/逻辑子单元互换）；
    4. 重新布局并再次布线；
    5. 在时间/迭代预算耗尽时，如实返回最佳可行 `success` 方案，或明确标为 `partial / failed`（附 `unrouted_nets` 与 `failure_reasons`，**绝不隐藏未连网络**）。
  - **NetTie 布线处理**：`single_pad_bridge` 将涉及网络分别引导至同一个指定 `anchor_pad` 汇接，其余区域严格隔离；`zero_ohm_resistor` 按普通网络分别布至已存在 0Ω 电阻的 1 脚与 2 脚。

### M5. 四层硬门控 DRC 与可配置评分器 (`drc_evaluator`)
- **核心职责**：基于 7 层物理占用与双图电气拓扑执行绝对物理裁判，并产出 `software_solderable` 判定与可复现评分。
- **四层检查体系**：
  1. **几何 DRC**：毫米级精确 `body_rects_mm / courtyard_mm` 相交（多矩形取并集）、板边/安装孔/禁布区越界、单孔 `Hole` 过载、7 层 `PhysicalSegment` 几何宽度/净距/叠线高度冲突。
  2. **电气 DRC（双图严格同构校验）**：
     - 构建 **`conductive_graph`**（直接导电连接：4 类布线 + 预连焊盘 + 已确认的 `single_pad_bridge` 汇接点），保留原始 `net_id` 不做粗暴合并，验证每条原始网络自身连通，且任意两原始网络在 `conductive_graph` 中**除声明的 `single_pad_bridge` 节点外严禁存在任何导电路径**；
     - 构建 **`component_terminal_graph`**（含 `zero_ohm_resistor` 等实体器件跨接关系），验证 `zero_ohm_resistor` 绑定的两网在 `conductive_graph` 中严格隔离、且仅通过该实体电阻的引脚跨接。
  3. **焊接 DRC（四类相邻焊盘风险分级，拒绝漏检与误报）**：
     - **真实异网导电接触**（含同一 DIP/排针相邻引脚之间发生误触）→ 硬性 **`error`**；
     - **布线额外引入的连锡风险**（异网 `solder_bridge` 拖锡段相邻并行、或拖锡紧贴异网焊盘）→ **`warning` + `solderability` 明显扣分**；
     - **封装天然相邻引脚风险**（如 DIP/排针自身相邻异网引脚，尤其 VCC/GND 相邻）→ **`info` 级工艺提示**（不制造满屏误报干扰布局分，但**强制写入 `SolderingGuide.multimeter_checks` 的 `must_not_short` 必检项**）；
     - **焊点过载与可达性风险**（单个 `SolderJoint` 挂载焊线超限，或烙铁头进入锥区 `solder_access_zones` 被高件挡死）→ **`warning`（超硬上限升为 `error`）**。
  4. **工艺时序 DRC**：正面跳线落入非空孔、压迫贴板 IC 座/遮挡可调件、焊接工序 DAG 出现环路或“弯脚先堵死未插器件目标孔”的时序错误。
- **硬门控判定与风险分级展示**：
  - 按严重程度与风险状态输出三态 **`solderability_status`**：`pass_clean`（0 硬错、0 未布通且 0 项需确认警告，绿色通过）；`pass_with_risk_confirmation`（`software_solderable = true` 但存在高危工艺警告，**禁止展示为无风险绿色通过**，前端与焊接指南首页必须醒目列出未确认风险并记录 `acknowledged_warning_ids`）；`blocked_invalid`（存在任意硬 `error` 或 `unrouted_nets > 0`，`software_solderable = false`、`rank_tier = "invalid"`、`overall_score = null`）。
  - 归一化阈值与策略权重由版本化 `ScoringConfig` 驱动，子分名称诚实定为 `solderability`、`signal_layout_score`、`neatness`、`compactness`。

### M6. 无歧义镜像、1:1 打印校准与依赖 DAG 焊接向导 (`manufacturing_export`)
- **核心职责**：将方案转化为可校准打印、防镜像焊反、防剪脚堵孔、显式标注物理引脚与 NetTie 的焊台实操包。
- **关键能力**：
  - **严格镜像定义与物理引脚标注**：
    - 正面朝上（左上角 `(0,0)`，`+x` 向右，`+y` 向下）→ **绕竖直中轴线像翻书一样左右翻转至背面**；经 `geometry_kernel` 唯一执行 `x_back = cols - 1 - x_front, y_back = y_front`；
    - 背面同步水平镜像芯片 1 脚缺口、电容负极条纹、LED 平边与不对称角标（`TOP-L`）；
    - **引脚互换清晰标注**：若 `PlacementItem.pin_swap_map` 发生了互换，焊台指引与标注**强制以物理引脚为主并附逻辑别名**（如 `U1 物理 7 脚（原网表 Pin 1）`），防止学生按芯片缺口数脚焊错。
  - **1:1 比例打印校准规范（防打印机自动缩放）**：
    - 每份可打印 SVG/PDF 纸模均内置 **X/Y 双向 50mm（含 10mm 刻度）标准校准标尺** 与 **10 个孔间隔（对应 11 个孔中心，首末孔中心距 = 25.40mm，按 2.54mm 孔距计算）孔距校验标尺**；
    - 页眉醒目印制 **“必须 100% 实际大小打印 / 严禁勾选『适应页面』，打印后请先用直尺或洞洞板实物对齐首末两孔中心 25.40mm 校验标尺”** 警告、正反翻面示意箭头与芯片 1 脚图例。
  - **依赖 DAG 驱动的焊接工序（含两段式留脚与 NetTie 显式指引）**：
    - `SolderingStep` 显式维护 `depends_on_steps: list<int>`；
    - 弯脚目标孔若为尚未插装的器件，插装步骤仅提示 `keep_untrimmed_defer_fold`（留长勿剪、暂不弯折），待目标器件插装固定后再进入 `bent_lead_fold_and_solder` 步骤；
    - 显式展示 NetTie 焊接步骤：`single_pad_bridge` 标注“单焊盘星型汇接点（AGND + DGND 仅在此孔汇接）”；`zero_ohm_resistor` 标注“插装并焊接 0Ω 桥接电阻 R0”。
  - **依赖内容哈希强绑定**：记录 `candidate_revision`、`guide_revision`、`generated_at`、`candidate_content_hash`（基于 RFC 8785 规范化 JSON 的 SHA-256，覆盖 `board / netlist / parts / footprints / placements / routing / effective_constraints`），任何实质依赖改动立刻标为 `is_outdated = true`；导出文件严格限定于 `<WORKSPACE_ROOT>/exports/<project_id>/` 目录。

### M7. 安全网关、异步任务与 Agent 编排层 (`agent_gateway`)
- **核心职责**：统一安全管控外部 Agent、REST、前端与内置按需精修闭环，确保读写权限、版本边界与实际副作用 100% 一致。
- **关键能力**：
  - 目录白名单 + `127.0.0.1` + Bearer Token + 三级权限（`read / write / destructive`）；
  - 外部 Agent 护栏：不可改原始网表、不可删 `locked_placements`、不可直接覆盖 `active_candidate_id`；
  - **双版本域乐观并发**：明确区分工程级 `project_revision` 与共享库级 `library_revision`，按实际持久化对象分别校验 `expected_project_revision / expected_library_revision`（冲突返回 `409 Conflict`），写前自动快照 `.snapshots/`，记录 `operation_id / actor_id / undo_history`；
  - 严格规范 `SolveJob` 单调进度、取消并发语义、失败保留与新 `job_id` 重试语义（任务运行态更新不触发 `project_revision` 递增）；V1.0 CLI 支持预核对夹具或 `--confirm-verified`。

### M8. 交互式前端工作台 (`web_workbench`，V1.1+)
- **核心职责**：提供网表核对、2.54mm 交互画布微调、多方案对比与焊台实操模式，完整复用后端 `geometry_kernel` 坐标规范与 SVG 渲染标准。

---

## 四、核心数据结构设计

所有核心结构由后端 **Pydantic v2** 统一定义，导出标准 JSON Schema（`schema_version = "2.2.0"`）。

### 4.1 核心实体关系总览

```mermaid
erDiagram
    ProjectDocument ||--|| BoardSpec : "specifies"
    ProjectDocument ||--|| CanonicalNetlist : "contains"
    ProjectDocument ||--o{ PartDefinition : "embeds_part_snapshots"
    ProjectDocument ||--o{ FootprintDef : "embeds_footprint_snapshots"
    ProjectDocument ||--|| DesignConstraints : "guided_by"
    ProjectDocument ||--o{ LayoutCandidate : "produces"
    ProjectDocument ||--o| SolderingGuide : "generates_for_active"

    CanonicalNetlist ||--|{ ComponentInstance : "has"
    CanonicalNetlist ||--|{ NetDef : "has"
    CanonicalNetlist ||--o{ NetTieDef : "declares"
    ComponentInstance }o--|| PartDefinition : "instantiates_logic"
    ComponentInstance }o--|| FootprintDef : "uses_geometry"
    FootprintDef ||--|{ MountingVariant : "supports_postures"

    LayoutCandidate ||--|{ PlacementItem : "places"
    LayoutCandidate ||--|| RoutingSolution : "routes"
    LayoutCandidate ||--|| DrcAndScoreReport : "evaluated_by"
    LayoutCandidate ||--o| PrototypeVerification : "bench_verified_by"
    RoutingSolution ||--o{ PhysicalSegment : "materializes_as"
```

### 4.2 顶层工程文档：`ProjectDocument`

对应磁盘上的 `.perfproj.json` 单文件工程。

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `schema_version` | `string` | 是 | 语义版本号（当前 `"2.2.0"`），受 4.10 迁移机制管理 |
| `project_id` | `string (UUID)` | 是 | 工程唯一标识 |
| `revision` | `integer (>=1)` | 是 | 乐观并发版本号，每次合法写操作递增 `+1` |
| `name` | `string` | 是 | 工程名称 |
| `created_at` / `updated_at` | `ISO8601 string` | 是 | 创建与最后修改时间 |
| `board` | `BoardSpec` | 是 | 洞洞板物理规格与尺寸一致性参数 |
| `netlist` | `CanonicalNetlist` | 是 | 归一化网表（逻辑实例、网络、双图 NetTie 与核对状态） |
| `parts` | `map<part_def_id, PartDefinition>` | 是 | 本工程引用逻辑器件定义的完整快照 |
| `footprints` | `map<footprint_id, FootprintDef>` | 是 | 本工程引用纯物理封装的完整快照 |
| `constraints` | `DesignConstraints` | 是 | 物理、接地、锁定与工艺偏好约束 |
| `candidates` | `list<LayoutCandidate>` | 否 | 求解器产出的候选方案列表 |
| `active_candidate_id` | `string \| null` | 否 | 当前选中候选方案 ID（**非空时必须存在于 `candidates` 中**） |
| `soldering_guide` | `SolderingGuide \| null` | 否 | 当前焊接指南（带内容哈希与版本号防过期） |
| `scoring_config` | `ScoringConfig` | 是 | 当前工程使用的可配置评分阈值与权重快照 |
| `audit_log` | `list<AuditLogEntry>` | 否 | 变更审计与撤销历史：`{ operation_id, actor_id, operation_type, timestamp, summary, snapshot_id }` |

### 4.3 洞洞板规格、物理微观实体与 7 层占用模型

#### A. 物理规格 `BoardSpec`

坐标系基准：**正面朝上，左上角第 1 个可焊孔中心为 `(0, 0)`，`x` 向右、`y` 向下**；经 `geometry_kernel` 唯一换算 `X_mm = edge_margin_mm.left + x * pitch_mm`，`Y_mm = edge_margin_mm.top + y * pitch_mm`。

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `preset_id` | `string \| null` | 否 | 常见规格预设（如 `"perf_5x7cm"`, `"perf_7x9cm"`, `"perf_9x15cm"`, `"perf_2x8cm"`） |
| `board_type` | `enum` | 是 | `isolated_pad`（V1.x 主力）；预留 `stripboard` / `breadboard_perf` |
| `cols` / `rows` | `integer (>0)` | 是 | 焊盘网格列数与行数 |
| `pitch_mm` | `float (>0)` | 是 | 孔中心距，默认 `2.54` mm |
| `board_size_mm` | `{ width_mm, height_mm }` | 是 | 物理板外廓长宽（须与 `edge_margin_mm + (cols-1)*pitch_mm` 在 `2 * manufacturing_tolerance_mm` 内一致） |
| `edge_margin_mm` | `{ top, bottom, left, right }` | 是 | 最外圈孔中心到物理板边距离（毫米） |
| `hole_diameter_mm` | `float (>0)` | 是 | 钻孔直径，按板型可配置（淘宝标准板默认 `1.0` mm） |
| `pad_outer_diameter_mm` | `float (>hole_diameter_mm)` | 是 | 焊盘外径，按板型可配置（默认 `1.8` mm，必须小于 `pitch_mm`） |
| `manufacturing_tolerance_mm` | `float (>=0)` | 是 | 孔位/板边制造公差，默认 `0.2` mm |
| `hole_capacity_default` | `integer` | 是 | 单孔允许穿插终端数量，V1 严格为 `1` |
| `solder_joint_max_attachments` | `integer` | 是 | 单焊盘背面焊点允许汇接的最大终端数（含穿孔脚+贴焊线，默认 `3`；超过触发过载告警/错误） |
| `coordinate_labels` | `object` | 是 | `{ col_style: "A-Z"\|"1-N", row_style: "1-N"\|"A-Z", fiducial_corner: "top_left" }` |
| `mounting_holes` | `list<GridPoint>` | 否 | 安装螺丝孔占据的不可焊机械孔坐标 |
| `keepout_zones` | `list<GridRect>` | 否 | 自定义禁布区 |
| `preconnected_groups` | `list<list<GridPoint>>` | 否 | 预连通焊盘组（独立焊盘板为空；预留条形板扩展） |

#### B. 五类物理微观实体模型（Micro-Entity Model）

为消除 `GridPoint / pad / hole / wire` 混用，严格定义 5 个不同物理对象及其合法规则：

| 实体 | 物理含义 | 核心属性 |
| :--- | :--- | :--- |
| **`Hole`** | 板面坐标 `(x, y)` 处的机械钻孔 | `coord: GridPoint`, `diameter_mm`, `capacity = 1`, `occupant: LeadTerminal \| WireTerminal(through_hole) \| TestPin \| MountingHole \| null` |
| **`Pad`** | 围绕 `Hole` 的背面环形铜箔焊盘 | `coord: GridPoint`, `outer_diameter_mm`, `net_ids: set<net_id>`（正常 `≤1`，仅已确认 `single_pad_bridge` 允许 `≥2`）, `is_preconnected_group_id` |
| **`LeadTerminal`** | 器件的一根实体金属引脚 | `refdes`, `physical_pin`, `logical_pin`, `hole_coord`, `lead_diameter_mm`, `can_bend_tail: bool` |
| **`WireTerminal`** | 导线的起止端头 | `routing_id`, `net_id`, `termination_mode: "through_hole" \| "bottom_pad_surface"`, `coord: GridPoint`, `wire_diameter_mm` |
| **`SolderJoint`** | 焊接后在 `Pad` 上形成的实体焊锡点 | `coord: GridPoint`, `attached_terminals: list<LeadTerminal \| WireTerminal>`, `estimated_fillet_radius_mm`, `requires_soldering: bool` |

> **6 条微观占用与电气判定铁律**：
> 1. **单孔互斥**：一个 `Hole` 最多容纳 1 个穿孔实体（`LeadTerminal` 与 `WireTerminal(through_hole)` **严禁共孔**；正面跳线必须插入空 `Hole`）。
> 2. **表面贴焊允许**：`WireTerminal(bottom_pad_surface)`（如背面裸锡/镀锡铜线、背面 OK 线）允许附着在已插有 `LeadTerminal` 的 `Pad` 铜环背面，但受 `SolderJoint.max_attachments` 上限约束。
> 3. **焊盘单网约束**：一个 `Pad` 正常只能归属 1 个 `net_id`；只有声明的 `single_pad_bridge` NetTie 焊盘合法承载多个指定网络。
> 4. **焊接强制性**：任何 `LeadTerminal` 与 `Pad`、或 `WireTerminal` 与 `Pad` 之间要形成 `conductive_graph` 有效导通边，均必须生成对应 `SolderJoint` 记录（驱动焊接步骤与通断检查）。
> 5. **空间冲突界定**：孔位超容、焊点附着超限、导线压迫贴板本体、叠线高度超限、本体/禁布区相交 → 归类为 **物理空间冲突（几何/焊接 DRC）**。
> 6. **电气短路界定**：任意两个未声明 `single_pad_bridge` 的不同网络在 `conductive_graph` 中出现直接导电接触（同一 `Pad`、裸线交叉或焊锡几何走廊相交）→ 归类为 **电气短路（电气 DRC 硬错误）**。

#### C. 7 层物理空间占用模型（`BoardGridState`）

| 图层名 | 承载对象 | 冲突与跨越规则 |
| :--- | :--- | :--- |
| `1. hole_occupancy` | `Hole` 机械插装占用 | 严格互斥（容量 ≤ 1）；安装孔不可插任何终端 |
| `2. bottom_pad_net` | `Pad` 背面铜环电气归属 | 异网禁止共用（`single_pad_bridge` 除外） |
| `3. top_body_occupancy` | 正面器件 `body_rects_mm / courtyard_mm` 与可调件禁布区 | 器件间 2D 投影零重叠；`is_flush_mounted` 与 `is_adjustable` 区域禁止正面跳线穿越 |
| `4. top_wire_occupancy` | 正面 `TopInsulatedJumper` 绝缘跳线路径 | 仅允许绝缘线；须避开贴板件与可调件；两根正面绝缘跳线允许受控交叉，交叉点显式记录 `stack_order`（下层先敷设、上层后敷设），同时受叠层数（默认 `≤ 2`）与**总高度上限**（默认 `≤ 2.5mm`）双重硬约束 |
| `5. bottom_bare_occupancy` | 背面 `BottomBareTrace` + `BentLeadBridge` 裸导体 | 同网允许在公共 `Pad` 交汇成树；**异网严格 0 交叉、0 接触**，按膨胀胶囊体校验毫米级走线几何走廊净距 |
| `6. bottom_insulated_occupancy` | 背面 `BottomInsulatedWire`（OK 线/漆包线） | 绝缘外皮受控允许跨越 `bottom_bare_occupancy` 与其他背面绝缘线；交叉点记录 `stack_order`，同时受叠层数（默认 `≤ 2`）与**总高度上限**（默认 `≤ 1.5mm`，防背面翘板）双重硬约束，且不得压迫需要留孔的未焊区域 |
| `7. solder_joint_occupancy` | `SolderJoint` 焊点负载与焊锡扩散半径 | 统计每焊盘附着终端数与估算焊点半径，约束单焊盘不过载并计算与相邻异网焊盘的实际焊锡净距 |

### 4.4 逻辑器件定义与纯物理封装彻底解耦

#### A. 逻辑器件定义 `PartDefinition`（纯电气/逻辑层）

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `part_def_id` | `string` | 是 | 逻辑型号唯一 ID（如 `"ic_ne5532"`, `"ic_ne555"`, `"res_generic"`, `"diode_1n4148"`, `"mod_stm32_bluepill"`） |
| `name` | `string` | 是 | 可读型号名称 |
| `part_family` | `enum` | 是 | `resistor` \| `capacitor` \| `diode` \| `led` \| `transistor` \| `opamp` \| `timer` \| `logic_ic` \| `mcu` \| `regulator` \| `module` \| `connector` \| `trimmer` \| `generic` |
| `pins` | `list<LogicalPinDef>` | 是 | 逻辑引脚定义：`{ logical_pin, pin_name, electrical_type: "input"\|"output"\|"power"\|"ground"\|"passive"\|"nc" }` |
| `is_polarized` | `boolean` | 是 | **电气极性**（反接会烧毁或逻辑失效，如电解电容、二极管、LED、IC、稳压器为 `true`；普通电阻、瓷片电容为 `false`；与机械方向敏感性独立） |
| `swappable_pin_groups` | `list<list<string>>` | 否 | 电气等价可互换引脚组（如无极性电阻 `[["1", "2"]]`；二极管为 `[]`） |
| `allow_shared_physical_pin_groups` | `list<list<string>>` | 否 | 默认为空（严格 1 逻辑脚对 1 物理脚）；仅当器件明确存在多逻辑脚绑定同一物理脚时声明 |
| `swappable_subunits` | `list<SubunitSwapGroup>` | 否 | 可整体互换逻辑单元：`{ group_id, shared_fixed_pins: list<string>, units: list<{ unit_id, ordered_pins: list<string> }>, precondition: "identical_role_and_shared_power" }`（如 NE5532 共享 `["4","8"]`，可换 `A:["1","2","3"] ↔ B:["7","6","5"]`；NE555 为 `[]`） |
| `default_electrical_ratings` | `object \| null` | 否 | 参考电气极限：`{ max_voltage_v, max_current_ma, max_power_mw }` |
| `compatible_footprint_ids` | `list<string>` | 是 | 允许绑定的物理封装 ID 列表（如 `NE5532` 与 `NE555` 均可兼容 `["dip_8_socket", "dip_8_direct"]`） |

#### B. 纯物理封装定义 `FootprintDef` & 动态姿态 `MountingVariant`（零逻辑电气属性）

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `footprint_id` | `string` | 是 | 物理封装唯一标识（如 `"axial_0.25w"`, `"dip_8_socket"`, `"mod_stm32_bluepill"`） |
| `name` | `string` | 是 | 封装名称 |
| `category` | `enum` | 是 | `axial` \| `radial` \| `dip` \| `header` \| `module` \| `connector` \| `trimmer` |
| `origin_definition` | `string` | 是 | 封装局部原点与旋转中心约定（如 `"pin_1_grid_center"`），由 `geometry_kernel` 唯一解释 |
| `orientation_sensitive` | `boolean` | 是 | **机械/安装方向敏感性**（独立于电气极性：即使电气无极性，若因非对称外壳、插拔口朝向、旋钮位置或卡扣导致旋转 180° 会改变安装/操作边界，仍为 `true`） |
| `polarity_marker` | `object \| null` | 否 | 纯机械/外观方向标记（如 IC 座 1 脚缺口、外壳色环、接插件卡扣）：`{ type: "pin1_notch"\|"cathode_band"\|"plus_sign"\|"flat_edge"\|"key_slot", physical_pin, local_side }` |
| `is_flush_mounted` | `boolean` | 是 | 是否紧贴板面安装（DIP 座、排母、连接器为 `true`，正面跳线禁穿其本体下方） |
| `allow_bent_lead` | `boolean` | 是 | 引脚物理形态是否支持弯折复用（长软直插脚 `true`；短硬 DIP/排针 `false`） |
| `max_bent_lead_grids` | `integer` | 否 | 允许弯脚连焊的最大网格步长（默认 `2`，上限 `3`） |
| `min_lead_bend_radius_mm` | `float` | 否 | 引脚弯折最小安全半径（默认 `1.0` mm，防根部折断） |
| `is_adjustable` | `boolean` | 是 | 是否需预留顶部/侧面调节或插拔空间 |
| `access_keepout_side` | `enum \| null` | 否 | 局部朝向（`north/south/east/west/top`），由 `geometry_kernel` 旋转换算 |
| `mounting_variants` | `list<MountingVariant>` | 是 | 至少 1 种物理姿态变体 |
| `parametric_spec` | `object \| null` | 否 | 参数化生成器原始参数快照 |

`MountingVariant` 字段表：

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `variant_id` | `string` | 是 | 姿态 ID（如 `"standard"`, `"axial_flat_3"`, `"axial_upright_2"`） |
| `mounting_style` | `enum` | 是 | `standard` \| `axial_flat` \| `axial_upright` |
| `span_grids` | `integer \| null` | 否 | 轴向两脚孔距（如卧焊 `3/4/5`，立焊 `2`） |
| `pins` | `list<PhysicalPinSpec>` | 是 | `{ physical_pin, dx, dy, lead_diameter_mm }` |
| `body_rects_mm` | `list<RectMM>` | 是 | 实体 2D 投影外廓（单矩形或多子矩形并集，同一器件内部子矩形允许重叠） |
| `courtyard_mm` | `RectMM` | 是 | 外围安全包络（含公差裕量） |
| `height_mm` | `float (>0)` | 是 | 本姿态实际安装高度（毫米） |
| `clearance_keepout_mm` | `RectMM \| null` | 否 | 旋钮/拔插/散热附加禁布区 |
| `solder_access_zones` | `list<SolderAccessZone>` | 否 | `{ pad_offset: GridPoint, approach_cone_side: "any"\|"north"\|"south"\|"east"\|"west", min_clear_radius_mm: float }`（描述背面烙铁头进入方向与操作空间） |

### 4.5 归一化网表、实例与双图 NetTie：`CanonicalNetlist`

#### A. 器件实例 `ComponentInstance`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `refdes` | `string` | 是 | 工程内唯一位号（如 `R1`, `U1`, `MOD1`） |
| `part_def_id` | `string` | 是 | 引用 `ProjectDocument.parts` 中的逻辑器件定义 |
| `footprint_id` | `string` | 是 | 引用 `ProjectDocument.footprints` 中的物理封装（须在 `PartDefinition.compatible_footprint_ids` 内或经用户显式允许） |
| `value` | `string` | 是 | 必填标称值/参数（如 `10kΩ`, `100nF`, `NE5532`） |
| `part_number` | `string \| null` | 否 | 可选精确料号/型号（如 `NE5532P`, `STM32F103C8T6`） |
| `preferred_variant_id` | `string \| null` | 否 | 用户指定姿态变体 |
| `role_hint` | `enum` | 是 | `decoupling_cap` \| `opamp` \| `mcu` \| `power_reg` \| `connector` \| `module` \| `generic` |
| `nc_pins` | `list<string>` | 否 | 明确悬空不接（No-Connect）的逻辑引脚号（不触发悬空错误） |
| `subunit_assignments` | `map<schematic_unit_id, physical_unit_id>` | 否 | 实例级子单元初始/锁定映射 |
| `instance_overrides` | `object \| null` | 否 | 实例级逻辑覆写（如特殊情况下禁用某实例的引脚互换：`{ disable_pin_swap: bool, disable_subunit_swap: bool }`） |
| `pin_aliases` | `map<logical_pin, string>` | 否 | 实例级引脚功能别名 |
| `polarity_verified` | `boolean` | 是 | 当 `PartDefinition.is_polarized == true` 时需人工核对确认 |

#### B. 网络定义 `NetDef` 与可选精细电气参数 `ElectricalSpec`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `net_id` | `string` | 是 | 原始网络唯一 ID（**在任何 NetTie 场景下均永久保留，绝不合并抹除**） |
| `name` | `string` | 是 | 网络名（如 `VCC_5V`, `AGND`, `DGND`, `MOTOR_12V`） |
| `net_class` | `enum` | 是 | `power` \| `ground` \| `analog_sensitive` \| `high_freq` \| `digital` \| `signal` |
| `nodes` | `list<{ refdes, logical_pin }>` | 是 | `≥ 1` 个有效端点（`0` 端点非法；`1` 端点标为 `net_status = "single_pin_floating"` 触发非阻塞警告，避免误伤测试/预留排针；常规连通网络 `≥ 2` 端点） |
| `net_status` | `enum` | 是 | `normal` \| `single_pin_floating` |
| `electrical_spec` | `ElectricalSpec \| null` | 否 | 全部子字段可选，缺省按 `net_class` 派生：`{ voltage_min_v, voltage_max_v, current_max_ma, freq_max_hz, edge_rate_ns, sensitivity: "low"\|"medium"\|"high", wire_preference, recommended_wire_spec, min_clearance_mm, attribute_source: "schematic"\|"user_defined"\|"ai_inferred" }` |
| `verified_by_user` | `boolean` | 是 | 高风险网络强制核对标记 |

#### C. 双图电气拓扑与 `NetTieDef`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `tie_id` | `string` | 是 | 桥接唯一 ID |
| `connected_nets` | `list<net_id>` | 是 | 保留原始 `net_id` 的桥接网络对（如 `["AGND", "DGND"]`） |
| `implementation` | `enum` | 是 | `single_pad_bridge` \| `zero_ohm_resistor` |
| `bound_resistor_refdes` | `string \| null` | 否 | `zero_ohm_resistor` 时**必填**且必须存在于 `components` 中 |
| `anchor_pad` | `GridPoint \| null` | 否 | `single_pad_bridge` 时可选指定的共享汇接焊盘 |
| `confirmed_by_user` | `boolean` | 是 | **必须为 `true` 才生效** |

> **`single_pad_bridge` vs `zero_ohm_resistor` 六维严谨语义对照**：
>
> | 维度 | `single_pad_bridge`（单焊盘铜桥） | `zero_ohm_resistor`（0Ω 实体电阻） |
> | :--- | :--- | :--- |
> | **1. 原始 Net ID** | 完整保留（`AGND` / `DGND` 不合并） | 完整保留（`AGND` / `DGND` 不合并） |
> | **2. 直接导电图 `conductive_graph`** | 仅在声明的 `anchor_pad` 处存在 1 条合法 tie 边 | 两网**完全不连通**（两片独立铜箔边界） |
> | **3. 器件端口图 `component_terminal_graph`** | 无额外器件边 | 存在通过 `bound_resistor_refdes`（0Ω 电阻本体）的器件跨接边 |
> | **4. DRC 判别规则** | 仅豁免 `anchor_pad` 处的两网接触；板面任何其他位置相触均判硬 `short` | **零短路豁免**；两网在任何铜焊盘/走线处接触均判硬 `short` |
> | **5. 布线算法行为** | 分别将两网布至同一 `anchor_pad`，其余区域按异网严格隔离 | 按常规网表分别布至 0Ω 电阻的物理 1 脚与 2 脚 |
> | **6. 焊接指南展示** | 独立高亮步骤：“单点星型汇接焊盘（仅在此孔将 AGND 与 DGND 焊通）” | 作为常规 `low_component` 步骤：“插装并焊接 0Ω 桥接电阻 R0（隔离/单点连结 AGND-DGND）” |

#### D. 网表容器 `CanonicalNetlist`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `source_type` | `enum` | 是 | `kicad_net` \| `easyeda_std_net` \| `csv_json` \| `schematic_image_exp` \| `manual` |
| `components` | `list<ComponentInstance>` | 是 | 逻辑器件实例列表 |
| `nets` | `list<NetDef>` | 是 | 网络列表 |
| `net_ties` | `list<NetTieDef>` | 否 | 合法单点桥接列表 |
| `uncertain_items` | `list<UncertainItem>` | 否 | 导入或 VLM 疑点：`{ item_id, target_ref, message, resolved: bool }` |
| `verification_checklist` | `object` | 是 | `{ power_nets_checked, ic_pins_checked, polarity_checked, all_uncertains_resolved }` |

### 4.6 物理与信号布局约束集：`DesignConstraints`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `functional_groups` | `list<FunctionalGroup>` | 否 | `{ group_id, name, domain, member_refdes[], cohesion_weight, source, confirmed_by_user }` |
| `proximity_rules` | `list<ProximityRule>` | 否 | `{ source_refdes, target_refdes, target_pins[], max_manhattan_dist, priority, source, confirmed_by_user }` |
| `edge_preferences` | `list<EdgePreference>` | 否 | `{ refdes, preferred_edge: "any"\|"top"\|"bottom"\|"left"\|"right", face_outward: bool }` |
| `isolation_rules` | `list<IsolationRule>` | 否 | `{ group_a_id, group_b_id, min_gap_grids, source, confirmed_by_user }` |
| `grounding_rules` | `list<GroundingRule>` | 否 | `{ topology: "continuous_ground"\|"star_ground"\|"split_ground"\|"single_point_connection"\|"custom", ground_nets[], preferred_connection_points[], forbidden_connections[], return_path_constraints, priority, source, confirmed_by_user }` |
| `net_routing_rules` | `list<NetRule>` | 否 | `{ net_id, max_length_grids, prefer_bus_trunk, forbid_top_jumper, forbid_bottom_ok_wire, weight }` |
| `test_points` | `list<TestPointReq>` | 否 | `{ net_id, label, require_adjacent_gnd: bool }` |
| `locked_placements` | `list<LockedPlacement>` | 否 | `{ refdes, origin, rotation, variant_id }` |
| `craft_preferences` | `object` | 是 | `{ allow_bent_lead_reuse: bool, allow_upright_axial: bool, allow_bottom_insulated_wire: bool, bottom_ok_wire_penalty: float, prefer_orthogonal_jumpers: bool, max_stacked_insulated_wires: int, max_top_wire_stack_height_mm: float, max_bottom_wire_stack_height_mm: float }` |

### 4.7 落位、统一 `PhysicalSegment` 与完整布线方案

#### A. 器件落位 `PlacementItem`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `refdes` | `string` | 是 | 器件位号 |
| `variant_id` | `string` | 是 | 实际选用的 `MountingVariant` 姿态 ID |
| `origin` | `GridPoint { x, y }` | 是 | 封装原点所在焊盘坐标（正面俯视基准） |
| `rotation` | `enum (0\|90\|180\|270)` | 是 | 顺时针旋转角度 |
| `pin_swap_map` | `map<logical_pin, physical_pin>` | 否 | 逻辑引脚 → 物理引脚映射（含子单元互换结果；映射方向严格固定为 `logical -> physical`） |
| `pin_grid_map` | `map<logical_pin, GridPoint>` | 是 | 各逻辑引脚落点 `Hole` 坐标 |
| `occupied_body_rects_mm` | `list<RectMM>` | 是 | 经 `geometry_kernel` 变换后的多矩形实体 2D 投影（与 `MountingVariant.body_rects_mm` 严格同构） |
| `occupied_courtyard_mm` | `RectMM` | 是 | 经 `geometry_kernel` 变换后的安全外围框（供 DRC 直接精确判定） |
| `board_access_edge` | `enum \| null` | 否 | 经旋转换算后的对外插拔/调节方向 |
| `is_locked` | `boolean` | 是 | 是否为用户锁定器件 |

#### B. 统一物理线段原语 `PhysicalSegment` 与 4 类布线参与矩阵

所有 4 类布线对象在参与空间碰撞、7 层占用写入与 DRC 几何净距校验时，均投影/实例化为统一的 `PhysicalSegment`：

| 字段名 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `segment_id` | `string` | 是 | 物理线段唯一 ID |
| `source_routing_id` | `string` | 是 | 归属的布线对象 ID（`trace_id / bridge_id / jumper_id / wire_id`） |
| `net_id` | `string` | 是 | 归属原始网络 ID |
| `layer` | `enum` | 是 | `bottom_bare` \| `bottom_bent_lead` \| `top_insulated` \| `bottom_insulated` |
| `start_terminal` / `end_terminal` | `LeadTerminal \| WireTerminal` | 是 | 明确起止微观终端对象及附着模式（`through_hole` vs `bottom_pad_surface`） |
| `waypoints` | `list<GridPoint>` | 是 | 有序路径节点 |
| `width_or_diameter_mm` | `float (>0)` | 是 | 走线宽度或导线外径（毫米） |
| `height_mm` | `float (>0)` | 是 | 单线垂直高度/厚度（毫米，用于叠线总高度与顶歪检测） |
| `stack_order` | `integer (>=0)` | 是 | 同格/交叉点上下层序（`0` = 紧贴板面最先敷设，`1` = 上层跨线；与 `SolderingGuide` 敷设顺序严格绑定） |
| `is_insulated` | `boolean` | 是 | 是否带可靠绝缘外皮 |
| `bend_info` | `{ bend_count: int, min_bend_radius_mm: float, max_allowed_bends: int \| null }` | 是 | 弯折次数、最小弯折半径及弯折上限（如 `BentLeadBridge` 默认 `max_allowed_bends = 2`） |
| `required_clearance_mm` | `float (>=0)` | 是 | 与其他异网裸导体的最小几何净距 |

> **`PhysicalSegment` 线段膨胀、弯折与绝缘交叉几何规则**：
> 1. **圆端胶囊膨胀（Capsule Inflation）**：每段折线按半宽 `r = width_or_diameter_mm / 2` 向外膨胀形成圆端胶囊体；异网裸导体走廊判定采用膨胀后安全包络 `r + required_clearance_mm / 2`，防止仅测 1D 中心线漏检拐角与斜向近距接触。
> 2. **弯折几何限制**：背面裸锡/弯脚仅允许正交 `90°` 折点，绝缘飞线允许 `45°/90°` 折点；圆弧拐角需满足 `actual_bend_radius_mm >= min_bend_radius_mm`；弯脚复用默认 `bend_count <= 2` 防根部疲劳折断。
> 3. **碰撞判定边界**：同层裸导体异网胶囊体（含 `required_clearance_mm`）相交即硬 `error`；同网同层仅允许在共享 `Pad` 节点处端点重合；跨层仅在穿孔冲突或总高度超限时触发碰撞。
> 4. **绝缘交叉上下层与总高度上限**：绝缘导线交叉处须满足 `stack_order` 严格递增（下层先焊、上层后跨），交叉点重叠数 `<= max_stacked_insulated_wires`（默认 `2`），且交叉点累计总高度 `sum(height_mm)` 满足正面 `<= max_top_wire_stack_height_mm`（默认 `2.5mm`）、背面 `<= max_bottom_wire_stack_height_mm`（默认 `1.5mm`，防翘板），超限均升级为硬 `error`。

> **4 类布线在碰撞检测、DRC 与布线求解中的参与矩阵**：
>
> | 布线类型 | 写入占用图层 | 终端附着方式 | 能否跨越异网 | DRC 核心校验项 |
> | :--- | :--- | :--- | :---: | :--- |
> | **`BottomBareTrace`** | `bottom_bare` + `bottom_pad_net` + `solder_joint` | `bottom_pad_surface` | **严禁** | 异网 0 交叉、几何走廊净距、焊点负载、拖锡连锡风险 |
> | **`BentLeadBridge`** | `bottom_bare` + `bottom_pad_net` + `solder_joint` | 源为 `LeadTerminal` 尾端，目标为 `bottom_pad_surface` | **严禁** | 长度 `≤ max_bent_lead_grids`、弯折半径、不分支、不堵未插器件孔 |
> | **`TopInsulatedJumper`** | `hole`（两端空孔）+ `top_wire` + `bottom_pad_net` + `solder_joint` | 两端均为 **`through_hole`（必落空孔）** | 仅可受控跨越其他正面绝缘线（叠层≤2） | 强制绝缘、起止为空孔、避开 `is_flush_mounted` / `is_adjustable` 本体、叠高上限 |
> | **`BottomInsulatedWire`** | `bottom_insulated` + `bottom_pad_net` + `solder_joint` | `bottom_pad_surface`（不占空孔） | **受控允许**跨越 `bottom_bare` 及其他背面绝缘线（叠层≤2） | 绝缘可靠、焊点负载不超限、叠线层数不超限、无裸端露铜短路 |

#### C. 完整布线方案 `RoutingSolution`

| 字段名 | 类型 | 必填 | 说明与核心子字段 |
| :--- | :--- | :---: | :--- |
| `bottom_bare_traces` | `list<BottomBareTrace>` | 是 | `{ trace_id, net_id, start_pad, end_pad, path_points, routing_method: "solder_bridge"\|"tinned_copper_wire", trace_width_mm, wire_diameter_mm, solder_joint_pads, is_power_trunk, min_clearance_mm, crossing_risk }` |
| `bent_lead_bridges` | `list<BentLeadBridge>` | 是 | `{ bridge_id, net_id, source_refdes, source_physical_pin, target_pad, target_refdes_pin, path_points, lead_diameter_mm, min_bend_radius_mm, bend_length_grids }` |
| `top_insulated_jumpers` | `list<TopInsulatedJumper>` | 是 | `{ jumper_id, net_id, start_hole, end_hole, waypoints, is_insulated: true, wire_spec: "insulated_solid_24awg"\|"silicone_24awg"\|"enameled_wire", wire_outer_diameter_mm, height_mm, length_mm }` |
| `bottom_insulated_wires` | `list<BottomInsulatedWire>` | 是 | `{ wire_id, net_id, start_pad, end_pad, waypoints, is_insulated: true, wire_spec: "ok_wire_30awg"\|"enameled_0.3mm", wire_outer_diameter_mm, height_mm, crossed_trace_ids, length_mm }` |
| `solder_joints` | `list<SolderJoint>` | 是 | 整板所有需要焊接的 `SolderJoint` 实例汇总（驱动负载 DRC 与焊接清单） |
| `physical_segments` | `list<PhysicalSegment>` | 是 | 由上述 4 类布线统一展开的物理线段视图（供 DRC 与几何碰撞统一消费） |
| `net_tie_realizations` | `list<NetTieRealization>` | 否 | `{ tie_id, implementation, pad: GridPoint \| null, bound_resistor_refdes: string \| null }` |
| `test_point_pads` | `list<TestPointPad>` | 否 | `{ net_id, label, pad: GridPoint, paired_gnd_pad: GridPoint \| null }` |
| `unrouted_nets` | `list<UnroutedNet>` | 是 | `{ net_id, disconnected_components: list<list<GridPoint>>, reason }`（`success` 时必为空） |

### 4.8 候选方案、硬门控 DRC、可配置评分与样机验证

#### A. 候选方案 `LayoutCandidate` & 样机验证 `PrototypeVerification`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `candidate_id` | `string` | 是 | 候选方案唯一 ID |
| `candidate_revision` | `integer (>=1)` | 是 | 该方案局部修订号 |
| `candidate_content_hash` | `string (SHA256)` | 是 | **依赖内容哈希**：对 `{ board, netlist, parts(referenced), footprints(referenced), placements, routing, effective_constraints }` 按 **RFC 8785 (JCS) 规范化 JSON** 序列化后计算 `SHA-256`（见下方失效规则） |
| `strategy_profile` | `enum` | 是 | `easy_solder`（默认基准）\| `signal_layout_first` \| `compact` \| `custom` |
| `solve_status` | `enum` | 是 | `success` \| `partial` \| `failed` |
| `failure_reasons` | `list<FailureReason>` | 否 | `{ code: "insufficient_channels"\|"locked_conflict"\|"board_overflow"\|"unavoidable_crossing"\|"timeout"\|"cancelled", detail, involved_refdes[], involved_nets[] }` |
| `placements` | `list<PlacementItem>` | 是 | 器件落位列表 |
| `routing` | `RoutingSolution` | 是 | 物理连接图 |
| `evaluation` | `DrcAndScoreReport` | 是 | 软件 DRC 与启发式评分报告 |
| `prototype_verification` | `PrototypeVerification \| null` | 否 | **真实样机验证记录**（与软件通过严格区分）：`{ prototype_verified: bool, verified_by, verified_at, iron_tip_mm, solder_wire_mm, continuity_passed: bool \| null, power_on_passed: bool \| null, bench_notes }`（**状态一致性强校验：当 `continuity_passed` 或 `power_on_passed` 不为 `true` 时，严禁 `prototype_verified = true`**） |

> **`candidate_content_hash` 规范化算法与失效边界**：
> - **序列化与算法**：使用 **RFC 8785（JCS）规范化 JSON**（键名字典序排序、UTF-8、无多余空白、数值规范化）后计算 **SHA-256** 十六进制摘要。
> - **必然导致哈希变化与焊接指南过期的依赖字段**：`board`（板型/孔距/孔洞/禁布区）、`netlist`（器件实例/网络连接/NetTie）、被引用的 `parts` 与 `footprints`、`placements`（含 `pin_swap_map / pin_grid_map / variant_id`）、`routing`（全部 4 类走线/焊点/NetTie/测试点），以及影响物理布局或焊接工艺的 `effective_constraints`（`locked_placements / grounding_rules / net_routing_rules / test_points / craft_preferences` 及已确认的分区/邻近/隔离/靠边约束）。
> - **不计入哈希的纯展示/过程字段（修改后不使方案或指南失效）**：`ProjectDocument.name`、`updated_at`、`audit_log`、`SolderingStep.completed` 与 `ContinuityCheck.checked` 焊台勾选状态、`PrototypeVerification.bench_notes`、前端视口缩放状态、以及 `confirmed_by_user == false` 的未采纳 AI 建议草案。

#### B. 硬门控 DRC、风险分级与可配置评分 `DrcAndScoreReport`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `drc_passed` | `boolean` | 是 | 硬性 DRC 违规（`severity == "error"`）是否为 `0` |
| `software_solderable` | `boolean` | 是 | **软件硬门控判定**：`software_solderable = drc_passed && (unrouted_nets.length == 0)`（仅代表满足硬物理约束，不等同无风险或 `prototype_verified`） |
| `solderability_status` | `enum` | 是 | `pass_clean`（绿色：无硬错、无未布通且无 `confirm_required` 警告）\| `pass_with_risk_confirmation`（琥珀色：`software_solderable=true` 但存在需人工确认的严重工艺警告，**禁止展示为无风险绿色通过**）\| `blocked_invalid`（红色：不可焊） |
| `requires_risk_ack` | `boolean` | 是 | 是否存在尚未确认的高危工艺警告（为 `true` 时 UI 与焊接指南首页置顶强制展示风险清单） |
| `acknowledged_warning_ids` | `list<string>` | 否 | 用户已审阅确认的 `confirm_required` 警告 ID 集合 |
| `rank_tier` | `enum` | 是 | `valid`（`software_solderable == true`）\| `invalid`（`partial / failed` 永不排在 `valid` 之前） |
| `violations` | `list<DrcViolation>` | 是 | `{ violation_id, code, severity: "error"\|"warning"\|"info", action_level: "blocking_error"\|"confirm_required"\|"advisory", drc_layer: "geometry"\|"electrical"\|"soldering"\|"craft_sequence", risk_origin: "actual_contact"\|"routing_introduced"\|"package_inherent"\|"process_congestion", category, message, coords[], involved_refdes[], involved_nets[], fix_hint }` |
| `scoring_config_version` | `string` | 是 | 引用的 `ScoringConfig` 版本号，确保评分可配置、可追溯 |
| `metrics` | `ScoreMetrics` | 是 | 原始客观统计（飞线数、背面 OK 线数、走线总长、拐弯数、弯脚省线数、去耦最大距、敏感网长、接口靠边率、布线引入连锡风险对数、封装天然相邻高危对数、焊点最大附着数、板面占用率） |
| `sub_scores` | `object` | 是 | 4 项归一化启发式子分（`[0, 100]`）：`{ solderability, signal_layout_score, neatness, compactness }` |
| `overall_score` | `float \| null` | 是 | 仅 `rank_tier == "valid"` 时按 `ScoringConfig` 权重计算；`invalid` 置 `null` |

> **DRC 风险分级与 `software_solderable` 展示规范**：
>
> | 风险层级 (`action_level`) | 典型情形 | 对 `software_solderable` 影响 | 界面与焊接指南展示规则 |
> | :--- | :--- | :--- | :--- |
> | **`advisory`（仅提示 `info` / 轻 `warning`）** | 封装自身天然 1 格相邻引脚（如 DIP/排针）、轻微走线拐弯偏多、单脚预留测试网 | **不影响**（仍可为 `pass_clean`） | 常规提示栏显示；封装天然相邻异网脚自动收录进万用表 `must_not_short` 必检表 |
> | **`confirm_required`（高危工艺 `warning`）** | 布线引入的异网平行拖锡连锡风险、背面 OK 线超过建议数、焊点附着数达到上限临界值（如 `= 3`）、接近烙铁头最小操作半径 | `software_solderable` 仍可为 `true`，但状态锁定为 **`pass_with_risk_confirmation`** | **严禁显示为绿色无风险通过**；必须以琥珀色风险横幅展示坐标与详情，焊接指南首页强制列出未解决风险摘要，支持用户勾选确认 |
> | **`blocking_error`（必须升级为硬 `error`）** | 任何实际异网导电接触、孔位超容（`>1`）、焊点附着超硬上限（`> max_attachments`）、绝缘线叠层或总高度超硬上限、高压网低于安全净距、未连通开路、贴板器件下方穿跳线、弯脚堵孔时序冲突 | 强制 **`software_solderable = false`**、状态 **`blocked_invalid`** | 红色阻断展示，禁止直接导出为“可焊定稿”，高亮冲突坐标供修复或重算 |

> **默认策略加权矩阵（存储在 `ScoringConfig`，可版本化配置，仅对 `valid` 方案生效）**：
> - `easy_solder`：`0.45 * solderability + 0.20 * signal_layout_score + 0.25 * neatness + 0.10 * compactness`
> - `signal_layout_first`：`0.20 * solderability + 0.50 * signal_layout_score + 0.20 * neatness + 0.10 * compactness`
> - `compact`：`0.25 * solderability + 0.20 * signal_layout_score + 0.20 * neatness + 0.35 * compactness`

### 4.9 依赖感知焊台实操与打印校准指南：`SolderingGuide`

| 字段名 | 类型 | 必填 | 说明与校验规则 |
| :--- | :--- | :---: | :--- |
| `candidate_id` | `string` | 是 | 关联方案 ID |
| `candidate_revision` / `guide_revision` | `integer` | 是 | 关联方案修订号与指南版本号 |
| `generated_at` | `ISO8601 string` | 是 | 生成时间戳 |
| `candidate_content_hash` | `string (SHA256)` | 是 | 锁定生成时依据的依赖内容哈希（与 `LayoutCandidate.candidate_content_hash` 采用同一 RFC 8785 + SHA-256 规范）；不一致时强制标为 `is_outdated = true` |
| `unacknowledged_risks` | `list<DrcViolation>` | 否 | 生成时关联方案存在的全部 `confirm_required` 工艺警告快照（在焊台指南首页置顶醒目提示） |
| `mirror_spec` | `object` | 是 | `{ flip_operation: "front_up_flip_around_vertical_axis_like_book_page", formula: "x_back = cols - 1 - x_front, y_back = y_front", fiducial_marker: "TOP-L arrow mirrored on back", mirror_component_markings: true }` |
| `print_calibration` | `PrintCalibrationSpec` | 是 | **1:1 打印校准规范**：`{ scale_ratio: 1.0, pitch_mm: 2.54, ruler_x_mm: 50.0, ruler_y_mm: 50.0, pitch_check_interval_count: 10, pitch_check_hole_count: 11, pitch_check_mm: 25.4, measurement_target: "first_to_last_hole_center", no_fit_to_page_warning: string, pin1_legend_included: true }`（10 个孔间隔 = 25.40mm，对应 11 个孔中心，测量首末两个孔中心距离） |
| `pin_label_policy` | `string` | 是 | 引脚互换标注规范：若 `pin_swap_map` 生效，必须渲染为 **`"<refdes> 物理 <phys> 脚（原网表 Pin <logic>）"`** |
| `bom_summary` | `list<BomItem>` | 是 | 备料汇总表（器件清单 + 跳线/镀锡铜线/30AWG OK 线估算长度） |
| `steps` | `list<SolderingStep>` | 是 | **依赖感知无环 DAG**：`{ step_index, depends_on_steps: list<int>, phase: "top_jumper"\|"low_component"\|"ic_socket_header"\|"tall_module"\|"bent_lead_fold_and_solder"\|"net_tie_bridge"\|"power_bus"\|"bare_signal_trace"\|"bottom_ok_wire"\|"test_point", view_side: "top"\|"bottom_mirror", title, instruction, highlight_ids[], keep_lead_pins: [{ refdes, physical_pin, logical_pin, action: "keep_untrimmed_defer_fold"\|"keep_and_fold_now", keep_length_mm, bend_dir, target_pad, note }], completed: bool }` |
| `multimeter_checks` | `list<ContinuityCheck>` | 是 | 万用表蜂鸣档检查表：`{ check_type: "must_be_connected"\|"must_not_short", risk_origin, label, pad_a, pad_b, reason, checked: bool }`（自动收录全部高危相邻封装引脚如 VCC/GND 相邻脚） |

### 4.10 `schema_version` 版本迁移与回滚机制

| 环节 | 强制规范 |
| :--- | :--- |
| **版本策略** | 采用 `MAJOR.MINOR.PATCH`：`PATCH` 仅修订说明或可选元数据；`MINOR` 新增带默认值的向后兼容字段；`MAJOR` 存在结构拆分或破坏性变更 |
| **写前原始备份** | 任何自动迁移执行前，必须先将原始字节流无损备份至 `.snapshots/pre_migrate_<from_ver>_<timestamp>.perfproj.json` |
| **链式迁移管线** | 维护确定性增量迁移器链（如 `2.0.0 → 2.1.0 → 2.2.0`），对新增可选字段按文档约定填充默认值 |
| **不兼容字段保留** | 遇到旧版废弃或无法无损映射的字段，严禁静默丢弃：暂存至 `_unmapped_legacy_fields` 并生成迁移报告提示用户审阅 |
| **不可自动迁移阻断** | 若迁移涉及歧义语义拆分（例如旧版 `FootprintDef` 混写极性/可换脚需拆分至 `PartDefinition` 且无法唯一推断型号），暂停自动写回并弹窗/CLI 交互提示人工确认映射 |
| **失败原子回滚** | 迁移任一步校验失败（Pydantic 校验不通过），立即中止、删除临时输出，保留原文件完好并返回明确错误码与原始备份路径 |

### 4.11 数据结构边界条件与模型校验不变量

1. **引用完整性**：`active_candidate_id` 非空时必须存在于 `candidates`；所有 `ComponentInstance.part_def_id / footprint_id` 必须在 `parts / footprints` 快照中存在；`NetTieDef(zero_ohm_resistor).bound_resistor_refdes` 必须在 `components` 中存在。
2. **板幅几何自洽**：`BoardSpec` 校验 `edge_margin_mm.left + (cols - 1) * pitch_mm + edge_margin_mm.right` 与 `board_size_mm.width_mm` 误差不超过 `2 * manufacturing_tolerance_mm`（行方向同理），且 `hole_diameter_mm < pad_outer_diameter_mm < pitch_mm`。
3. **多矩形并集碰撞规则**：两个器件的 `occupied_body_rects_mm` 碰撞判定取**并集**（A 的任意子矩形与 B 的任意子矩形相交即碰撞）；同一器件内部各子矩形允许重叠。
4. **单端点网络与 NC 引脚**：`NC` 引脚显式记录在 `ComponentInstance.nc_pins` 中；`1` 端点网络允许存在（标为 `single_pin_floating` 告警）；`0` 端点空网络直接校验失败。
5. **引脚映射合法性校验（8 条强不变量）**：
   - 5.1 所有引用到的 `logical_pin`（含 `NetDef.nodes`、`ComponentInstance.nc_pins`、`pin_swap_map` 键、`pin_grid_map` 键）必须存在于对应 `PartDefinition.pins` 中；
   - 5.2 `pin_swap_map` 中的所有目标 `physical_pin` 必须存在于当前所选 `MountingVariant.pins` 中；
   - 5.3 `pin_swap_map`（方向恒定为 `logical_pin → physical_pin`）必须严格满足 `PartDefinition.swappable_pin_groups / swappable_subunits` 的交换条件（同属同一实例、共享固定电源脚、端口签名一致），且服从 `ComponentInstance.instance_overrides`；
   - 5.4 默认严格单射：**禁止多个逻辑引脚映射到同一物理引脚**，除非 `PartDefinition.allow_shared_physical_pin_groups` 明确允许；
   - 5.5 `PlacementItem.pin_grid_map` 必须与 `pin_swap_map` 及 `geometry_kernel` 坐标变换结果严格一致；
   - 5.6 任意两个不同物理引脚（同器件内或跨器件）不得非法占用同一个机械 `Hole`；
   - 5.7 声明在 `ComponentInstance.nc_pins` 中的引脚不得同时出现在任何正常 `NetDef.nodes` 中；
   - 5.8 任何对 `pin_swap_map`、`subunit_assignments` 或 `PartDefinition.pins` 的修改，均必须导致 `candidate_content_hash` 变化，并强制触发关联 `LayoutCandidate` 重新 DRC 校验与 `SolderingGuide` 标记 `is_outdated = true`。
6. **样机验证状态一致性校验**：`PrototypeVerification` 校验当 `continuity_passed != true` 或 `power_on_passed != true`（含 `false` 或 `null` 未测）时，**严禁 `prototype_verified = true`**。

---

## 五、Agent / API 开放契约、安全与异步任务规范

### 5.1 安全、权限与双域并发控制基线

| 维度 | 强制规范 |
| :--- | :--- |
| **本地文件沙箱与导出路径约束** | 强制配置 `WORKSPACE_ROOT` 白名单目录，所有路径规范化并拒绝 `..` 及越界软链接；`build_soldering_guide` 的导出文件严格限定于 `<WORKSPACE_ROOT>/exports/<project_id>/` 目录内，按 `overwrite_policy`（默认 `versioned_filename`，可选 `fail_if_exists` / `overwrite_within_export_dir`）防静默覆盖 |
| **认证与网络绑定** | 默认仅监听 `127.0.0.1`；REST 与 MCP Streamable HTTP 强制本地 Bearer Token |
| **权限与副作用严格一致** | 显式划分 `read`（零持久化副作用）、`write`（改变持久化对象状态）、`destructive`（删除/回滚，默认禁止外部 Agent 自动调用）；**外部 Agent 不可改原始网表、不可删 `locked_placements`、不可直接覆盖 `active_candidate_id`** |
| **双域乐观并发与审计** | 严格区分两个独立持久化版本域：**`project_revision`**（`ProjectDocument.revision`，仅在 `.perfproj.json` 实际落盘修改时递增）与 **`library_revision`**（工作区共享器件/封装库版本，仅在 `scope = "library"` 写入时递增）；写操作按实际持久化目标校验 `expected_project_revision` 或 `expected_library_revision`（冲突返回 `409 Conflict`），附带 `operation_id / actor_id`，写前自动生成 `.snapshots/` 快照并追加 `audit_log` |

### 5.2 异步作业契约与生命周期语义：`SolveJob`

| 字段名 | 类型 | 说明与不变量 |
| :--- | :--- | :--- |
| `job_id` / `parent_job_id` | `UUID / UUID \| null` | 任务唯一 ID；**`retry_job` 永远创建新 `job_id`** 并关联 `parent_job_id`，历史任务记录不可变 |
| `base_project_revision` | `integer (>=1)` | 创建任务时绑定的工程快照版本号（用于任务完成提交候选时检测工程是否已漂移） |
| `job_type` | `enum` | `solve_layout` \| `agent_refine` \| `vlm_import` |
| `status` | `enum` | `queued` → `running` → (`completed` \| `failed` \| `cancelling` → `cancelled`) |
| `stage` | `string` | 当前阶段（如 `"placing"`, `"routing_feedback_iter_2"`, `"drc_eval"`） |
| `progress_pct` | `float (0..100)` | **严格单调不减**（按阶段分段映射：`placing 0-40%`、`routing 40-85%`、`drc_score 85-100%`） |
| `save_partial_on_cancel` | `boolean` | 默认 `false`（取消时清理未完成中间态，不污染工程）；为 `true` 时仅保存最近完整迭代快照并标为 `solve_status = "partial"`，**绝不覆盖 `active_candidate_id`** |
| `result_ref` | `string \| null` | 完成后生成的 `candidate_id`（或失败/超时/漂移时保留的只读独立作业结果引用） |
| `error` | `{ code, message, retryable } \| null` | 结构化错误返回 |

> **任务状态、版本边界与取消/重试并发规则**：
> 1. **运行态不改工程版本**：`SolveJob` 的 `queued / running / stage / progress_pct / cancelling / cancelled / failed` 均持久化在独立作业存储中，**不触发 `ProjectDocument.revision` 递增**；仅当任务产出的候选方案最终原子追加进 `ProjectDocument.candidates` 时，`project_revision` 才递增 `+1`。若任务运行期间工程已发生修改（`current_project_revision != base_project_revision`），系统不静默覆写工程，而是将产出保留为作业独立结果供用户显式合并或基于新版本重跑。
> 2. **`cancel_job` 并发语义**：按 `job_id` 执行（对已 `cancelled` 幂等返回 `200`；对已达终态 `completed / failed` 返回 `409 Conflict`）；不要求传 `expected_project_revision`，仅当 `save_partial_on_cancel = true` 且向工程落盘提交部分结果时校验当前 `project_revision`。
> 3. **`retry_job` 并发语义**：必须校验 `expected_project_revision`（确保基于已知工程版本发起新作业），生成全新 `job_id` 与 `parent_job_id`，不修改原作业状态也不直接改变 `project_revision`。

### 5.3 标准化工具与接口总览（MCP / REST / CLI 一一映射）

| 工具 / 接口名 | 权限级别 | 持久化目标与版本检查 | 执行模式 | 输入核心结构 | 输出核心结构 |
| :--- | :---: | :--- | :---: | :--- | :--- |
| `import_netlist` | `write` | 工程（校验 `expected_project_revision`） | 同步 / 异步(VLM) | 标准网表/CSV 或小电路图片 + `expected_project_revision` | `CanonicalNetlist` + 新 `project_revision` |
| `confirm_netlist_checklist` | `write` | 工程（校验 `expected_project_revision`） | 同步 | `project_id` + 确认项与 `NetTie` + `expected_project_revision` | 更新后的 `CanonicalNetlist` + 新 `project_revision` |
| `upsert_part_definition` | `write` | `scope="library"` 校验 `expected_library_revision`；`scope="project"` 校验 `expected_project_revision` | 同步 | `scope` + `PartDefinition` + 对应 `expected_*_revision` | `PartDefinition` + 对应新 `revision` |
| `upsert_footprint` | `write` | `scope="library"` 校验 `expected_library_revision`；`scope="project"` 校验 `expected_project_revision` | 同步 | `scope` + 参数化规格或 `FootprintDef` + 对应 `expected_*_revision` | `FootprintDef` + 对应新 `revision` |
| `suggest_constraints` | **`read`** | **零持久化副作用** | 同步 / 异步 | `project_id`（调用 AI 或离线基础规则） | 草案态 `DesignConstraints`（`confirmed_by_user=false`） |
| `patch_constraints` | `write` | 工程（校验 `expected_project_revision`） | 同步 | `project_id` + 局部约束/锁定 + `expected_project_revision` | 更新后的 `DesignConstraints` + 新 `project_revision` |
| `start_solve_job` | `write` | 作业存储（绑定 `expected_project_revision` 为 `base_project_revision`，启动时不递增工程版本） | **异步 (`SolveJob`)** | `project_id` + 策略列表（默认 `["easy_solder"]`）+ 预算 + `expected_project_revision` | `SolveJob`（含 `job_id`） |
| `get_job_status` | `read` | 零副作用 | 同步 / SSE | `job_id` | `SolveJob` |
| `cancel_job` | `write` | 作业存储（按 `job_id` 幂等中断；终态返回 `409`；不改工程版本，除非提交部分快照） | 同步 | `job_id` + 可选 `save_partial_on_cancel` | 更新后的 `SolveJob` |
| `retry_job` | `write` | 作业存储（校验 `expected_project_revision`，创建新 `job_id` 并关联 `parent_job_id`） | 同步 | `parent_job_id` + `expected_project_revision` | 新 `SolveJob` |
| `run_drc_evaluate` | `read` | 零副作用 | 同步 | `BoardSpec` + `CanonicalNetlist` + `parts/footprints` + 布局布线 | `DrcAndScoreReport`（含 `solderability_status`） |
| `build_soldering_guide` | `write` | 工程（校验 `expected_project_revision`）+ 安全导出目录 `<WORKSPACE_ROOT>/exports/<project_id>/` | 同步 | `project_id` + `candidate_id` + 导出格式 + `overwrite_policy` + `expected_project_revision` | `SolderingGuide`（含打印校准与未确认风险）+ 导出文件路径 + 新 `project_revision` |
| `record_prototype_verification` | `write` | 工程（校验 `expected_project_revision`） | 同步 | `project_id` + `candidate_id` + `PrototypeVerification` + `expected_project_revision` | 更新后的 `LayoutCandidate` + 新 `project_revision` |
| `rollback_snapshot` | `destructive` | 工程（校验 `expected_project_revision`） | 同步 | `project_id` + `snapshot_id` + `expected_project_revision` | 恢复后的 `ProjectDocument` + 新 `project_revision` |

---

## 六、增强型基准测试体系与实物验收标准

### 6.1 五组核心电赛电路（T1 ~ T5）

| 编号 | 基准电路 | 规模 | 核心验证点 |
| :---: | :--- | :--- | :--- |
| **T1** | 电阻分压 + LED 指示 | 5 器件 / 5 网络 | 2.54mm 网格、轴向立/卧焊、两段式留脚不堵孔、极性 LED 镜像 |
| **T2** | NE5532 两级运放滤波（对比 NE555 同封装校验） | ~16 器件 / 14 网络 | `PartDefinition` 解耦防 NE555 误换脚、NE5532 子单元互换与物理引脚标注、去耦就近 |
| **T3** | STM32 最小系统 + OLED/按键/电源模块 | ~20 器件 / 35 网络 | 模块多矩形 2D 防碰撞、单孔防排针插飞线、背面 OK 线受控启用、贴板 IC 座避让 |
| **T4** | 模数混合调理板（电源 + 运放 + ADC + SMA） | ~35 器件 / 55 网络 | `single_pad_bridge` 与 `zero_ohm_resistor` 双图 NetTie、可选电气参数、测试点 |
| **T5** | 人为构造不可布通 / 锁件冲突对抗用例 | 超密或互锁 | 验证绝不虚假报绿，返回 `partial/failed`、`software_solderable = false` 与清晰归因 |

### 6.2 十类工程专项测试矩阵

| 类别 | 测试输入 | 预期结果 | 量化验收标准 |
| :---: | :--- | :--- | :--- |
| **1. 边界尺寸测试** | 极小板（`2×8cm`）、大尺寸核心板、紧贴板边 0~1 格放置接插件 | `BoardSpec` 自洽校验生效；越界 100% 拦截；合法板边件正确贴边 | 越界漏检率 `0%`；板边件朝向换算准确率 `100%` |
| **2. 高密度测试** | `30×40` 孔、`40~50` 器件、`80~100` 网络模拟综合板 | 触发布局-布线反馈闭环，在超时预算内返回最优解或诚实 `partial` | 记录 `cpu_model / ram_gb / success_rate / p50 / p95`，无内存泄漏或死循环 |
| **3. 物理冲突测试** | 故意构造引脚与跳线共孔、焊点挂 5 根线、24AWG 跳线穿 DIP 座下方、弯脚先堵未插孔 | 四层 DRC 100% 捕获 `hole_overload`、`solder_joint_overload`、`jumper_flush_conflict`、`sequence_conflict` | 冲突检出率 `100%`，`software_solderable` 全为 `false` |
| **4. 绝缘跨线测试** | 小板正面绝缘跳线双层交叉、背面 OK 线跨越裸锡与 3 层叠线超限用例 | 合法受控交叉（≤2 层）通过并正确扣分；超叠层或裸线交叉直接报错 | 裸线异网交叉零放行；绝缘叠层上限严格生效 |
| **5. NetTie 双模式测试** | 分别对 `AGND/DGND` 测 `single_pad_bridge`（合法单点 + 异处误短）与 `zero_ohm_resistor`（正常 + 铜箔误短） | `conductive_graph` 与 `component_terminal_graph` 准确区分合法桥接与短路 | 合法 NetTie 100% 通过；两类模式下额外异处相触 100% 判 `short` |
| **6. DRC 连锡分级测试** | 含 DIP 相邻 VCC/GND 引脚、布线引入平行拖锡、以及真实异网接触的混合板 | 真实接触报 `error`；布线引入报 `warning`+扣分；DIP 天然相邻进 `info` 并自动生成万用表 `must_not_short` 必测项 | `error / warning / info` 分级 100% 符合规范，无误报淹没 |
| **7. 随机稳定性测试** | 随机种子生成 `50` 组 10~30 器件合法网表批量跑 CLI 回归 | 无未捕获异常/崩溃，全部输出合法 Schema 与确定性 DRC 结论 | 崩溃率 `0%`；所有 `success` 方案经独立拓扑校验器二次复核 `100%` 一致 |
| **8. 故障注入测试** | 模拟求解超时、运行中 `cancel_job`、损坏 JSON、`v2.0→v2.2` 迁移失败与并发版本冲突 | 正确返回 `timeout / cancelled / 409`，不损坏原工程，迁移失败原子回滚并保留 `.snapshots/` 备份 | 工程文件零损坏；回滚恢复后哈希与原文件 `100%` 一致 |
| **9. 1:1 打印校准测试** | 不同 PDF 阅读器/打印机以“100% 实际大小”输出 T2/T3 纸模，实物叠放洞洞板并用游标卡尺测 50mm 标尺与 10 个孔间隔（11 个孔中心，首末孔中心距 = 25.40mm） | 纸模 11 个孔中心与实物洞洞板对应孔位对齐，10 个孔间隔累积误差在打印公差内 | 首末孔中心距 25.40mm 实测误差 `≤ ±0.3mm`（且缩放警告、镜像角标、1 脚标记清晰可见） |
| **10. 真实样机实焊测试** | 选取 **T2（运放滤波）** 与 **T3（STM32+外设）**，严格按 `SolderingGuide` 在真实淘宝洞洞板手工焊接并通电测试 | 全部器件可顺利插装、无堵孔/顶歪/镜像焊反，万用表通断检查通过、上电功能正常，回写 `prototype_verified = true` | 至少完成 **2 块真实洞洞板**实焊验证并记录烙铁/焊锡/耗时实测报告 |

---

## 七、渐进式实施里程碑

1. **V1.0（核心物理闭环 + 实物焊板验收线）**
   - 落地 **v2.2** 全部 Pydantic 核心 Schema、`schema_version` 迁移器与本地单文件工程存储；
   - 实现 `geometry_kernel` 唯一坐标变换基核、`PartDefinition` 与 `FootprintDef` 解耦基础库；
   - 实现标准网表（KiCad `.net` / 立创导出标准网表 / CSV·JSON）导入与 Headless CLI（支持 `--confirm-verified` 回归）；
   - 实现 7 层物理网格求解器（4 类连线、布局-布线反馈闭环、三态结果）+ 四层硬门控 DRC（双图拓扑同构 + 可配置 `ScoringConfig`）；
   - 实现无歧义正/镜像背 SVG 渲染、带 50mm/25.40mm 校准标尺的 1:1 纸模、依赖 DAG 两段式留脚焊接指南与万用表检查表；
   - **通过第 6 章核心基准与专项自动化测试，并完成 T2/T3 两块真实洞洞板按图实焊验证（`prototype_verified = true`）**。
2. **V1.1（交互式工作台与淘宝模块自由）**
   - 上线 React 2.54mm 交互画布（正/镜像背切换、网络高亮、拖拽旋转图钉锁定局部重算、多方案对比面板）；
   - 上线淘宝模块参数化封装生成器与本地逻辑器件/封装库管理；
   - 上线焊台助手模式（分步高亮、勾选进度保存、过期指南哈希拦截）。
3. **V1.2（AI 语义协同与安全开放生态）**
   - 接入统一大模型网关（只读 AI 约束草案建议、按需有界 Agent 精修闭环、实验性 `≤15` 器件 VLM 原理图识图）；
   - 正式发布安全加固后的 MCP Server（stdio / Streamable HTTP）、OpenAPI REST 与完整 `SolveJob` 异步调度。
4. **V2.0（高级物理与专业仿真扩展）**
   - 启用 `preconnected_groups` 支持条形板与面包板联排孔板；探索架高排母模块下方 3D 分层摆放；独立规划专业 `si_analyzer`（回路面积、回流阻抗、寄生 RLC 与适用频段建模）。
