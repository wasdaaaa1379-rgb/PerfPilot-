---
name: python-automated-testing
description: >-
  PerfPilot 项目 Python 自动化测试规范。在编写、运行、排查 PerfPilot 的 pytest 单元测试、DRC 回归测试、求解器基准测试或 CLI 测试时使用。
---

# PerfPilot Python 自动化测试规范（`python-automated-testing`）

本规范基于 PerfPilot 当前 `tests/` 目录结构（10 个测试文件）与 `docs/DESIGN.md` 第六章测试矩阵制定。

## 1. 测试环境与运行命令

1. 工作目录：`PerfPilot/`。
2. 全量回归命令：
   ```powershell
   uv run pytest -v
   ```
3. 定向快速验证（开发阶段定位问题时使用）：
   - 几何内核与模型：`uv run pytest tests/test_geometry_kernel.py tests/test_models.py -v`
   - 元件库与导入：`uv run pytest tests/test_library.py tests/test_ingestion.py -v`
   - DRC 门控与盲区回归：`uv run pytest tests/test_drc.py -v`
   - 导出与存储迁移：`uv run pytest tests/test_export.py tests/test_storage.py -v`
   - CLI 与基准：`uv run pytest tests/test_cli.py tests/test_benchmarks.py tests/test_solver.py -v`
4. **交付前必须跑通全量 `uv run pytest -v`**，并如实报告通过/失败数量与耗时，禁止跳过或放宽断言来凑通过。

## 2. 现有测试模块覆盖范围

| 测试文件 | 覆盖对象 | 核心验证点 |
| :--- | :--- | :--- |
| `test_geometry_kernel.py` | `geometry_kernel.py` | 孔位/毫米互转、旋转、翻书镜像、线段/矩形相交、叠线扫描、模块边界守卫 |
| `test_models.py` | `perfpilot/models/` | Schema `2.2.0` 不变量校验、换脚合法性、RFC 8785 规范化哈希 |
| `test_library.py` | `perfpilot/library/` | 淘宝板型预设、逻辑器件与纯物理封装解耦 |
| `test_ingestion.py` | `perfpilot/ingestion.py` | JSON/CSV/KiCad `.net` 解析、NC/悬空网区分、核对门禁 |
| `test_benchmarks.py` | `perfpilot/benchmarks.py` | T1~T5 基准电路构造与参数完整性 |
| `test_drc.py` | `perfpilot/drc/` | 四层 DRC、NetTie 双图隔离、平行连锡/弯脚跨孔/3层叠线防复发、`keepout`/`solder_access` |
| `test_solver.py` | `perfpilot/solver/` | T1~T4 求解连通与可焊性、T5 冲突硬拦截、`partial/failed` 诚实返回 |
| `test_export.py` | `perfpilot/export/` | 1:1 SVG 标尺与镜像、DAG 两段留脚、物理引脚标注、`blocked_invalid` 拦截、沙箱导出 |
| `test_storage.py` | `perfpilot/storage.py` | 原子写盘、乐观锁冲突、`.snapshots/` 回滚、`2.0.0→2.2.0` 迁移与失败回滚 |
| `test_cli.py` | `perfpilot/cli.py` | Typer CLI 全流程子进程调用（含 Windows `PYTHONIOENCODING=utf-8` 兼容） |

## 3. 新增与修改测试准则

1. **禁止“假测试”**：不得 mock 掉 DRC 裁判或放宽 `software_solderable` 断言；所有求解器测试必须经真实 `evaluate_candidate` 复核。
2. **故障与盲区必须有回归用例**：每修复一个物理 DRC 漏检或几何边界 Bug，必须在 `test_drc.py` 或 `test_geometry_kernel.py` 中补充防复发最小复现用例。
3. **Windows 兼容性**：涉及 `subprocess.run` 调用 CLI 的测试，必须显式设置 `env={**os.environ, "PYTHONIOENCODING": "utf-8"}` 与 `encoding="utf-8"`，避免 Windows GBK 管道解码失败。
4. **临时文件隔离**：所有文件写盘测试必须使用 pytest `tmp_path` fixture，禁止污染仓库工作区或 `tmp_before/`。
