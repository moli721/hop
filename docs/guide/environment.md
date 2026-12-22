# 环境变量

写在 `docker-compose.yml` 旁边的 `.env` 文件里，一行一个，例如：

```bash
PULSE_PUBLIC_URL=https://hop.example.com
PULSE_HOST_BIND=127.0.0.1:18080
```

改完执行 `docker compose up -d` 生效。

## 可以直接写进 .env 的

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `PULSE_PUBLIC_URL` | `http://127.0.0.1:18080` | 面板的网址。必须是 `https://`，只有本机地址可以用 `http://` |
| `PULSE_ADMIN_URL` | 空 | 后台单独用一个网址时填，见[域名与反向代理](./reverse-proxy) |
| `PULSE_ENABLE_FORWARDER` | `true` | 填 `false` 就只保留监控，没有转发、节点和终端 |
| `PULSE_HOST_BIND` | `127.0.0.1:18080` | 面板在服务器上监听的地址和端口。18080 被占用时改这里，反向代理也要跟着改 |

## 需要另外加到 docker-compose.yml 的

下面这些只写在 `.env` 里不起作用，要加到 `docker-compose.yml` 的 `environment` 下面。一般用不到。

| 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `PULSE_ADMIN_USER` | `admin` | 第一次启动时创建的管理员账号 |
| `PULSE_ADMIN_PASSWORD` | 随机生成 | 第一次启动时的管理员密码，8 到 128 位 |
| `PULSE_DB` | `/data/pulse.sqlite3` | 主数据库在容器里的位置 |
| `PULSE_FORWARDER_DATA_DIR` | `/data/forwarder` | 转发数据和主密钥在容器里的位置 |

账号和密码只在第一次启动时有用。之后要改，去后台的「个人中心」。

例如：

```yaml
    environment:
      PULSE_PUBLIC_URL: "${PULSE_PUBLIC_URL:-http://127.0.0.1:18080}"
      PULSE_ADMIN_USER: "myname"
```

## 命令

在服务器上用 `docker exec -it pulse-observatory docker-entrypoint.sh 命令` 运行：

| 命令 | 作用 |
| --- | --- |
| `reset-password` | 重置管理员密码，可以加 `--password '新密码'` 和 `--username 账号` |
| `upgrade-agents` | 让所有在线机器把 Agent 升级到最新版 |
