---
name: software-architecture-review
description: >-
  PerfPilot 项目软件架构审查规范。在评估代码改动影响、检查模块依赖边界、审计假实现/降级实现或评审新阶段（如阶段 6）设计方案时使用。
---

# PerfPilot 软件架构审查规范（`software-architecture-review`）

本规范用于保护 PerfPilot 的核心架构完整性，防止引入跨层耦合、“建字段不写逻辑”的缩水实现以及违反 `AGENTS.md` 铁律的改动。

## 1. 架构依赖红线审查

审查任何 PR 或改动时，逐项核对以下依赖方向：
1. **单向依赖链**：`models` ← `geometry_kernel` ← `library / ingestion / benchmarks` ← `drc` ← `solver` ← `export` ← `cli`。
2. **几何唯一性检查**：搜索 `pitch_mm`、`edge_margin_mm`、`cols - 1` 等关键字，确认 `solver/`、`drc/`、`export/` 中没有私自重写的坐标、旋转、镜像或 2D 碰撞公式；所有 2D 几何计算均须归口 `geometry_kernel.py`。
3. **DRC 独立性检查**：`drc/` 严禁导入 `solver/`，确保裁判与选手彻底分离。

## 2. “防偷工减料”专项审计清单

对照 `docs/AUDIT_REPORT.md` 的历史经验，重点检查：
1. **占位符扫描**：确认无新增 `TODO`、`FIXME`、`NotImplementedError` 或空 `pass` 逻辑。
2. **字段“空转”检查**：凡是 `models/` 中新增或已定义的约束/规则字段（如 `isolation_rules`、`grounding_rules`、`max_length_grids`、`solder_joints`、`clearance_keepout_mm`、`solder_access_zones`），必须核查在 `drc/` 与 `solver/` 中是否有真实读取与判定逻辑。
3. **算法与文档一致性检查**：确认实现与 `docs/DESIGN.md`（v2.2.0）及 `AGENTS.md` 描述一致，不将简化启发式或单遍贪心伪装为完整优化闭环。
4. **超时与性能检查**：求解器内层循环必须响应 `timeout_sec` 硬中断，避免实际耗时大幅超出预算。

## 3. 修改前影响评估模板

在提出任何修改已有代码（尤其是阶段 1～5 已完成模块）的方案前，必须先向用户输出：
1. **修改原因**：解决什么具体问题或缺陷。
2. **涉及文件与符号**：精确到文件路径与函数/类名称。
3. **影响范围**：是否影响 `schema_version="2.2.0"`、DRC 判定、导出格式、CLI 接口或未提交工作区改动。
4. **验证计划**：修改后需运行的 `pytest` 用例与预期结果。

## 4. 禁止事项

- 禁止在未获用户确认前擅自重构已完成且测试通过的阶段 1～5 业务代码。
- 禁止为了适配文档或 Skill 而反向删改已有业务功能。
- 发现工作区存在未提交改动时，须先检查 `git diff`，严禁直接 `checkout` / `reset` 覆盖。
