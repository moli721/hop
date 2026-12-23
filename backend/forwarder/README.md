# Hop 转发模块

Hop 里管转发的部分：链路、代理节点、订阅、网页终端，以及 Telegram 里的转发管理，用 Go 写成。它不单独使用：主程序启动时把它带起来，登录、机器列表、网页和对外地址都归主程序，它只在一个本机套接字上接主程序转来的请求。

| 目录 | 内容 |
| --- | --- |
| `cmd/forwarder` | 主程序启动的这个服务 |
| `cmd/agent` | 装到转发机器上的小程序：看谁在连接、读代理节点的访问记录、测到下一跳的延迟 |
| `internal/service` | 链路、代理节点、订阅的主要逻辑 |
| `internal/store` | 读写主程序的数据库 `hop.sqlite3` |
| `internal/api` | 页面、机器和 Telegram 小程序用到的接口 |

数据表由主程序建，定义在 [schema.sql](../server/hop/forwarding/schema.sql)，这里不建表也不改表。

```bash
go test ./...
go build -o hop-forwarder ./cmd/forwarder
```

单独运行时要给齐四个参数。数据库得是主程序建好的；标准输入一关闭，它就退出：

```bash
./hop-forwarder --socket /tmp/hop-forwarder.sock --db ../server/data/hop.sqlite3 --data /tmp/hop-forwarder --public-url http://localhost:8000
```

基于 [kukumi1/fluxlite](https://github.com/kukumi1/fluxlite) v0.32.1（Apache-2.0）修改。Hop 把它并进了主程序，去掉了它自己的账号和网页，并改了代理节点的额度、清零流量和订阅（一个节点可以放进多个订阅）。

Based on [kukumi1/fluxlite](https://github.com/kukumi1/fluxlite) v0.32.1 (Apache-2.0). Hop has made it a part of its server, without accounts and web pages of its own, and changed how proxy node quotas, usage resets and subscriptions work.
