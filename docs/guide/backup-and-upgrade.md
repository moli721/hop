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

## 从 1.x 升级到 2.0

2.0 把容器、数据文件、环境变量和机器上的服务都换成了 Hop 自己的名字，所以这一次不能只拉镜像，要用脚本升级。数据和设置都会保留，动手之前脚本会先备份。

先在面板所在的服务器上，用 root 运行（最后一项是放 `docker-compose.yml` 的文件夹）：

```bash
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/deploy/upgrade-from-v1.sh
bash upgrade-from-v1.sh /root/hop
```

面板恢复之后，再到其他每台机器上各运行一次，不用带文件夹：

```bash
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/deploy/upgrade-from-v1.sh
bash upgrade-from-v1.sh
```

升级时那台机器的转发和代理会断开几秒。只装了监控的机器可以不跑，Agent 照常上报。

升级后有三处要留意：

- 后台要重新登录一次，浏览器里记住的显示偏好会恢复默认。
- 用 AI 工具连过面板的，工具名从 `pulse_` 开头变成了 `hop_` 开头，重新连接一次即可。
- 自己接收告警并校验签名的，请求头从 `X-Pulse-Signature` 变成了 `X-Hop-Signature`。

脚本只支持用 systemd 的系统。Alpine 机器请先卸载，再在后台重新接入。

## 要备份哪些文件

都在 `hop/hop-data` 文件夹里：

| 文件 | 内容 |
| --- | --- |
| `forwarder/master.key` | 解开机器登录信息和节点密钥用的主密钥 |
| `hop.sqlite3` | 机器、监控历史、流量记录、后台设置 |
| `forwarder/forwarder.db` | 转发链路、代理节点、订阅 |

`master.key` 不会变，但也不会出现在下面的自动备份里。装好面板后就把它复制到别的地方存一份：

```bash
scp root@服务器IP:/root/hop/hop-data/forwarder/master.key ./hop-master.key
```

路径按你实际安装的位置改。没有它，就算有 `forwarder.db`，也读不出机器的登录信息。

## 自动备份

后台「系统设置」→「数据备份」。默认每 24 小时备份一次，保留最近 7 份，存在服务器的 `hop-data/backups` 里，两个数据库都会备份。

![数据备份的设置和备份列表](/screenshots/hop-backup.webp)

这些备份和面板在同一台服务器上，服务器坏了会一起丢，所以要定期存一份到别处。

点「下载备份」下载到的只有 `hop.sqlite3`，不包括转发、节点和订阅。要完整的，直接把服务器上的 `hop-data/backups` 复制走。

## 恢复

自动备份的文件名里带有时间。`hop-backup-` 开头的是 `hop.sqlite3`，`hop-forwarder-backup-` 开头的是 `forwarder.db`，恢复时用同一个时间的两份。

```bash
cd hop
docker compose down
cp -r hop-data hop-data-old

rm -f hop-data/hop.sqlite3-wal hop-data/hop.sqlite3-shm
rm -f hop-data/forwarder/forwarder.db-wal hop-data/forwarder/forwarder.db-shm
gunzip -c 主数据库备份.sqlite3.gz > hop-data/hop.sqlite3
gunzip -c 转发数据库备份.sqlite3.gz > hop-data/forwarder/forwarder.db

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
