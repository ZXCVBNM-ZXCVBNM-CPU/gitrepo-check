# Git 仓库接入体检

输入一个公开 HTTPS Git 仓库链接（GitHub、GitLab、Gitee 或自建 Git 服务），在浏览器中查看接入就绪度评分、README/依赖/启动检查、Windows 专用脚本、硬编码路径和疑似敏感信息风险。**只做静态启发式分析，不运行仓库代码，不构成安全审计。**

## 运行

需要 Python 3.9+；GitHub 仅用 Python 标准库，**其他 Git 平台还需要安装系统 Git**（支持 `git clone` 的公开 HTTPS 地址）。无需安装 pip 依赖。

```bash
python app.py
```

浏览器打开 <http://127.0.0.1:8000>，输入例如 `https://github.com/octocat/Hello-World` 或 `https://gitlab.com/gitlab-org/gitlab-test.git`，点击“开始体检”。自建服务可填 `https://git.example.org/team/repo.git`（必须有公网域名并使用默认 HTTPS 端口）。可选设置环境变量 `GITHUB_TOKEN` 提升 GitHub API 限额（不要将 token 写入仓库）。服务仅监听本机。停止用 Ctrl+C。

通用 Git 来源默认**不继承系统代理**。只有必须通过受信任的出口代理访问外网时，由管理员显式设置 `REPO_GIT_PROXY=http://proxy.example.org:8080` 再启动服务；代理必须阻止内网访问并自行校验 DNS 解析结果，详见下文。

测试：

```bash
python -m unittest discover -s tests -v
```

也可直接调用 `POST http://127.0.0.1:8000/api/analyze`，JSON 请求体 `{"url":"https://github.com/octocat/Hello-World"}`。报告包含 `repository`、`commit`、`score`、`grade`、`checks`、`deductions`、`findings`、`finding_counts` 和 `stats`；失败时返回 `error`。

## 评分口径

从 100 分开始：缺根目录 README 扣 20，缺根目录依赖清单扣 15，缺常见启动入口扣 15，发现 Windows 脚本扣 8，硬编码路径每处扣 5（最多 15），密钥线索每处扣 15（最多 45），`.env` 入库扣 20；最小 0 分。80 分及以上“就绪”，60–79 分“需改进”，否则“高风险”。风险仅显示类型、文件、行号，**不会返回匹配到的凭证值**。如果发现真实密钥，应在源项目吊销并轮换，而不只是删除文件。

README 与依赖检查以根目录为准；启动入口覆盖常见根目录脚本、Dockerfile/Makefile/compose 与 `package.json` 的 `start/dev/serve` 命令。Windows 文件按扩展名识别。路径匹配覆盖盘符路径和 `/Users/`、`/home/`、`/opt/`、`/etc/`、`/var/`、`/tmp/`、`/usr/local/` 等常见绝对路径前缀；密钥规则覆盖 `sk-`、`AKID`、Bearer、私钥头部等。结果会有误报、漏报（例如自定义启动命令、其他格式的密钥），不能用“未发现”证明安全。

## 安全与范围

- GitHub 仓库首页走固定 GitHub API 和 codeload 域名；禁止重定向；归档下载最多 20 MiB，网络请求超时 15 秒。其他平台只接受无用户凭证、无自定义端口/查询参数的公网域名 HTTPS Git 地址（可带 `.git`）；不支持 SSH、HTTP、私有仓库和需要登录的地址。
- 通用来源先检查全部 DNS 地址是否为公网 IP，并将地址绑定到 Git/libcurl，禁止 HTTP 重定向、其他 Git 协议、交互式凭证和继承用户配置/代理；浅克隆仅保存 Git 对象于自动清理的临时目录，**不 checkout 工作树或运行仓库代码**。克隆进程最大单文件 40 MiB、命令最长 50 秒、全流程预算 85 秒；大型仓库可能被拒绝。
- 最多遍历 5000 个成员/文件；普通文件最多扫描 1000 个，单文件不超过 512 KiB、总计不超过 12 MiB。略过二进制、符号链接、子模块和 `.git`、`node_modules`、`vendor`、`dist`、`build`、虚拟环境等目录。GitHub 超大归档成员会提前停止；通用来源用空占位符保留超限文件名以检查 `.env`/Windows 扩展名。
- **公网 DNS 校验并非完整的 SSRF 沙箱**：可信代理可能重新解析域名；若向不可信用户开放服务，还必须在部署层实施出口防火墙/网络隔离（尤其禁止云元数据服务和内网段）。默认只监听 127.0.0.1。
- 触及扫描上限时报告 `stats.partial=true` 并在界面警示；此时分数可能偏高。已排除的目录和未覆盖的凭证格式同样可能造成漏报。限流/网络错误/归档异常会显示错误，不伪造报告。

## 更新跟踪方案（设计，尚未实现）

1. **发现更新**：GitHub 定期查询默认分支最新 commit SHA，其他 Git 服务用 `git ls-remote --symref` 获取默认分支及 SHA；有 webhook 的平台可验证签名并用于加速。若 SHA 未变则不重新分析。展示仓库地址、实际扫描 SHA 和扫描时间，避免混淆“最新”与“已扫描”。当前版本仅记录 SHA，不存储历史报告。
2. **避免全量重算**：按 `仓库 + commit SHA + 规则版本` 缓存报告；用 GitHub compare/tree API 或本地 Git `diff-tree` 获取变更文件，仅重新扫描变化文件并保留未变文件的规则结果；规则更新、分支切换、差量不可靠时全量重算。
3. **失败与限流**：指数退避，遵守托管平台的 `Retry-After` / rate-limit 头；显示上一份成功报告的 SHA、时间和“过期/未更新”标识，绝不把旧报告冒充新报告。无法拿到安全快照时保持旧报告并告知用户稍后重试。

架构与分步实现见 [DESIGN.md](DESIGN.md)，AI 使用与验证记录见 [AI_USAGE.md](AI_USAGE.md)。
