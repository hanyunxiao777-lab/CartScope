![CartScope 电商数据分析助手](docs/images/cartscope-banner.svg)

# CartScope

[界面预览](#界面预览) · [快速开始](#快速开始) · [下载电商数据](#下载电商数据) · [Agent 架构](#agent-架构) · [文档导航](#文档导航)

CartScope 是一款本地运行的电商数据分析助手。它支持订单对账、销售趋势分析、客户留存分析和复购预测。用户可直接查看经营报表，也可上传多张表格，用自然语言指定分析目标。报告中的指标和图表可追溯到查询或计算结果。

支持调用兼容 **OpenAI Chat Completions** 的 API，也可在表格对话中使用本地部署的 **Qwen** 和 **Gemma** 模型。详见[模型接入](#模型接入)。

## 界面预览

以下截图使用 UCI Online Retail II 的真实交易数据。点击图片可查看大图。

### 经营概览

净销售额、销售总额和取消金额分开显示。结合月度走势和地区排名，可以先判断哪些变化值得细看。

[![经营概览中的销售指标、月度趋势和地区排名](docs/images/retail-dashboard.png)](docs/images/retail-dashboard.png)

### 分析对话

选好数据和模型，输入问题。后续提问可以沿用同一会话的筛选条件。

[![选择数据和模型，输入分析问题](docs/images/retail-chat.png)](docs/images/retail-chat.png)

### Agent 执行过程

展开「执行过程」可查看分析步骤及核验记录。下图为本地规则模式下的销售额对比。

[![英国净销售额环比分析的六步执行记录和核验结果](docs/images/retail-process.png)](docs/images/retail-process.png)

### 销售对比报告

对照基期和本期的净销售额，切换到明细或「核验与 SQL」查看计算依据。

[![两个月的净销售额对比](docs/images/retail-report.png)](docs/images/retail-report.png)

### 客户留存

每行代表同一个月首次下单的客户。沿着一行往右读，可以看到这批客户在后续各月的回购比例。

[![按首购月份分组的客户留存热力图](docs/images/retail-retention.png)](docs/images/retail-retention.png)

## 快速开始

准备 Windows x64、Python 3.12 和 Node.js 22 或 24（含 npm）。默认使用 SQLite，查看经营概览无需模型密钥。

[下载源码 ZIP](https://github.com/hanyunxiao777-lab/CartScope/archive/refs/heads/main.zip) 并解压，或用 Git 获取源码。

```sh
git clone https://github.com/hanyunxiao777-lab/CartScope.git
cd CartScope
```

### 方式一　快速使用

在项目根目录双击 **`start.cmd`**。首次运行会创建虚拟环境、安装依赖并生成配置文件。服务启动后，浏览器自动打开[工作台](http://127.0.0.1:8765)。

脚本使用项目内的 `.venv`。如需导入公开数据集，按[下载电商数据](#下载电商数据)中的第一种方式操作。

### 方式二　终端启动

以下命令都在项目根目录执行。Python 环境可以放在项目之外。

#### 1. 选择 Python 环境

使用本机 Python 3.12，或先激活自己的虚拟环境。确认终端使用的解释器和版本。

```sh
python --version
python -c "import sys; print(sys.executable)"
```

后面的安装、启动和数据下载命令都使用这个环境。重新打开终端后，请先切回同一环境。

#### 2. 安装依赖

```sh
python -m pip install -r requirements.txt
python -m pip check
npm --prefix src/frontend ci --omit=dev --ignore-scripts
```

前两行安装并检查 Python 依赖，最后一行安装 Vue。前端由后端直接提供，无需再开一个终端启动前端服务。

#### 3. 配置服务

首次运行时，将 [config.example.ini](config.example.ini) 复制为同目录下的 `config.ini`。在 CMD 中可以执行下面的命令。已有配置请跳过。

```bat
copy /-Y config.example.ini config.ini
```

| 配置节 | 什么时候需要修改 |
| --- | --- |
| `[app]` | 修改运行模式或数据目录 |
| `[database]` | 默认使用本机 SQLite，接入外部数据库时再调整 |
| `[llm]`、`[local_llm]` | 设置远程 API 或本地模型，也可以启动后在工作台添加模型 |

#### 4. 启动工作台

```sh
python run.py --open-browser
```

浏览器会打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。使用期间保持终端开启，按 `Ctrl+C` 停止服务。

### 开始分析

有订单明细时，在「数据管理」上传文件，核对字段和币种后发布，再打开「经营概览」。普通 CSV 或 XLSX 表格可以直接添加到「分析对话」。

### 模型接入

- **OpenAI 兼容 API**：打开「运行分析」旁的模型菜单，选择「添加或管理 API」，填写服务地址、模型 ID 和 API 密钥。分析任务需要模型支持工具调用。使用远程服务前，请核对本轮授权发送的数据。
- **本地 Qwen 或 Gemma**：先在本机启动提供 OpenAI 兼容接口的推理服务。在 `config.ini` 的 `[local_llm]` 中，将 `base_url` 设为本机服务地址（如 `http://127.0.0.1:8091/v1`），将 `model` 设为服务实际提供的模型 ID。重启 CartScope 后，在表格对话中选择「本机模型」。

本地推理服务需支持流式响应。工具调用协议默认自动选择（`tool_protocol = auto`），具体设置见[模型与存储配置](docs/configuration.md)。

## 下载电商数据

CartScope 提供 [UCI Online Retail II](https://doi.org/10.24432/C5CG6D) 的下载工具。原始数据包含 1,067,371 行交易记录，首次下载和导入需要几分钟。以下两种方式任选一种。如果工作台正在运行，先在原窗口按 `Ctrl+C` 停止服务。

### 方式一　使用 start.cmd 启动的用户

首次运行 `start.cmd` 后，项目目录中会生成 `.venv`。在项目根目录打开终端，直接调用其中的 Python，无需激活环境。

```powershell
.\.venv\Scripts\python.exe -m src.backend.uci --publish
```

看到 `"state": "published"` 后，重新双击 `start.cmd`。

### 方式二　使用终端启动的用户

确认项目根目录已有 `config.ini`。在该目录打开终端，使用安装依赖时的本机 Python 或已激活的虚拟环境。

```sh
python -m src.backend.uci --publish
```

看到 `"state": "published"` 后，运行 `python run.py --open-browser`。

两种方式导入的数据相同。打开工作台后，在顶部选择 **UCI Online Retail II · 2009–2011**，进入「经营概览」即可查看结果。

<details>
<summary>只下载 ZIP，或从本地压缩包导入</summary>

以下命令使用当前终端的 Python。使用 `start.cmd` 时，把开头的 `python` 换成 `.\.venv\Scripts\python.exe`。

仅下载原始文件，不写入数据库。

```sh
python -m src.backend.uci --download-only .datapilot/uci
```

从已下载的 ZIP 导入并核对数据。

```sh
python -m src.backend.uci --archive .datapilot/uci/uci502.zip --publish
```

</details>

默认数据目录为 `.datapilot/uci/`。已有压缩包会先做完整性检查。清洗和对账结果见 [订单分析指南](docs/retail.md)。

## Agent 架构

表格分析由调度 Agent 和四个专业 Agent 协作完成。调度 Agent 拆解用户目标，按数据依赖分派任务。数据准备、统计分析、建模实验和报告生成各有独立的工具集。各角色通过结果编号交接数据，避免重复传递整张表格。

系统按目标核验结果。部分目标未完成时，报告列出已有证据、缺失项和后续建议。若任务失败或中断，可在会话中查看执行记录和恢复方式。

![调度 Agent 在会话上下文和共享工作区的支持下委派任务，建模分支根据验证结果调整实验](docs/images/agent-flow.svg)

| 设计 | 如何工作 |
| --- | --- |
| [上下文管理](docs/reference/agent.md#上下文管理) | 追问时沿当前会话分支读取历史。上下文空间有限，较早的结果先压缩成摘要，需要明细时再按引用读取。 |
| [多 Agent 协作](docs/reference/agent.md#执行控制) | 共享工作区记录结果编号、表格版本和来源。不同角色可以沿用同一份计算结果，交接时只需传递摘要和引用。 |
| [自主实验](docs/reference/modeling.md#特征工程) | 规划器参考验证指标、已测组合和剩余预算，决定调整特征、换模型或停止。没有更好方案时可以保留基线。 |
| [错误处理](docs/reference/agent.md#sql-自纠错) | 可修复的 SQL 错误在预算内可进行改写。权限或安全检查未通过时，执行器直接拒绝该查询。 |

## 文档导航

| 主题 | 文档 |
| --- | --- |
| 如何导入订单，区分销售额、取消金额和净销售额？ | [订单分析指南](docs/retail.md) |
| 如何连接模型，在哪里查看本地文件？ | [模型与存储配置](docs/configuration.md) |
| 报告里的数字是怎么算出来的？ | [查看和核对报告](docs/retail.md#查看和核对报告) |
| Agent 如何规划任务、管理上下文和修正 SQL？ | [Agent 运行原理](docs/reference/agent.md) |
| 复购预测如何选择特征、比较模型和回测？ | [机器学习流程](docs/reference/modeling.md) |
| 一次分析请求经过哪些后端模块？ | [系统架构与接口](docs/reference/architecture.md) |
| 如何用真实订单复现测试结果？ | [测试与复现](docs/verification.md) |

[全部文档](docs/README.md) · [项目结构](docs/structure.md) · [数据库迁移](docs/reference/storage.md)

## 许可证与数据来源

代码使用 [MIT](LICENSE)。截图数据来自 Chen, D. (2012). [Online Retail II](https://doi.org/10.24432/C5CG6D). UCI Machine Learning Repository，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。截图展示清洗和汇总后的结果。[全链路测试与数据说明](docs/verification.md)
