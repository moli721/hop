# 备份与升级

## 升级面板

```bash
cd hop
docker compose pull
docker compose up -d
```

数据不会丢，机器上正在用的转发和节点也不会断。

升级面板后，如果「机器」页提示 Agent 有新版本，点「⚡ 一键远程升级」，在线的机器会自己更新，不用逐台登录。

每个版本改了什么，见[更新日志](https://github.com/moli721/hop/blob/main/CHANGELOG.md)。

## 从 2.x 升级到 3.0

3.0 把转发并进了面板：一次登录、一份机器清单、一个数据库。升级命令不变，第一次启动时会自动把数据搬好，原来的数据库先存一份到 `hop-data/backups`，文件名里带 `before-3.0`。

升级前确认面板已经是 2.2.0（2.1.0 也可以）。更早的版本会拒绝启动并说明原因，数据不会动。先把 `docker-compose.yml` 里的 `image` 改成 `ghcr.io/moli721/hop:v2.2.0`，启动一次，再改回 `latest` 升级。

升级后有这几处要留意：

- **反向代理**：配置里写过 `/fl/api/events` 的，改成 `/api/admin/forwarding/events`；其他带 `/fl` 的规则可以删掉。见[域名与反向代理](./reverse-proxy)。
- **订阅链接**：地址里有 `/fl/sub/` 的旧链接会失效，把 `/fl` 去掉就行，或者在「客户端订阅」里重新复制。`/sub/` 开头的不受影响。
- **网页终端**：解锁用的就是后台登录密码，原来单独的转发密码不再使用。
- **转发的 Telegram 通知**：改用「告警通知」里填的那个机器人。要在 Telegram 里管理转发，去「系统设置」打开对应的开关。

各台机器上正在运行的转发和节点不会断。

## 要备份哪些文件

都在 `hop/hop-data` 文件夹里：

| 文件 | 内容 |
| --- | --- |
| `forwarder/master.key` | 解开机器登录信息和节点密钥用的主密钥 |
| `hop.sqlite3` | 其他所有数据：机器、监控历史、流量记录、转发链路、代理节点、订阅、后台设置 |

`master.key` 不会变，但也不会出现在下面的自动备份里。装好面板后就把它复制到别的地方存一份：

```bash
scp root@服务器IP:/root/hop/hop-data/forwarder/master.key ./hop-master.key
```

路径按你实际安装的位置改。没有它，就算有数据库，也读不出机器的登录信息。

## 自动备份

后台「系统设置」→「数据备份」。默认每 24 小时备份一次，保留最近 7 份，存在服务器的 `hop-data/backups` 里。

![数据备份的设置和备份列表](/screenshots/hop-backup.webp)

这些备份和面板在同一台服务器上，服务器坏了会一起丢，所以要定期存一份到别处。

点「下载备份」，下载到的就是完整的 `hop.sqlite3`。和 `master.key` 放在一起保存。

## 恢复

自动备份的文件名以 `hop-backup-` 开头，带有备份的时间。选一份恢复：

```bash
cd hop
docker compose down
cp -r hop-data hop-data-old

rm -f hop-data/hop.sqlite3-wal hop-data/hop.sqlite3-shm
gunzip -c 选好的备份.sqlite3.gz > hop-data/hop.sqlite3

docker compose up -d
```

换到新服务器上恢复，还要把存好的 `master.key` 放回 `hop-data/forwarder/master.key`，并把域名解析到新服务器。域名不变，机器就会自己连过来，不用重新接入。

确认一切正常之后，再删掉 `hop-data-old`。

## 停用面板

```bash
cd hop
docker compose down
```

机器上的 Agent、转发和节点会继续运行。要清掉它们，先在后台删除链路、节点和机器，并按提示到 VPS 上运行卸载命令，最后再停掉面板。
