<div align="center">

<img src="docs/images/cartscope.svg" width="86" alt="CartScope">

# CartScope

**面向电商运营的 AI 数据分析助手**

订单与退款 · 商品表现 · 客户留存 · 复购预测

[快速开始](#快速开始)　｜　[下载电商数据](#下载电商数据)　｜　[工作原理](#工作原理)　｜　[文档](docs/README.md)　｜　[MIT](LICENSE)

</div>

![CartScope 经营概览，展示月度销售趋势、市场排名和未完整月份](docs/images/retail-dashboard.png)

## 从订单明细到经营报告

CartScope 在本机读取店铺导出的 CSV 和 Excel。你可以先看整店的销售走势，再按商品、市场或客户追问。报告保留筛选条件、数据版本和计算依据，方便回头核对。

| 你关心的事 | 在工作台里能做什么 |
| --- | --- |
| 销售额变化 | 对比两个时期，分开看销售总额变化和取消订单的影响 |
| 商品表现 | 按销量或销售额排名，检查单个商品对整体变化的影响 |
| 客户留存 | 按首次购买月份分组，查看后续购买情况和可观察的时间范围 |
| 复购预测 | 对比模型和特征方案，检查召回率、精确率与触达成本 |
| 多表分析 | 关联订单和退款明细，派生字段，复用上轮处理好的表格 |

<details>
<summary><strong>查看分析报告界面</strong>　图表、明细、核验与 SQL</summary>

![CartScope 分析报告与计算依据入口](docs/images/retail-report.png)

</details>

页面截图使用 UCI Online Retail II 公开数据，在本地规则模式下生成。经营报表按英镑统计。使用其他币种或不同退款口径时，请先看[订单字段与金额口径](docs/retail.md)。

## 快速开始

准备 Windows x64、Python 3.12 和 Node.js 22 或 24（含 npm）。在 GitHub 点击 **Code → Download ZIP**，解压后双击 **`start.cmd`**。首次启动会安装依赖、生成缺失的配置文件并打开[本地工作台](http://127.0.0.1:8765)。

- **使用自己的表格**　进入「分析对话」，拖入 CSV 或 Excel。在「运行分析」旁添加支持工具调用的 OpenAI 兼容 API，或[连接本机模型](docs/configuration.md)。
- **使用经营概览**　在「数据管理」上传符合字段要求的交易明细，检查预览后发布。没有现成订单时，可以下载下方的公开数据。

<details>
<summary>手动安装与启动</summary>

在项目根目录打开 PowerShell。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd ci --omit=dev --ignore-scripts
if (!(Test-Path config.ini)) { Copy-Item config.example.ini config.ini }
.\.venv\Scripts\python.exe run.py --open-browser
```

[requirements.txt](requirements.txt) 给出直接依赖的版本范围，自动启动使用 [requirements.lock](requirements.lock) 中的固定版本。按 Ctrl + C 停止服务。

</details>

## 下载电商数据

[Online Retail II](https://archive.ics.uci.edu/dataset/502/online+retail+ii) 收录了英国一家零售商在 2009 至 2011 年间的 **1,067,371 行交易明细**。原始数据单独下载，源码包不含订单。

完成安装后，在项目根目录打开 PowerShell。只下载 [UCI 官方 ZIP](https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip) 时执行第一条命令。需要在工作台查看报表时，再执行第二条。

```powershell
.\.venv\Scripts\python.exe -m src.backend.uci --download-only .datapilot\uci
.\.venv\Scripts\python.exe -m src.backend.uci --archive .datapilot\uci\uci502.zip --publish
```

第二条命令会写入当前配置的数据库，核对通过后在工作台发布该版本。刷新页面，选择 **UCI Online Retail II**。只想先看经营概览时无需模型密钥。[下载与导入源码](src/backend/uci.py)

## 工作原理

```mermaid
flowchart LR
    A[订单和业务问题] --> B[识别字段与统计口径]
    B --> C[Agent 规划]
    C --> D[SQL 查询]
    C --> E[表格与 Python 计算]
    C --> F[特征工程与模型对比]
    D --> G[核对结果]
    E --> G
    F --> G
    G -->|需要修正且预算充足| C
    G --> H[图表和分析报告]
```

**分析过程可以回看。** 模型根据当前问题和工具返回值决定下一步。遇到 SQL 错误或参数不匹配，执行器会把错误信息交回模型。分析受轮次和时间预算约束。

**每轮分析由你发起。** 报告交付后停止。你可以回到同一会话，沿用已有条件继续分析，也可以换一份表重新开始。

**数据去向由配置决定。** 默认使用本机 SQLite。调用远程模型时，问题、字段、筛选条件和汇总摘要等会发送给服务商。Python 计算需要单独授权。请先检查数据范围。

## 开发与文档

| 模块 | 技术与入口 |
| --- | --- |
| 工作台 | [Vue 前端](src/frontend/) · [FastAPI 接口](src/backend/api.py) |
| Agent | [执行控制](src/backend/agents/harness.py) · [上下文管理](src/backend/agents/context.py) · [LangGraph 断点](src/backend/agents/checkpoint.py) |
| 数据处理 | [Pandas 表格变换](src/backend/datasets/) · [SQL 分析](src/backend/analysis/) |
| 机器学习 | [训练与回测](src/backend/ml/) · [特征与模型选择](src/backend/modeling/) |
| 报告 | [证据核验与图表设计](src/backend/reports/) |

[阅读文档](docs/README.md) · [查看项目结构](docs/structure.md) · [运行测试](docs/verification.md) · [参与开发](CONTRIBUTING.md)

## 许可与署名

代码使用 [MIT](LICENSE)。截图数据来自 Chen, D. (2012). [Online Retail II](https://doi.org/10.24432/C5CG6D). UCI Machine Learning Repository，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。截图展示清洗和汇总后的结果。[全链路测试与数据说明](docs/verification.md)
