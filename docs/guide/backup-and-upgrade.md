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

## 要备份哪些文件

都在 `hop/pulse-data` 文件夹里：

| 文件 | 内容 |
| --- | --- |
| `forwarder/master.key` | 解开机器登录信息和节点密钥用的主密钥 |
| `pulse.sqlite3` | 机器、监控历史、流量记录、后台设置 |
| `forwarder/fluxlite.db` | 转发链路、代理节点、订阅 |

`master.key` 不会变，但也不会出现在下面的自动备份里。装好面板后就把它复制到别的地方存一份：

```bash
scp root@服务器IP:/root/hop/pulse-data/forwarder/master.key ./hop-master.key
```

路径按你实际安装的位置改。没有它，就算有 `fluxlite.db`，也读不出机器的登录信息。

## 自动备份

后台「系统设置」→「数据备份」。默认每 24 小时备份一次，保留最近 7 份，存在服务器的 `pulse-data/backups` 里，两个数据库都会备份。

![数据备份的设置和备份列表](/screenshots/hop-backup.webp)

这些备份和面板在同一台服务器上，服务器坏了会一起丢，所以要定期存一份到别处。

点「下载备份」下载到的只有 `pulse.sqlite3`，不包括转发、节点和订阅。要完整的，直接把服务器上的 `pulse-data/backups` 复制走。

## 恢复

自动备份的文件名里带有时间。`pulse-backup-` 开头的是 `pulse.sqlite3`，`pulse-forwarder-backup-` 开头的是 `fluxlite.db`，恢复时用同一个时间的两份。

```bash
cd hop
docker compose down
cp -r pulse-data pulse-data-old

rm -f pulse-data/pulse.sqlite3-wal pulse-data/pulse.sqlite3-shm
rm -f pulse-data/forwarder/fluxlite.db-wal pulse-data/forwarder/fluxlite.db-shm
gunzip -c 主数据库备份.sqlite3.gz > pulse-data/pulse.sqlite3
gunzip -c 转发数据库备份.sqlite3.gz > pulse-data/forwarder/fluxlite.db

docker compose up -d
```

换到新服务器上恢复，还要把存好的 `master.key` 放回 `pulse-data/forwarder/master.key`，并把域名解析到新服务器。域名不变，机器就会自己连过来，不用重新接入。

确认一切正常之后，再删掉 `pulse-data-old`。

## 停用面板

```bash
cd hop
docker compose down
```

机器上的 Agent、转发和节点会继续运行。要清掉它们，先在后台删除链路、节点和机器，并按提示到 VPS 上运行卸载命令，最后再停掉面板。
