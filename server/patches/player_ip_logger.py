# -*- coding: utf-8 -*-
import os
import re
import json

from mcdreforged.api.all import *
from mcdreforged.api.command import SimpleCommandBuilder, Integer, Text, GreedyText

import ipaddress

config = None
game_server: PluginServerInterface = None
lp_data = None  # loginproxy 的 ListConfig 实例 (若可用)

def on_load(server: PluginServerInterface, old):
    server.logger.info("Player IP Logger 插件正在加载...")

    global config, game_server
    game_server = server
    config = server.load_config_simple("config.json", {
        "player_name_regex": r".\w+|\w+",
        "users": {},
        "banned_player": [],
        "banned_ips": [],
        "ignore_private_ip": True,  # 忽略回环/内网IP (如使用frp等代理时服务端只能看到127.0.0.1)
    })

    # 监听 loginproxy 插件事件, 获取代理场景下的真实IP (issue #8)
    # loginproxy 在握手阶段即可拿到玩家真实IP, 优先于服务端日志解析
    server.register_event_listener('login_proxy.on.login', on_lp_login)
    server.register_event_listener('login_proxy.on.logoff', on_lp_logoff)

    # 与 loginproxy 建立深度对接
    connect_loginproxy(server)

    server.register_command(
        Literal("!!ip")
        .requires(lambda src: src.has_permission(3))
        .then(
            Literal('ban')
            .then(
                Text('player/ip').runs(ban)
            )
        )
        .then(
            Literal('pardon')
            .then(
                Text('player/ip').runs(pardon)
            )
        )
        .then(
            Literal('list').runs(print_list)
        )
        .then(
            Literal('sync').runs(sync_from_loginproxy)
        )
    )

    server.register_help_message('!!ip ban <player/ip>','禁止玩家登录')
    server.register_help_message('!!ip pardon <player/ip>', '解禁玩家')
    server.register_help_message('!!ip sync', '从 loginproxy 导入封禁数据')

    server.logger.info("Player IP Logger 插件已成功加载。")

    # 延迟到服务器启动后自动同步一次 (确保 loginproxy 已完成加载)
    server.register_event_listener('mcdr_server.startup', lambda s: sync_from_loginproxy(None, log_to_console=True))

def on_info(server: PluginServerInterface, info: Info):
    if config is None:
        return
    
    if "logged in with entity id" in info.content \
        or "lost connection" in info.content \
        or "Disconnecting" in info.content:
        handle_player_login(server, info)

def handle_player_login(server: PluginServerInterface, info: Info):

    player_name, player_ip = extract_player_info(info.content)

    # is player
    if player_name and player_ip:
        record_player_ip(player_name, player_ip, "logged in with entity id" in info.content)

def on_lp_login(server: PluginServerInterface, conn, cancel):
    """loginproxy 登录事件回调: 参数为 (proxy_server, conn, cancel)
    conn.ip 即玩家真实IP (在代理/frp场景下也不会丢失)"""
    try:
        player_name = conn.name
        player_ip = conn.ip
    except Exception:
        return
    record_player_ip(player_name, player_ip, is_login=True)

def on_lp_logoff(server: PluginServerInterface, conn):
    """loginproxy 登出事件回调"""
    try:
        player_name = conn.name
        player_ip = conn.ip
    except Exception:
        return
    record_player_ip(player_name, player_ip, is_login=False)

def is_private_ip(ip: str) -> bool:
    """判断是否为回环/内网/链路本地地址"""
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_unspecified
    except ValueError:
        return False

def record_player_ip(player_name: str, player_ip: str, is_login: bool):
    """记录玩家IP并处理封禁逻辑与事件分发, 供日志解析与loginproxy事件两条路径共用"""
    if config is None or game_server is None:
        return
    if not player_name or not player_ip:
        return

    # 过滤回环/内网IP, 避免代理场景下 127.0.0.1 污染记录 (issue #8)
    if config.get("ignore_private_ip", True) and is_private_ip(player_ip):
        return

    # add new player info
    if player_name not in config["users"]:
        config["users"][player_name] = []

    # add new ip (保持原有行为: 即使IP已记录, 也继续执行封禁联动与事件分发)
    if player_ip not in config["users"][player_name]:
        config["users"][player_name].append(player_ip)

    # Save the updated IP storage to the config file
    game_server.save_config_simple(config)

    # record banned player's new ip
    if player_name in config['banned_player'] \
        and player_ip not in config['banned_ips']:
        ban_ip(player_ip)
        return

    # record player's name for banned ip
    if player_ip in config['banned_ips'] \
        and player_name not in config['banned_player']:
        ban_player(player_name)
        return

    # add event for other plugin to report
    # Currently won't report banned player & bot
    if is_login:
        game_server.dispatch_event(LiteralEvent("player_ip_logger.player_login"), (player_name, player_ip))

#############################################################
# loginproxy 深度对接
#############################################################
def _get_lp_data(server: PluginServerInterface):
    """获取 loginproxy 的 ListConfig 实例 (黑白名单数据, 对应 config/loginproxy/list.json)
    失败则返回 None, 所有对接功能自动降级为不可用"""
    try:
        import loginproxy
        return loginproxy.ListConfig.instance()
    except Exception:
        pass
    # loginproxy 可能尚未被 MCDR 加载, 尝试手动加载其模块
    try:
        mod = server.get_plugin_instance('loginproxy')
        if mod is not None:
            return mod.ListConfig.instance()
    except Exception:
        pass
    return None

def connect_loginproxy(server: PluginServerInterface):
    """建立与 loginproxy 的对接, 并把 loginproxy 已有的封禁数据导入本插件"""
    global lp_data
    lp_data = _get_lp_data(server)
    if lp_data is not None:
        server.logger.info("已连接 loginproxy, 将与其黑白名单保持双向同步。")
    else:
        server.logger.info("未检测到 loginproxy (或其未加载), 相关对接功能不可用。")

def _lp_to_str(x) -> str | None:
    """把 loginproxy 的 IPNetwork/str 元素转为字符串"""
    if x is None:
        return None
    return str(x)

def sync_from_loginproxy(src, *args, **kwargs):
    """!!ip sync: 从 loginproxy 的 list.json 导入封禁数据到本插件
    (仅单向导入; loginproxy 支持 IP 网段, 本插件仅导入具体 IP)"""
    log_to_console = kwargs.get('log_to_console', False)
    if lp_data is None:
        # 运行时重试一次连接
        if game_server is not None:
            connect_loginproxy(game_server)
        if lp_data is None:
            msg = "loginproxy 未安装或未加载, 无法同步。"
            if src is not None:
                src.reply(msg)
            elif log_to_console:
                game_server.logger.info("[sync] " + msg)
            return
    imported_players = 0
    imported_ips = 0

    # 导入被封禁玩家
    for name in list(getattr(lp_data, 'banned', []) or []):
        if name and name not in config['banned_player']:
            config['banned_player'].append(name)
            imported_players += 1

    # 导入被封禁 IP (loginproxy 用 IPNetwork 存储且可能为网段, 这里只导入精确 IP)
    for ipn in list(getattr(lp_data, 'bannedip', []) or []):
        s = _lp_to_str(ipn)
        if not s:
            continue
        try:
            net = ipaddress.ip_network(s, strict=False)
        except ValueError:
            continue
        if net.num_addresses == 1:  # 单个 IP (如 /32 /128) 才导入
            ip_str = str(net.network_address)
            if ip_str not in config['banned_ips']:
                config['banned_ips'].append(ip_str)
                imported_ips += 1

    if imported_players or imported_ips:
        game_server.save_config_simple(config)
    msg = f"从 loginproxy 同步完成: 新增封禁玩家 {imported_players} 个, 新增封禁 IP {imported_ips} 个。"
    if src is not None:
        src.reply(msg)
    elif log_to_console:
        game_server.logger.info("[sync] " + msg)

def _lp_add_banned_name(name: str):
    global lp_data
    if lp_data is None:  # 延迟重试一次连接 (loginproxy 可能在本插件之后才加载完成)
        connect_loginproxy(game_server)
    if lp_data is not None and name not in lp_data.banned:
        lp_data.banned.append(name)
        lp_data.save()
        return True
    return False

def _lp_remove_banned_name(name: str):
    global lp_data
    if lp_data is None:  # 延迟重试一次连接
        connect_loginproxy(game_server)
    if lp_data is not None and name in lp_data.banned:
        lp_data.banned.remove(name)
        lp_data.save()
        return True
    return False

def _lp_add_banned_ip(ip: str):
    global lp_data
    if lp_data is None:  # 延迟重试一次连接
        connect_loginproxy(game_server)
    if lp_data is None:
        return False
    try:
        from loginproxy import IPNetwork
        ipn = IPNetwork(ip)
    except Exception:
        try:  # 手动构造兜底
            import loginproxy.configs as _c
            ipn = _c.IPNetwork(ip)
        except Exception:
            return False
    for existing in lp_data.bannedip:
        if str(existing) == str(ipn):
            return False
    lp_data.bannedip.append(ipn)
    lp_data.save()
    return True

def _lp_remove_banned_ip(ip: str):
    global lp_data
    if lp_data is None:  # 延迟重试一次连接
        connect_loginproxy(game_server)
    if lp_data is None:
        return False
    for i, existing in enumerate(list(lp_data.bannedip)):
        if str(existing) == ip or str(existing) == f"{ip}/32":
            lp_data.bannedip.pop(i)
            lp_data.save()
            return True
    return False

def get_online_ip(player_name: str) -> str | None:
    """获取当前在线玩家的真实 IP (通过 loginproxy), 不在线返回 None"""
    try:
        import loginproxy
        proxy = loginproxy.get_proxy()
        conn = proxy.get_conn(player_name)
        if conn is not None:
            return conn.ip
    except Exception:
        pass
    return None

def get_all_online_conns() -> list:
    """获取 loginproxy 当前所有在线连接 (Conn 对象, 含 name/ip)"""
    try:
        import loginproxy
        return loginproxy.get_proxy().get_conns()
    except Exception:
        return []

def strip_port(addr: str) -> str:
    """从 "地址:端口" 中剥离端口，返回完整地址。

    兼容三种形式：
      IPv4         203.0.113.45:58488       -> 203.0.113.45
      IPv6(方括号)  [2001:db8:...:1]:54613 -> 2001:db8:...:1
      纯 IPv6       2001:db8:...:1         -> 原样返回
    """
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


def extract_player_info(content: str):
    # 处理格式: Shusao[/127.0.0.1:25567] logged in with entity id 359776
    # 机器人格式: bot[/local] logged in with entity id 35977
    # 特殊格式: Disconnecting Shusao (/127.0.0.1:25567)
    # 特殊格式: Shusao (/127.0.0.1:25567) lost connection

    regex = config["player_name_regex"]
    # 说明: 方括号与 w 使用单反斜杠转义; 允许可选的单个反斜杠前缀兼容不同 MCDR 版本
    pattern = rf'({regex})\\*\[/(.*?)\] logged in with entity id|Disconnecting (\w+) \(/(.*?)\)|(\w+) \(/(.*?)\) lost connection'
    match = re.search(pattern, content)
    if match:
        groups = match.groups()
        # 三个分支: [name, ip], [None, name, ip], [None, None, name, ip]
        if groups[0] is not None:
            player_name, player_ip = groups[0], groups[1]
        elif groups[2] is not None:
            player_name, player_ip = groups[2], groups[3]
        elif groups[4] is not None:
            player_name, player_ip = groups[4], groups[5]
        else:
            return None, None
        if player_ip in ("/local", "local"):
            return None, None
        return player_name.strip(), strip_port(player_ip)
    return None, None

#############################################################
# API
#############################################################
def get_banned_ips(ip: str):
    return config.get("banned_ips", [])

def get_banned_player(name: str):
    return config.get("banned_player", [])

def get_player_ips(name: str)->list:
    if config:
        return config["users"].get(name, [])
    return []

def get_player_names(ip: str)->list:
    if config:
        return [name for name, ips in config["users"].items() if ip in ips]
    return []

def is_player(name: str)->bool:
    if config:
        return name in config["users"]
    return False

def print_list(src, *args)->None:
    banned_ips = config.get("banned_ips", [])
    banned_ips = [i for i in banned_ips if i]
    banned_players = config.get("banned_player", [])
    banned_players = [i for i in banned_players if i]
    
    template = "=== {} ===\n{}\n"
    ips_string = template.format("banned ip", ", ".join(banned_ips)) if banned_ips else "no banned ip\n"
    players_string = template.format("banned player", ", ".join(banned_players)) if banned_players else "no banned player\n"
    response =  ips_string + players_string
    src.reply(response)

#############################################################
# ban/unban API
#############################################################
def ban(src, ctx)->None:
    player = ctx['player/ip']
    if is_ip(player):
        ban_ip(player)
    else:
        ban_player(player)

def ban_ip(ip: str)->None:
    if config:
        game_server.execute("ban-ip " + ip)
        if ip not in config.get('banned_ips'):
            config['banned_ips'].append(ip)
            game_server.save_config_simple(config)
        _lp_add_banned_ip(ip)  # 双向同步: 同时封禁 loginproxy 侧 (在握手阶段即拦截, 不依赖服务端 ban-ip)

def ban_player(name: str)->None:
    if config:
        ips = get_player_ips(name)
        for ip in ips:
            ban_ip(ip)
        if name not in config.get('banned_player'):
            config['banned_player'].append(name)
            game_server.save_config_simple(config)
        _lp_add_banned_name(name)  # 双向同步: loginproxy 侧也封禁该玩家名

def pardon(src, ctx)->None:
    player = ctx['player/ip']
    if is_ip(player):
        unban_ip(player)
    else:
        unban_player(player)

def unban_ip(ip: str)->None:
    if config and game_server:
        if ip in config.get("banned_ips", []):
            config['banned_ips'].remove(ip)
        game_server.execute("pardon-ip " + ip)
        _lp_remove_banned_ip(ip)  # 双向同步: loginproxy 侧同步解禁

        for banned_player in config.get("banned_player", []):
            if all([i not in config['banned_ips'] for i in config['users'].get(banned_player, [])]):
                config["banned_player"].remove(banned_player)
                _lp_remove_banned_name(banned_player)
        game_server.save_config_simple(config)

def unban_player(name: str)->None:
    if config and game_server:
        ips = get_player_ips(name)
        for ip in ips:
            unban_ip(ip)
        if name in config.get("banned_player", []):
            config['banned_player'].remove(name)
            _lp_remove_banned_name(name)  # 双向同步: loginproxy 侧同步解禁
        game_server.save_config_simple(config)

#############################################################
# helper
#############################################################
def is_ip(string:str)->bool:
    return '.' in string
