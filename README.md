# Git 仓库接入体检

输入一个公开 GitHub 仓库首页链接，在浏览器中查看接入就绪度评分、README/依赖/启动检查、Windows 专用脚本、硬编码路径和疑似敏感信息风险。**只做静态启发式分析，不运行仓库代码，不构成安全审计。**

## 运行

需要 Python 3.9+，仅使用标准库，无需安装依赖。

```bash
python app.py
```

浏览器打开 <http://127.0.0.1:8000>，输入例如 `https://github.com/octocat/Hello-World`，点击“开始体检”。可选设置环境变量 `GITHUB_TOKEN` 提升 GitHub API 限额（不要将 token 写入仓库）。服务仅监听本机。停止用 Ctrl+C。

测试：

```bash
python -m unittest discover -s tests -v
```

也可直接调用 `POST http://127.0.0.1:8000/api/analyze`，JSON 请求体 `{"url":"https://github.com/octocat/Hello-World"}`。报告包含 `repository`、`commit`、`score`、`grade`、`checks`、`deductions`、`findings`、`finding_counts` 和 `stats`；失败时返回 `error`。

## 评分口径

从 100 分开始：缺根目录 README 扣 20，缺根目录依赖清单扣 15，缺常见启动入口扣 15，发现 Windows 脚本扣 8，硬编码路径每处扣 5（最多 15），密钥线索每处扣 15（最多 45），`.env` 入库扣 20；最小 0 分。80 分及以上“就绪”，60–79 分“需改进”，否则“高风险”。风险仅显示类型、文件、行号，**不会返回匹配到的凭证值**。如果发现真实密钥，应在源项目吊销并轮换，而不只是删除文件。

README 与依赖检查以根目录为准；启动入口覆盖常见根目录脚本、Dockerfile/Makefile/compose 与 `package.json` 的 `start/dev/serve` 命令。Windows 文件按扩展名识别。路径匹配覆盖盘符路径和 `/Users/`、`/home/`、`/opt/`、`/etc/`、`/var/`、`/tmp/`、`/usr/local/` 等常见绝对路径前缀；密钥规则覆盖 `sk-`、`AKID`、Bearer、私钥头部等。结果会有误报、漏报（例如自定义启动命令、其他格式的密钥），不能用“未发现”证明安全。

## 安全与范围

- 只接受 `https://github.com/{owner}/{repo}`，向固定 GitHub API 和 codeload 域名请求；禁止 HTTP 重定向；下载最多 20 MiB，网络请求超时 15 秒。
- 按 commit SHA 下载归档；不克隆、不执行脚本、不解包到磁盘、不保存报告。最多遍历 5000 个归档成员；普通文件最多扫描 1000 个，单文件不超过 512 KiB、总计不超过 12 MiB；超大成员立即停止。略过二进制、符号链接和 `.git`、`node_modules`、`vendor`、`dist`、`build`、虚拟环境等目录。
- 触及扫描上限时报告 `stats.partial=true` 并在界面警示；此时分数可能偏高。已排除的目录和未覆盖的凭证格式同样可能造成漏报。GitHub 限流/网络错误/归档异常会显示错误，不伪造报告。

## 更新跟踪方案（设计，尚未实现）

1. **发现更新**：定期查询 GitHub 仓库默认分支最新 commit SHA；也可接收 GitHub push webhook（验证签名）以降低延迟。若 SHA 与报告记录的 SHA 一致则无需更新。展示报告时始终标注仓库地址、默认分支和实际扫描的 commit SHA 及扫描时间，避免混淆“最新”与“已扫描”。当前版本记录 SHA，不存储历史报告。
2. **避免全量重算**：按 `仓库 + commit SHA` 缓存报告；新 commit 用 GitHub compare/tree API 获取变更路径，仅重新扫描变化的文件；保留未变文件的规则匹配结果，再汇总全局评分。若改了规则版本、分支切换、比较结果被截断或超过 API 限额，则回退到完整扫描。缓存键也包含规则版本。
3. **失败与限流**：指数退避并遵守 GitHub API `Retry-After` / rate-limit 头；显示上一份成功报告的 SHA、时间和“过期/未更新”标识，绝不把旧报告冒充新报告。无法拿到安全的差量或完整快照时保持旧报告并告知用户稍后重试。

架构与分步实现见 [DESIGN.md](DESIGN.md)，AI 使用与验证记录见 [AI_USAGE.md](AI_USAGE.md)。
