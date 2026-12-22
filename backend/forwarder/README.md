# Hop 转发服务

管理端口转发、代理节点、订阅和网页终端，用 Go 写成，和面板装在同一个容器里。页面源码在 [frontend/forwarding](../../frontend/forwarding)，构建后放进 `internal/webui/dist` 一起编译。

| 目录 | 内容 |
| --- | --- |
| `cmd/forwarder` | 服务本身 |
| `cmd/agent` | 装到转发机器上的小程序，实时上报流量并执行改动 |
| `internal/service` | 链路、节点、订阅的主要逻辑 |
| `internal/store` | 数据库和升级 |
| `internal/api` | 页面和面板调用的接口 |

```bash
(cd ../../frontend/forwarding && npm ci && npm run build)
go test ./...
go build ./cmd/forwarder
```

基于 [kukumi1/fluxlite](https://github.com/kukumi1/fluxlite) v0.32.1（Apache-2.0）修改。Hop 改了名字、网页，以及代理节点的额度、清零流量和订阅（一个节点可以放进多个订阅）。

Based on [kukumi1/fluxlite](https://github.com/kukumi1/fluxlite) v0.32.1 (Apache-2.0). Hop has changed its name, its web pages, and how proxy node quotas, usage resets and subscriptions work.
