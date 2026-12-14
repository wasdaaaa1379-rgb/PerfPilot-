---
name: python-engineering-standards
description: >-
  PerfPilot 项目 Python 工程编码规范。在编写、评审或调试 PerfPilot 的 Python 3.11+ 代码（Pydantic v2 模型、NumPy 矢量加速、NetworkX 图校验、Typer CLI 与类型注解）时使用。
---

# PerfPilot Python 工程规范（`python-engineering-standards`）

本规范针对 PerfPilot 技术栈（Python 3.11+、`uv`、`pydantic>=2`、`numpy`、`networkx`、`typer`）定制，所有新增或修改的 Python 代码均须遵循。

## 1. 环境与包管理

1. 始终使用 `uv run ...` 执行 Python 脚本、CLI 与测试，禁止直接依赖全局 Python 环境。
2. `pyproject.toml` 中 `requires-python = ">=3.11"`、`package = false`、`pythonpath = ["."]`；不要新增未在 `pyproject.toml` 声明的第三方运行时依赖。
3. 所有文件与子进程 I/O 在 Windows 下必须显式指定 `encoding="utf-8"`（子进程测试须注意 `PYTHONIOENCODING=utf-8`）。

## 2. 类型注解与 Pydantic v2 契约

1. 全部模块顶部启用 `from __future__ import annotations`，所有公共函数与方法必须标注完整参数类型与返回值类型。
2. 数据契约统一继承 `perfpilot/models/common.py` 的 `PerfModel`（默认 `ConfigDict(extra="forbid")`），禁止静默吞掉未知字段（迁移保留的 `_unmapped_legacy_fields` 除外）。
3. 不可变值对象（如 `GridPoint`、`GridRect`、`PointMM`、`RectMM`）保持 `frozen=True`。
4. 边界不变量必须通过 `@model_validator(mode="after")` 在模型层收口，并与 `docs/DESIGN.md` §4.11 对齐。
5. 枚举与受限字符串优先使用 `Literal[...]` 或 `Enum`，禁止裸字符串魔法值四处散落。

## 3. 模块边界与计算规范

1. **禁止循环/反向依赖**：
   - `models/` 不得依赖 `drc/`、`solver/`、`export/`；
   - `geometry_kernel.py` 仅依赖 `models/` 与标准库/`numpy`，不得反向依赖 `drc/` 或 `solver/`；
   - `solver/` 可调用 `geometry_kernel.py` 与 `drc/` 评估，但 `drc/` 绝对不能依赖 `solver/`。
2. **热路径与 NumPy 使用**：
   - 批量矩形碰撞、栅格掩码、正交边阻挡等密集数值操作统一放在 `geometry_kernel.py` 中以 `numpy` 向量化实现，避免在求解器内层循环手写重复的 Python 几何公式。
3. **异常与错误契约**：
   - 定义语义明确的领域异常（如 `VerificationGateError`、`RevisionConflictError`、`MigrationError`、`ExportPathError`、`ExportBlockedError`），禁止裸 `except Exception: pass` 吞掉错误。
4. **原子写入与路径安全**：
   - 文件持久化与导出必须复用原子写入模式（临时文件写完后 `os.replace`）并做路径沙箱校验，防止半写损坏或路径穿越。

## 4. 代码质量与注释规范

1. 保持现有注释与 docstring 完整，新增公共类与函数须附简洁 docstring。
2. 修改现有代码前**必须先向用户说明原因和影响**；严禁为了套用通用模板而擅自重构已稳定的阶段 1～5 代码。
3. 严禁引入 `TODO` / `FIXME` / `NotImplementedError` 占位符充当已完成功能。
