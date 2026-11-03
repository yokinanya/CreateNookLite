# 部署配置模板

本目录存放线上服配置的**脱敏模板**。仓库是公开的，所以这里不含真实域名、
端口、IP 或密钥，全部用占位符代替。

部署时复制到目标位置并替换占位符即可。

---

## 占位符对照

| 占位符 | 含义 | 示例 |
|---|---|---|
| `__USER__` | frp 用户名 | `myname` |
| `__FRPS_ADDR__` | frps 服务器地址 | `frp.example.com` |
| `__FRPS_PORT__` | frps 控制端口 | `7000` |
| `__TOKEN_PATH__` | token 文件路径（容器内） | `/frp/token` |
| `__SSH_PORT__` | SSH 对外端口 | 选高位端口 |
| `__MM_SSH__` | go-mmproxy 的 SSH 监听端口 | 选未占用端口 |
| `__SSH_INTERNAL__` | 真实 sshd 端口 | — |
| `__MC_PORT__` | 游戏端口 | `25565` |
| `__MM_MC__` | go-mmproxy 的 MC 监听端口 | 选未占用端口 |
| `__MAP_PORT__` | squaremap Web 端口 | 选高位端口 |
| `__PANEL_PORT__` | MCDR WebUI 端口 | 选高位端口 |
| `__DOMAIN__` | 泛域名 | `example.com` |

---

## 文件说明

### `frpc.toml.template`

frp 客户端配置。五个代理：

| 代理 | 类型 | 用途 |
|---|---|---|
| `ssh` | tcp + PROXY v1 | SSH，给 sshd 带真实 IP |
| `mc-tcp` | tcp + PROXY v1 | 游戏 TCP，给 MC 带真实 IP |
| `mc-udp` | udp | 游戏 UDP（query/语音等） |
| `map` | http | 网页地图 |
| `panel` | http | 管理面板 |

两个要点：

1. **PROXY 用 v1 不用 v2**。v2 是二进制头，frp 会把头和 MC 握手包
   拆成两个 TCP 段发送，解码器容易在分包边界上错位。
   v1 是纯文本行，天然免疫。

2. **vhost 用 `type = "http"` 不用 `"https"`**。frps 通常只配了
   `vhostHTTPPort`，没配 `vhostHTTPSPort`，用 https 会注册失败
   （`new proxy error`）。SSL 交给公网机器的 nginx 用泛域名证书卸载。

### `go-mmproxy-mc.service`

systemd 单元，在 frp 和 MC 之间剥 PROXY 头并改写源地址。

**三个关键点**（详见 [docs/SERVER.md](../../docs/SERVER.md) 第三节）：

- `-4` 和 `-6` 必须**同时**给。玩家走 IPv6 时 frp 发 `PROXY TCP6` 头，
  走 `-6` 分支；不配时默认目标是 `[::1]:443`，表现为连接超时。
- 路由规则必须是 `from 127.0.0.1/8`，**不能** `from all`。
  后者会让内核把所有目标地址当本机，直接搞挂整机网络（含 SSH）。
- 用独立 table（101）+ 独立优先级（1001），与 SSH 那个实例隔离。

### `squaremap-config.yml`

网页地图配置。

改了默认值的项：

| 项 | 默认 | 现在 | 原因 |
|---|---|---|---|
| `internal-webserver.port` | 8080 | `__MAP_PORT__` | 避开常见端口占用 |
| `image-quality.compress-images` | false | true / 0.8 | 省磁盘 |
| `map.max-render-threads` | -1 | 1 | 别跟 MC 抢 CPU |
| `map.zoom.maximum` | 3 | 4 | 能拉更大范围 |
| `background-render.max-chunks-per-interval` | 1024 | 256 | 降低后台压力 |
| `background-render.interval-seconds` | 15 | 30 | 同上 |
| `render-progress-logging.interval-seconds` | 1 | 10 | 默认会刷屏 |

**头像源**改成 `mineskin.eu/helm/{uuid}/16`：

- `mc-heads.net` 对部分机房 IP 返回 Cloudflare 403，头像全裂
- `minotar.net` 按**用户名**查会返回默认 Steve 皮肤（与按 UUID 查结果不同），
  导致同一玩家在不同位置显示不同头像
- `mineskin.eu` 的 name / uuid 两种查法结果一致

---

## 关于 MCDR 插件

插件是打包好的 `.mcdr`（zip），建议**改包内文件而不是缓存目录**：
多数插件的启动逻辑会用包内文件覆盖 `config/<plugin>/...` 下的缓存。

改完用 MCDR 命令重载，不必重启服务端：

```
!!MCDR plugin reload <plugin_id>
```

> 重载后记得确认插件真的起来了（比如 WebUI 的端口是否在监听），
> 之前遇到过重载后卸载了但加载失败、表现为端口消失的情况。
