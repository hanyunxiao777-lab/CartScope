# CartScope 文档

[安装与启动](../README.md#快速开始) · [下载公开交易数据](../README.md#下载电商数据)

## 使用工作台

| 我想做什么 | 从这里开始 |
| --- | --- |
| 导入店铺订单，弄清净销售额怎么计算 | [订单分析指南](retail.md) |
| 接入模型、设置案例检索或找到保存的文件 | [配置与数据保存](configuration.md) |
| 检查一份报告的查询和计算依据 | [核对报告](retail.md#查看和核对报告) |
| 复现仓库里保存的结果 | [UCI 交易数据测试](verification.md) |

## 技术原理

每个主题按设计目的、实现方式、边界与验证、实现入口组织。可以直接跳到需要的章节。

| 文档 | 章节 |
| --- | --- |
| [Agent 策略与实现](reference/agent.md) | [任务规划](reference/agent.md#任务规划) · [提示词设计](reference/agent.md#提示词设计) · [执行控制](reference/agent.md#执行控制) · [上下文管理](reference/agent.md#上下文管理) · [记忆与恢复](reference/agent.md#记忆与恢复) · [工具调用](reference/agent.md#工具调用) · [SQL 自纠错](reference/agent.md#sql-自纠错) · [报告核验](reference/agent.md#报告核验) |
| [机器学习策略与实现](reference/modeling.md) | [任务选择](reference/modeling.md#通用表格建模) · [样本切分](reference/modeling.md#样本切分) · [特征工程](reference/modeling.md#特征工程) · [模型选择](reference/modeling.md#模型选择) · [决策阈值](reference/modeling.md#决策阈值) · [复购回测](reference/modeling.md#复购回测) · [评估指标](reference/modeling.md#怎样读结果) |

## 开发与维护

[项目结构](structure.md) · [后端架构和接口](reference/architecture.md) · [工具字段定义](reference/ml-tool-contracts.json) · [数据库迁移](reference/storage.md) · [参与开发](../CONTRIBUTING.md)
