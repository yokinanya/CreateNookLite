# 插件补丁源文件

MCDR 插件是打包好的 `.mcdr`（zip），二进制进 git 没法逐行 diff。
这里存放**改动后的完整源文件**，用于版本追踪和重建。

---

## guguweb-PlayerChat.js

**来源**：`guguweb_v1.11.2.mcdr` → `guguwebui/static/assets/PlayerChat.js`

**改动**：头像源 `mc-heads.net` → `mineskin.eu`

```diff
- https://mc-heads.net/avatar/${t||s}/64
+ https://mineskin.eu/helm/${t||s}/64.png
- https://mc-heads.net/avatar/${d||a}/40
+ https://mineskin.eu/helm/${d||a}/40.png
```

**原因**：`mc-heads.net` 对部分机房 IP 返回 Cloudflare 403，头像全裂。

**为什么不用 minotar**：minotar 按**用户名**查询会返回默认 Steve 皮肤
（与按 UUID 查的结果 md5 不同），会导致同一玩家在聊天头和成员列表
显示成两个不同头像。

---

## player_ip_logger.py

**来源**：`player_ip_logger.mcdr` → `player_ip_logger/player_ip_logger.py`

原插件有两个问题，都会导致 IPv6 记录失败。

### 1. IPv6 地址被截断

```diff
- return player_name, player_ip.split(":")[0]
+ return player_name.strip(), strip_port(player_ip)
```

新增辅助函数：

```python
def strip_port(addr: str) -> str:
    """从 "地址:端口" 中剥离端口，返回完整地址。"""
    addr = (addr or "").strip()
    if not addr:
        return addr
    # 方括号包裹的 IPv6，取括号内内容
    if addr.startswith("["):
        end = addr.find("]")
        if end != -1:
            return addr[1:end]
    # 只有一个冒号时才是 "IPv4:端口"
    if addr.count(":") == 1:
        return addr.rsplit(":", 1)[0]
    # 其余情况视为不带端口的 IPv6
    return addr
```

原逻辑 `split(":")[0]` 对 IPv6 必然只切出第一段，
例如 `[2001:db8:...:1]:54613` 会被记录成 `[2001`。

### 2. 正则转义错误

```diff
- pattern = rf'({regex})\\[/(.*?)\\] logged in with entity id|...'
+ pattern = rf'({regex})\\*\[/(.*?)\] logged in with entity id|...'
```

原写法在 raw string 里 `\\[` 表示「字面反斜杠 + 字符类开头」，
匹配不到正常的 `name[/ip:port]` 格式 —— 这条解析路径实际是死代码。

新写法用单反斜杠转义，并允许可选的单个反斜杠前缀，
兼容不同 MCDR 版本可能带前缀的情况。

---

## 说明

### 注释中的 IP 已脱敏

`player_ip_logger.py` 的 `strip_port` docstring 里原本用了真实 IP 做示例，
仓库版本已替换为文档专用地址：

| 类型 | 替换为 | 依据 |
|---|---|---|
| IPv4 示例 | `203.0.113.45` | RFC 5737 TEST-NET-3 |
| IPv6 示例 | `2001:db8:...:1` | RFC 3849 |

功能代码没有差异，只改了注释。

### 重建方法

**不要用 `zip -r` 压目录**，会丢掉根目录的 `mcdreforged.plugin.json`，
导致 MCDR 报「包含非法的文件结构」而加载失败。

正确做法是复制原包、只替换目标文件：

```python
import zipfile

src = 'guguweb_v1.11.2.mcdr'          # 原始插件包
dst = 'guguweb_patched.mcdr'
target = 'guguwebui/static/assets/PlayerChat.js'
patched = open('server/patches/guguweb-PlayerChat.js', 'rb').read()

with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as zout:
    for item in zin.infolist():
        data = patched if item.filename == target else zin.read(item.filename)
        zout.writestr(item, data)
```

验证：

```python
with zipfile.ZipFile(dst) as z:
    print('meta:', 'mcdreforged.plugin.json' in z.namelist())   # 必须 True
    print('files:', len(z.namelist()))
```

### 改包不改缓存

多数插件在启动时会用包内文件**覆盖** `config/<plugin>/...` 下的缓存，
只改磁盘上的缓存文件会被还原。

### 重载而非重启

```bash
# 通过 MCDR 控制台
!!MCDR plugin reload guguwebui
!!MCDR plugin reload player_ip_logger
```

重载后**确认插件真的活了**，之前遇到过卸载成功但加载失败、
表现为端口不监听的情况：

```bash
ss -tln | grep <panel-port>          # WebUI 端口应在监听
tail -20 logs/MCDR.log | grep -E "重载|失败"
```
