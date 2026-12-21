# 部署、双域名隔离与备份恢复指南

## 1. Docker Compose 部署

Hop 的镜像是 `ghcr.io/moli721/hop`（`linux/amd64` 与 `linux/arm64`），以非 root（`10001:10001`）运行：

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
cat > .env <<'ENV'
PULSE_PUBLIC_URL=https://hop.example.com
# 前后台用两个域名时再加这一行，公开域名访问 /admin 会返回 404
# PULSE_ADMIN_URL=https://hop-admin.example.com
ENV
docker compose pull
docker compose up -d
```

常用运维操作：
- **查看首次启动的管理员密码**：`docker logs pulse-observatory 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'`
- **升级**：`docker compose pull && docker compose up -d`（数据在 `pulse-data` 文件夹里，不会丢）。
- **重置管理员密码**：`docker exec -it pulse-observatory docker-entrypoint.sh reset-password`
- **查看状态**：`docker ps --filter name=pulse-observatory`

---

## 2. 在线热备与恢复

在管理后台 **「系统与账号 → 告警与备份 → 数据备份与配置导出」** 中：
- 默认开启每 24 小时自动无锁快照（采用 SQLite `VACUUM INTO` MVCC 一致性快照，不中断 1 秒级实时心跳写入；若启用了内置转发子内核，自动成对热备双数据库）；
- 可随时一键下载 `.sqlite3.gz` 压缩热备或脱敏 `.json` 配置包。
