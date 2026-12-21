# 用真实订单验证 CartScope

[测试代码](../tests/test_e2e.py) · [本地规则模式实测结果](../tests/results/online-retail-ii.json)

本测试只使用 Chen, D. (2012). [Online Retail II](https://doi.org/10.24432/C5CG6D). UCI Machine Learning Repository，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。仓库仅提供测试脚本和汇总结果。下载的文件缓存在 `.cache/uci-check/`，不随仓库发布。

## 本地验证

按[安装说明](../README.md#快速开始)准备环境后，在项目根目录执行以下命令。以下示例使用 `start.cmd` 创建的虚拟环境。若已激活其他环境，请将解释器路径替换为 `python`。首次运行需要联网，后续复用已校验的 ZIP。全量导入需要数分钟，请预留临时磁盘空间。

```powershell
.\.venv\Scripts\python.exe -m pip install -r tests/requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q tests/test_e2e.py
```

测试读取配置模板，使用 pytest 临时目录和独立 SQLite 库。它从原始工作簿开始，完成清洗、核对和发布。随后通过 FastAPI 创建会话、提交分析任务，调用实际 worker，读取汇总与核验依据，保存报告并从列表回读。

## 检查哪些结果

提问为“英国2011年11月净销售额环比”。问题只给出市场、时间和口径。预期金额仅用于测试断言，不提供给分析模块。选择两个完整月份，避免将未结束的十二月与十一月直接比较。

- 原始记录 1,067,371 行，核对日期范围、重复记录、隔离行和金额。
- 10 月 £877,438.19，11 月 £1,282,805.78。差额 £405,367.59，按基期计算约 46.20%。
- 检查报告已核验、查询与事实依据非空，保存的视图指向本次分析。

默认运行使用本地规则解析，不调用外部模型。它验证交易分析和报告链路，不衡量模型自主规划、提示词质量、机器学习或浏览器渲染。

## 可选的模型复测

已配置模板指定的 DEEPSEEK_API_KEY 时，可设置 `$env:CARTSCOPE_LIVE = "1"` 后运行同一条 pytest 命令。该模式会将问题、分析上下文与汇总信息发给服务商并产生费用。测试结束后执行 `Remove-Item Env:CARTSCOPE_LIVE`。模型复测不会覆盖本地基准。只有显式设置 `CARTSCOPE_RECORD=1` 并通过本地断言，才会更新结果文件。
