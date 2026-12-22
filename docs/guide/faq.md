# 常见问题

## 打不开网址

面板只监听服务器本机，直接用 `服务器IP:18080` 打不开是正常的。配好[域名与反向代理](./reverse-proxy)再访问。

已经配了还是打不开，先在服务器上看面板有没有启动：

```bash
curl -I http://127.0.0.1:18080/healthz
docker logs --tail 50 pulse-observatory
```

日志里出现 `must be an HTTPS origin`，说明 `.env` 里的网址不对。它要以 `https://` 开头，后面不能带路径。

## 登录提示「请通过管理台地址操作后台」

浏览器里的网址和设置的不一样。用 `PULSE_PUBLIC_URL` 里写的那个网址打开；单独设了 `PULSE_ADMIN_URL`，就用那一个。

## 忘了密码

```bash
docker exec -it pulse-observatory docker-entrypoint.sh reset-password
```

## 登录提示尝试次数过多

5 分钟内输错 10 次会暂时锁住，按提示等一会儿再试。

## 页面上的数字隔很久才动一下

反向代理把实时数据攒起来了。按[域名与反向代理](./reverse-proxy)里 Nginx 的第二段设置，关掉缓冲。

数字本来就是每 3 秒更新一次，可以在「系统设置」→「机器上报间隔」里改。

## 机器接入后一直没有出现

1. 命令只能用一次，15 分钟内有效。重新生成一条再试。
2. 在机器上运行 `curl -I https://你的网址/healthz`，看它能不能连上面板。
3. 看 Agent 的运行情况：

```bash
systemctl status pulse-agent
journalctl -u pulse-agent -n 50
```

## 机器在线，但看不到延迟

新机器默认不检测延迟，去[延迟检测](./latency)里勾选机器和省份。

## 左边没有「转发与节点」这一组菜单

`.env` 里可能写了 `PULSE_ENABLE_FORWARDER=false`。删掉这一行，执行 `docker compose up -d`。

## 创建代理节点失败

最常见的原因是机器上没有装 sing-box，见[代理节点与订阅](./proxy-nodes)。

## 转发建好了，但连不上

1. 点链路上的「验证」，看断在哪一步。
2. 确认机器和商家的防火墙放行了入口端口。
3. NAT 机器要检查端口范围，是不是商家分给你的那一段。

## 可以在 Windows 或 macOS 的机器上装 Agent 吗

不可以，只支持 Linux。

## 面板关了，转发还能用吗

能。转发和节点运行在你的机器上，不经过面板。但面板关着的时候，不会统计流量，也不会在额度用完时自动停用。
