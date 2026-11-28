# AI 使用与人工验证记录

- 工具：本项目使用 AI 编码助手（pi）协助拆分需求、设计数据流、编写 Python 后端、原生 Web 页面、测试与说明文档；未调用外部 AI 评分 API。评分是可解释的确定性规则。
- 验证：先检查了题目要求，单独提交设计文档；随后执行 `python -m py_compile app.py scanner.py github_source.py`、`python -m unittest discover -s tests -v`（9 项通过），并用公开仓库 `octocat/Hello-World` 实际获取 SHA、下载归档并生成报告。测试用本地模拟归档和 HTTP API 检验 URL 拦截、元数据校验、密钥不回显、评分与扫描限额。
- **AI 答错但被发现**：初版异常处理写了 `self.log_error("分析失败", exc_info=True)`，但 `BaseHTTPRequestHandler.log_error` 不支持 `exc_info` 参数，原始异常处理时会再抛 `TypeError`，导致无法正确返回错误响应。对照 Python 方法签名检查后改为 `logging.exception("分析失败")`，再保留统一 502 错误返回。
- 仍需注意：规则扫描会有误报/漏报；使用者应人工审查高风险项，在真实接入前运行项目自身测试和专门的安全扫描工具。
