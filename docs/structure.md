# CartScope 目录导航

这是一个从仓库根目录运行的应用。Python 后端使用 src.backend，前端由 FastAPI 提供静态文件。运行入口、数据库位置和 HTTP 路径保持不变。

## 从一次表格请求读起

1. [工作台](../src/frontend/index.html) 发起请求，[API](../src/backend/api.py) 处理会话和任务，[worker](../src/backend/worker.py) 领取任务。
2. [表格工具](../src/backend/tools/table_tools.py) 组织规划和执行。[Harness](../src/backend/agents/harness.py) 管理工具选择，[上下文](../src/backend/agents/context.py) 控制提供给模型的信息。
3. [工作表](../src/backend/datasets/frame_lab.py) 处理数据变换。按问题选择[假设验证](../src/backend/analysis/hypotheses.py)、[受限计算](../src/backend/tools/calculation.py)或[自适应建模](../src/backend/modeling/adaptive.py)。
4. [证据核验](../src/backend/reports/report_evidence.py)和[可视化设计](../src/backend/reports/visual_design.py)支持报告交付。[报告界面](../src/frontend/src/report.js)负责展示。

## 代码边界

| 目录 | 适合放入的内容 |
| --- | --- |
| src/backend/ | API、配置、存储、任务执行、共享工作区、SDK 和命令行入口 |
| src/backend/agents/ | 规划、记忆、上下文、协议、批次调度、实验策略 |
| src/backend/datasets/ | 导入、数据表、会话、变换配方、版本分支 |
| src/backend/tools/ | 工具分发、Python 上下文、原生受限进程与统计函数 |
| src/backend/analysis/ | 聚合、SQL、数据探索、假设、证据与洞察 |
| src/backend/modeling/ | 特征发现、模型比较、误差分析、校准、阈值和复购决策 |
| src/backend/ml/ | 保留已有的离线零售特征快照、训练、预算和命令行接口 |
| src/backend/reports/ | 报告、核验、图表设计、导出 |
| src/frontend/ | index.html、src/ 脚本、styles/ 样式、public/ 静态数据 |
| tests/ | UCI Online Retail II 测试入口和一份汇总结果 |
| docs/ | 当前说明和架构文档。images/ 保存预览，reference/ 保存技术参考 |

## 启动与导入

双击 `start.cmd` 使用项目内的 `.venv`，或在自己的 Python 环境中运行 `python run.py --open-browser`。安装与下载命令见[快速开始](../README.md#快速开始)。

后端内部使用相对导入，外部脚本统一使用 `from src.backend.sdk import CartScope`。命令行入口为 `python -m src.backend.uci` 和 `python -m src.backend.ml`，追加 `--help` 可查看参数。安装 `tests/requirements-dev.txt` 后用 `python -m pytest -q tests` 执行 UCI 全量回归。首次会下载数据，见[测试说明](verification.md)。

配置读取根目录的 `config.ini`，默认工作数据保存在 `.datapilot/`。前端静态资源由 API 从 `src/frontend/` 加载，浏览器仍访问 `/assets/`。Vue 由 npm 安装到 `src/frontend/node_modules/`。历史文档的哈希和行号对应当时的源码。

[运行依赖](../requirements.txt)固定 Python 包版本。[测试依赖](../tests/requirements-dev.txt)在此基础上添加 pytest。
