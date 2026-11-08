# BlueMap 配置要点

部署时同步以下三处配置。完整默认值见运行时生成的
`server/config/bluemap/` 目录，这里只记录**必须改**的部分。

## 1. core.conf

```hocon
# 必须设为 true，否则 BlueMap 拒绝启动：
# 它要下载 Mojang 官方的资源文件来渲染方块模型。
# 设为 true 即表示你已接受 Mojang EULA。
accept-download: true

# 渲染线程数。小机器压到 1，避免跟 MC 主线程抢 CPU。
# 官方默认是 -1（= 核心数-1），i5-1235U 上会明显掉 TPS。
render-thread-count: 1
```

> **Java 版本坑**：BlueMap 5.12 起（含 `5.12-mc1.20-6-forge`）编译目标是
> **Java 21**（class file 65）。本服运行在 Java 17（class file 61），装了会直接
> 启动崩溃：
>
> ```
> UnsupportedClassVersionError: de/bluecolored/bluemap/forge/ForgeMod
>   has been compiled by a more recent version of the Java Runtime
>   (class file version 65.0)
> ```
>
> **最后一个兼容 Java 17 的是 5.3**，也就是本包使用的版本。不要升级。

## 2. webserver.conf

```hocon
webroot: "bluemap/web"
port: 8100        # 默认值，反代指向这个端口
```

## 3. webapp.conf

```hocon
enabled: true
use-cookies: true
enable-free-flight: true    # 3D 视角自由飞行，BlueMap 的核心卖点
default-to-flat-view: false # false = 默认进 3D 透视视图
```

## 反代

和原来的 squaremap 一样，子域名指向 `127.0.0.1:8100`。BlueMap 自带的
webserver 不是必需的 —— 也可以用 Apache/Nginx 直接托管 `bluemap/web/`
目录，这时把 `webserver.conf` 的 `enabled` 关掉即可。

## 常用命令

| 命令 | 作用 |
|---|---|
| `/bluemap` | 状态总览（各图进度、剩余时间、渲染线程数） |
| `/bluemap start` / `stop` | 启停渲染线程 |
| `/bluemap update [map]` | 手动触发更新 |
| `/bluemap map` | 列出所有地图 |
| `/bluemap freeze` / `unfreeze` | 冻结地图（冻结后不再自动更新） |
| `/bluemap purge <map>` | ⚠️ 清空该地图并重渲染 |
| `/bluemap reload` | 重读配置 |
| `/bluemap tasks` | 查看任务队列 |
| `/bluemap troubleshoot` | 自检 |

## 为什么从 squaremap 换过来

squaremap 1.2.0 的 `PlayerEvent.Clone` 监听器会打断玩家重生：
它对新克隆的玩家实体用 `orElseThrow` 取 `SquaremapPlayerCapability`，
而新实体没有这个 capability，抛出的 `IllegalStateException` 从
`ServerPlayer.restoreFrom()` 冒出来，导致 `PlayerList.respawn()` 中断，
表现就是**在服务器上点重生没反应，但本地单人正常**。

上游 issue：[#201](https://github.com/jpenilla/squaremap/issues/201) /
[#507](https://github.com/jpenilla/squaremap/issues/507) /
[#284](https://github.com/jpenilla/squaremap/issues/284)，
维护者已明确不修 Forge 1.20.1 分支。BlueMap 只监听
`PlayerLoggedIn/Out` 和 `RegisterCommands`，不碰 Clone 与 capability。
