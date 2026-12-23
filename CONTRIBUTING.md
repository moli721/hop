# 贡献指南（Contributing Guide）

感谢关注并参与 **Hop** 的改进！提交 Pull Request 前请遵守以下工程约定：

## 1. 核心架构约定

- **Python 零第三方运行时依赖**：`backend/server/` 和 `agent/agent.py` 仅使用 Python 3.11+ 标准库与内置 `sqlite3`，严禁引入需要 `pip install` 的运行时依赖，以保证任何极简 Linux / Alpine 机器均可单文件运行。
- **前端零内联样式与严格 CSP**：公开前台与管理后台均开启 `script-src 'self'`，公开前台同时开启 `style-src 'self'`（后台因终端组件需要例外），两边都禁止在 HTML 中编写 `style="..."`、`onclick="..."` 或在 JS 中直接写入 `element.style.*`（几何定位请复用 CSS 类或 Web Animations API）。
- **隐私零容忍**：严禁在源码、注释、占位符或测试文件中写入任何真实生产服务器公网 IP、真实域名、真实 Token 或个人 Chat ID（测试请统一使用 RFC 5737 / RFC 3849 文档测试地址或 `hop.example.com`）。

## 2. 提交前必跑验证

```bash
# Shell 脚本语法校验
sh -n agent/install.sh
sh -n agent/uninstall.sh
sh -n agent/update.sh

# Python 全量单元测试与全流程回归
(cd agent && python3 -m unittest discover -s tests)
(cd backend/server && python3 -m unittest discover -s tests)

# 前端打包构建与无头浏览器 E2E 测试
node frontend/site/build.cjs
node frontend/tests/pages.test.cjs
```
