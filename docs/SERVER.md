# 服务端部署参考

本文说明 CreateNookLite 线上服的结构、真实 IP 透传方案，以及踩过的坑。

> **脱敏说明**：文中域名、端口、IP 均为占位符，实际值以你自建环境为准。
>
> | 占位符 | 含义 |
> |---|---|
> | `frp.example.com` | frps 服务器地址 |
> | `example.com` | 你的泛域名 |
> | `panel.example.com` | 面板域名 |
> | `<ssh-port>` | SSH 对外端口 |
> | `<mc-port>` | 游戏端口（默认 25565） |
>
> 仓库里不放真实配置。部署时用 `server/templates/` 下的模板替换占位符。

---

## 一、整体拓扑

```
                    ┌──────────────── 公网 ────────────────┐
   玩家 (IPv4/IPv6) ─►│ frp.example.com                      │
                    │  :<mc-port>   MC (TCP+UDP)           │
                    │  :<ssh-port>  SSH                    │
                    │  :443         nginx → *.example.com  │
                    └──────────────┬───────────────────────┘
                                   │ frps (公网机器)
                                   │  kcp + tls
                    ┌──────────────▼───────────────────────┐
                    │ frpc  (游戏服务器)                    │
                    │  ssh     → 127.0.0.1:<mm-ssh>        │
                    │  mc-tcp  → 127.0.0.1:<mm-mc> (+PROXY v1)
                    │  mc-udp  → 127.0.0.1:<mc-port>       │
                    │  map     → 127.0.0.1:<map-port> (http)
                    │  panel   → 127.0.0.1:<panel-port> (http)
                    └──────────────┬───────────────────────┘
                                   │
              ┌────────────────────┼──────────────────────┐
              │                    │                      │
    go-mmproxy :<mm-ssh>  go-mmproxy :<mm-mc>      其他监听
      │ (剥 PROXY 头)          │ (剥 PROXY 头)
      ▼                        ▼
   sshd :<ssh-internal>    MC :<mc-port>
                           (由 MCDR 拉起, 双栈)
```

### 对外入口

| 用途 | 地址 | 说明 |
|---|---|---|
| 游戏 | `frp.example.com:<mc-port>` | TCP + UDP 同端口 |
| 网页地图 | `https://map.example.com` | squaremap，走 443 + 泛域名证书 |
| 管理面板 | `https://panel.example.com` | MCDR WebUI |
| 服务器面板 | `https://<mcs-panel>:<mcs-port>` | MCSManager |

---

## 二、进程与端口

| 组件 | 监听 | 管理方式 |
|---|---|---|
| MC (Forge 1.20.1) | `*:<mc-port>` 双栈 | MCSManager 实例 |
| RCON | `*:<rcon-port>` | 同上 |
| squaremap 内置 Web | `*:<map-port>` | MC mod，无需单独管理 |
| MCDR WebUI | `127.0.0.1:<panel-port>` | MCDR 插件内嵌服务器 |
| go-mmproxy (MC) | `127.0.0.1:<mm-mc>` | `go-mmproxy-mc.service` |
| go-mmproxy (SSH) | `0.0.0.0:<mm-ssh>` | `go-mmproxy.service` |
| frpc | — | Docker 或 systemd |

启动顺序：MCSManager → `start.sh` → MCDR → Forge。

---

## 三、真实 IP 透传（重点）

服务端要拿到玩家真实 IP，链路是 **frp 加头 → go-mmproxy 剥头并改写源地址 → MC**。

### 3.1 为什么不用 mod

试过两个 Forge 1.20.1 的 PROXY protocol mod，都不可用：

| mod | 问题 |
|---|---|
| `ng_proxy_support` | 能解析出真实 IP，但登录崩溃（`NoSuchElementException: HAProxyMessageDecoder`）。自带 netty 4.1.97，与 MC 的 4.1.82 混用 |
| `ProperProxyProtocol` | `DecoderException: Index 10 out of bounds for length 1`，同样处理不了分包 |

根因相同：它们把数据转交给 netty 的 `HAProxyMessageDecoder`，
但没处理好「头解析完、后续 MC 数据另起一段」的情况。

现在方案**完全不碰 MC 端**，零 mod 依赖。

### 3.2 frp 侧

```toml
[[proxies]]
name = "mc-tcp"
type = "tcp"
localIP = "127.0.0.1"
localPort = <mm-mc>                        # 指向 go-mmproxy
remotePort = <mc-port>
transport.proxyProtocolVersion = "v1"       # 必须是 v1，见下方说明
```

> **为什么用 v1 不用 v2**
> v2 是二进制头，frp 会把头和 MC 握手包拆成两个 TCP 段发送，
> 解码器容易在分包边界上错位。v1 是纯文本行（`PROXY TCP4 ...\r\n`），
> 天然免疫这个问题。

### 3.3 go-mmproxy 侧

模板见 [`server/templates/go-mmproxy-mc.service`](../server/templates/go-mmproxy-mc.service)。

**三个关键点：**

1. **必须同时给 `-4` 和 `-6`。**
   玩家可能走 IPv6 连到 frps，此时 frp 发的是 `PROXY TCP6` 头，
   go-mmproxy 会走 `-6` 分支。不配 `-6` 时默认值是 `[::1]:443`，
   表现为 `connect: connection timed out`，客户端显示「连接中断」。

2. **路由规则是 `from 127.0.0.1/8`，不是 `from all`。**
   go-mmproxy 剥头后会 bind 真实客户端 IP 作为源地址去连 `127.0.0.1:<mc-port>`，
   **回包**源地址是 `127.0.0.1`，匹配这条规则后查 table 101 的
   `local default dev lo`，才能正确投递。

   ⚠️ 写成 `from all lookup 101` 会**把整机网络搞挂**：优先级 1001 排在
   main 表（32766）之前，等于告诉内核「所有目标地址都是本机」，
   新建连接全部失败。

3. **使用独立 table + 独立优先级**，与 SSH 那个实例完全隔离，
   停掉任一个都不影响另一个。

### 3.4 MC 侧

`config.yml` 的 `start_command` 里**不能有** `-Djava.net.preferIPv4Stack=true`，
否则只监听 `0.0.0.0`（仅 IPv4），IPv6 玩家接不进来。

正确状态：

```bash
$ ss -tln | grep <mc-port>
LISTEN 0  4096  *:<mc-port>  *:*        # 双栈
```

### 3.5 验证

```bash
# 1) 路由就绪
ip rule show | grep 101
ip -6 rule show | grep 101
ip route show table 101          # local default dev lo scope host

# 2) 代理参数（应含 -6）
ps -eo args | grep "go-mmproxy -l 127.0.0.1:<mm-mc>" | grep -v grep

# 3) 真实玩家进服后看日志
grep "logged in with entity id" server/logs/latest.log | tail -1
# 期望看到真实公网 IP，而不是 127.0.0.1
```

---

## 四、网页地图（squaremap）

### 4.1 基本配置

模板见 [`server/templates/squaremap-config.yml`](../server/templates/squaremap-config.yml)。
当前关键项：

```yaml
settings:
    language-file: lang-zh-cn.yml
    web-address: https://map.example.com
    internal-webserver:
        bind: 0.0.0.0
        port: <map-port>
    image-quality:
        compress-images:
            enabled: true
            value: 0.8
    render-progress-logging:
        interval-seconds: 10          # 默认 1，会刷屏
world-settings:
    default:
        map:
            max-render-threads: 1     # 小服够用，别跟 MC 抢 CPU
            zoom:
                maximum: 4            # 默认 3
            background-render:
                max-chunks-per-interval: 256   # 默认 1024
                interval-seconds: 30           # 默认 15
                max-render-threads: 1          # 默认 -1(自动)
```

调整思路：MC 用 `taskset` 绑核后，渲染线程压低到 1，让出 CPU 给主线程。

### 4.2 渲染行为（容易误解）

- **启动时不会自动扫描已有区块。** `background-render` 只处理玩家
  实际加载到的区块，不会去读 `world/region/*.mca`。
- 想让历史地图出来必须手动跑一次 `squaremap fullrender`。
- `fullrender` 是**幂等**的，重复执行只补新区块，不会重画。

### 4.3 命令速查

| 命令 | 作用 |
|---|---|
| `/squaremap fullrender [world]` | 全量渲染（幂等，可定期跑） |
| `/squaremap radiusrender <world> <radius> [center]` | 按半径渲染 |
| `/squaremap pauserender [world]` | 暂停当前渲染 |
| `/squaremap cancelrender [world]` | 取消当前渲染 |
| `/squaremap reload` | 重读配置并重写 `settings.json` |
| `/squaremap resetmap <world>` | ⚠️ 清空该世界瓦片后重渲染 |
| `/squaremap confirm` | 危险命令二次确认（30 秒内） |
| `/squaremap progresslogging [toggle\|rate <s>]` | 进度日志开关/频率 |
| `/squaremap show` / `hide` `[player]` | 玩家是否出现在地图上 |

### 4.4 头像源

默认是 `https://mc-heads.net/avatar/{uuid}/16`，但 **mc-heads 对部分机房 IP
返回 Cloudflare 403**，头像全部裂开。

改用 `mineskin.eu`：

```yaml
player-tracker:
    nameplate:
        heads-url: https://mineskin.eu/helm/{uuid}/16
```

> 为什么不用 minotar：minotar 按**用户名**解析会返回默认 Steve 皮肤
> （与按 UUID 查的结果 md5 不同），会导致同一个玩家在不同位置显示
> 不同头像。mineskin 的 name / uuid 两种查法结果一致。

改完执行 `squaremap reload` 让 `settings.json` 重写。

---

## 五、frp 与子域名

### 5.1 vhost 类型为什么用 http 不用 https

如果 `frps.toml` 只配了 `vhostHTTPPort` 而**没有 `vhostHTTPSPort`**，
那么 `type = "https"` 的代理注册会直接失败（`new proxy error`）。

正确做法是用 `type = "http"` + `subdomain`，SSL 由公网机器上的 nginx
用泛域名证书卸载，再反代到 frps 的 vhost 端口：

```toml
[[proxies]]
name = "map"
type = "http"
localIP = "127.0.0.1"
localPort = <map-port>
subdomain = "map"            # → map.example.com
```

### 5.2 端口范围

`frps.toml` 的 `allowPorts` 会限制可绑定端口，新增 tcp 代理时
`remotePort` 必须落在配置的范围内。

---

## 六、插件

### 6.1 已装的 MCDR 插件

| 插件 | 说明 | 是否改过 |
|---|---|---|
| MCDR WebUI | 网页面板 | ✅ 改了头像源 |
| `player_ip_logger` | 记录玩家 IP | ✅ 修了 IPv6 截断 |
| `LocationMarker` | 位置标记 | — |
| `MinecraftDataAPI` | 数据 API 依赖 | — |
| 备份插件 | PrimeBackup 等 | — |

### 6.2 对 WebUI 的改动

**只改了一处**：`guguwebui/static/assets/PlayerChat.js`

```diff
- https://mc-heads.net/avatar/${t||s}/64
+ https://mineskin.eu/helm/${t||s}/64.png
- https://mc-heads.net/avatar/${d||a}/40
+ https://mineskin.eu/helm/${d||a}/40.png
```

原因同 4.4：mc-heads 对部分 IP 返 403。

> ⚠️ 这类插件的 `__copyFile()` 通常每次启动都会用 `.mcdr` 内的文件
> **覆盖** `config/<plugin>/..._static/` 缓存目录，所以必须改包内的
> `.mcdr`，只改磁盘上的缓存文件会被还原。

**关于 IPv6 显示**：WebUI 本身支持 IPv6，会从 `player_ip_logger`
合并完整 IP 列表。但主 IP 取的是列表第一项（内网优先），
所以面板可能显示内网地址。完整 IPv6 在玩家的 IP 列表里能看到。

### 6.3 对 player_ip_logger 的改动

原插件有两个问题：

```python
# 问题 1: 按冒号切分，IPv6 必然被砍成 "[2001"
return player_name, player_ip.split(":")[0]

# 问题 2: 正则转义写成双反斜杠，这条解析路径实际匹配不到正常日志
pattern = rf'...\\[/(.*?)\\]...'
```

修复为：

```python
def strip_port(addr):
    if addr.startswith("["):          # [v6]:port
        return addr[1:addr.find("]")]
    if addr.count(":") == 1:          # v4:port
        return addr.rsplit(":", 1)[0]
    return addr                        # 无端口的纯 v6

pattern = rf'({regex})\\*\[/(.*?)\]...'
```

实测覆盖 IPv4/IPv6 的登录、断线、Disconnecting 三种日志格式。

### 6.4 补丁源文件

两个插件的改动后完整源文件存放在
[`server/patches/`](../server/patches/README.md)，可直接用于重建：

| 文件 | 对应插件内路径 |
|---|---|
| `guguweb-PlayerChat.js` | `guguwebui/static/assets/PlayerChat.js` |
| `player_ip_logger.py` | `player_ip_logger/player_ip_logger.py` |

重建要点（详见该目录的 README）：

- **不要用 `zip -r` 压目录**，会丢掉根目录的 `mcdreforged.plugin.json`，
  导致 MCDR 报「包含非法的文件结构」。正确做法是复制原包、只替换目标文件。
- 改包内的 `.mcdr`，不要只改 `config/<plugin>/` 下的缓存，
  插件启动时会被覆盖。
- 改完用 `!!MCDR plugin reload <id>` 重载，重载后确认端口真的在监听。

> `player_ip_logger.py` 注释里的示例 IP 已替换为 RFC 5737 / RFC 3849
> 文档专用地址，功能代码无差异。

---

## 七、踩坑记录

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 1 | 地图网页空白，零瓦片 | 启动时不扫历史区块 | `squaremap fullrender` |
| 2 | 地图头像全裂 | mc-heads 对本机 403 | 换 mineskin |
| 3 | 同一玩家两处头像不同 | minotar 按用户名解析返回 Steve | 换 mineskin |
| 4 | 装 PROXY mod 后登录崩溃 | 自带 netty 版本冲突 / 分包缺陷 | 卸掉，改用 go-mmproxy |
| 5 | 改完 mod 仍崩溃 | 进程未重启，旧 mod 还在内存 | 重启 MC |
| 6 | 玩家「连接中断」 | 走 IPv6，go-mmproxy 无 `-6` 目标 | 加 `-6 [::1]:<mc-port>` |
| 7 | 同上 | MC 带 `preferIPv4Stack`，只监听 IPv4 | 去掉该 JVM 参数 |
| 8 | ⚠️ SSH 全断 | 误用 `from all lookup 101` | 回退为 `from 127.0.0.1/8` |
| 9 | IP 记录成 `[2001` | `split(":")[0]` + 正则双反斜杠 | 修 `strip_port` 和正则 |

### 关于 #8 的教训

`ip rule add from all lookup 101 priority 1001` + table 内
`local 0.0.0.0/0 dev lo` 的组合，优先级高于 main 表，等于宣告
「任何包的目标都是本机」，导致所有新建连接失败。

**已建立的 SSH 会话不会立刻断**（不需要重新路由查找），所以当时
还能操作，但要立刻回滚：

```bash
sudo ip rule del from all lookup 101 priority 1001
sudo ip route flush table 101
```

---

## 八、常用排查命令

```bash
# MC 启动完成了吗
grep -m1 "Done (" server/logs/latest.log

# 谁在线（走 RCON）
# rcon-cli -H 127.0.0.1 -p <rcon-port> -a <password> list

# 真实 IP 是否透传成功
grep "logged in with entity id" server/logs/latest.log | tail -3

# go-mmproxy 处理详情
sudo journalctl -u go-mmproxy-mc -f

# frpc 代理状态
docker logs --since 5m frpc 2>&1 | grep -E "mc-tcp|map|panel"

# 路由/表状态
ip rule show; ip route show table 101
ip -6 rule show; ip -6 route show table 101

# 地图入口
curl -o /dev/null -w "%{http_code}\n" https://map.example.com/
```
