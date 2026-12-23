# 域名与反向代理

面板只监听服务器本机的 `127.0.0.1:18080`。要从外面访问，需要一个域名，再用 Caddy、Nginx、1Panel 或宝塔把域名转到这个端口。

开始之前，先把域名解析到这台服务器，并确认 `.env` 里的 `HOP_PUBLIC_URL` 就是这个网址。改过 `.env` 要执行一次 `docker compose up -d`。

## 用 Caddy

Caddy 会自动申请证书，配置最短。在 `Caddyfile` 里加上：

```text
hop.example.com {
    reverse_proxy 127.0.0.1:18080 {
        flush_interval -1
        header_up X-Real-IP {remote_host}
    }
}
```

重新加载 Caddy 就可以打开网址了。

域名在 Cloudflare 开了代理（小橙云）的话，把 `{remote_host}` 换成 `{header.CF-Connecting-IP}`，登录记录里才是真实的来访地址。

## 用 Nginx、1Panel 或宝塔

先建一个网站，绑定域名并申请好证书，再把下面两段放进网站的配置里。用面板自带的「反向代理」功能时，目标地址填 `http://127.0.0.1:18080`，然后检查生成的配置里有没有下面这些行。

```nginx
location / {
    proxy_pass http://127.0.0.1:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $http_connection;
    proxy_read_timeout 3600s;
}

location ~ ^/(api/nodes/stream|api/admin/stream|api/admin/forwarding/events)$ {
    proxy_pass http://127.0.0.1:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 3600s;
}
```

第一段里的 `Upgrade` 和 `Connection` 两行管网页终端，少了终端连不上。第二段关掉了三个实时接口的缓冲，少了页面上的数字会隔很久才跳一次。

## 检查

1. 打开 `https://你的网址`，能看到监控页。
2. 打开 `https://你的网址/admin`，能登录。

如果登录时提示「请通过管理台地址操作后台」，说明浏览器里的网址和 `HOP_PUBLIC_URL` 不一样。改成一致，再执行 `docker compose up -d`。

## 后台用另一个域名

默认前台和后台是同一个网址，后台在 `/admin`。想分开的话，在 `.env` 里加一行：

```bash
HOP_ADMIN_URL=https://hop-admin.example.com
```

把这个域名也转到 `127.0.0.1:18080`，执行 `docker compose up -d`，以后从 `https://hop-admin.example.com/admin` 登录。

这样设置后，前台不再显示后台入口，后台也只接受从新网址来的操作。但在公开的网址后面加 `/admin`，仍然能打开登录页。要完全挡住，在公开域名的配置里再加一段：

```nginx
location ~ ^/(admin|admin\.js|admin\.css|api/admin)(/|$) {
    return 404;
}
```

它要放在前面两段 `location` 之前。用 Caddy 的话，可以参考仓库里的 [Caddyfile.split](https://github.com/moli721/hop/blob/main/deploy/Caddyfile.split)。
