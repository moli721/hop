# 安装

准备一台 Linux 服务器（`x86_64` 或 `arm64`），装好 Docker 和 Docker Compose。面板不需要装在被监控的机器上，单独放一台也可以。

## 1. 下载配置并启动

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
echo "PULSE_PUBLIC_URL=https://hop.example.com" > .env
docker compose pull
docker compose up -d
```

把 `https://hop.example.com` 换成你准备给面板用的网址，要以 `https://` 开头，后面不带路径。

还没有域名的话，跳过 `echo` 那一行，先装起来看看。这时面板能打开，但不能接入别的机器，因为机器只接受 HTTPS 的面板地址。

## 2. 查看管理员密码

第一次启动会创建管理员 `admin`，密码是随机生成的，写在启动日志里：

```bash
docker logs pulse-observatory 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'
```

## 3. 打开后台

面板只在服务器本机的 18080 端口上等连接，外面直接访问不到。

- **有域名**：按[域名与反向代理](./reverse-proxy)配好，然后打开 `https://你的网址/admin`。
- **没有域名**：在自己电脑上运行下面这条命令，保持窗口不关，再打开 `http://127.0.0.1:18080/admin`。地址要写 `127.0.0.1`，写成 `localhost` 会登录不了。

```bash
ssh -L 18080:127.0.0.1:18080 root@服务器IP
```

登录后点左下角的头像进入「个人中心」，可以修改密码。

## 数据放在哪

所有数据都在 `hop/pulse-data` 文件夹里，升级和重建容器不会丢。

其中 `pulse-data/forwarder/master.key` 用来加密机器的登录信息和节点密钥，丢了就解不开。装好后把它另外存一份，见[备份与升级](./backup-and-upgrade)。

## 忘了密码

```bash
docker exec -it pulse-observatory docker-entrypoint.sh reset-password
```

命令会给出新的随机密码，并让所有已登录的设备退出。想自己指定，在末尾加上 `--password '新密码'`，长度 8 到 128 位。

## 从源码构建

不想用现成的镜像，可以自己构建：

```bash
git clone https://github.com/moli721/hop.git
cd hop
docker compose up -d --build
```

