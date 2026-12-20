# 参与 CartScope 开发

先读 [目录导航](docs/structure.md)，再按 [README](README.md) 在 Windows x64 上准备 Python 3.12 和 Node.js 22。首次运行 start.cmd 会创建虚拟环境、准备 Vue 并加载本地配置。也可以按下面的方式单独准备测试环境。

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
npm ci --ignore-scripts --no-audit
if (-not (Test-Path config.ini)) { Copy-Item config.example.ini config.ini }
.venv/Scripts/python.exe -m pytest -q tests
```

- 默认下载或复用 UCI 交易数据并在临时库执行回归。测试范围与模型开关见 [验证指南](docs/verification.md)。
- 调整 Agent 时说明对规划、工具、报告和证据的影响。调整界面时核对首页资源与报告展示。
- 提交前检查变更清单。配置只提交脱敏模板。排除密钥、个人数据、模型缓存、未获再分发许可的数据和含原始请求的日志。
- 说明改动目的、复现步骤和测试结果。界面改动可附脱敏截图。
