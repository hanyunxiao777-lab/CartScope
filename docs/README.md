# CartScope 使用文档

第一次使用，请先按[首页说明](../README.md)启动工作台。

## 我想用自己的数据

| 需求 | 去哪里看 |
| --- | --- |
| 导入订单、核对销售额和取消金额 | [订单分析指南](retail.md) |
| 添加模型、设置案例库、查找上传文件 | [配置与数据保存](configuration.md) |
| 下载公开的交易明细 | [下载命令](../README.md#下载电商数据) |
| 复现 UCI 交易分析与报告核验 | [测试说明](verification.md) |

## 我想了解代码

先读[源码导航](structure.md)，再根据需要查阅下面的技术参考。长篇设计说明记录的是编写时的实现，接口与默认参数以当前代码为准。

- [Agent 如何规划和纠错](reference/agent.md)
- [特征工程、模型对比和回测](reference/modeling.md) · [工具字段定义](reference/ml-tool-contracts.json)
- [后端架构和接口](reference/architecture.md)
- [SQLite 与外部数据库迁移](reference/storage.md)
