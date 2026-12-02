# WIRE —— 接到 daemon 上的 7 个点

> 代码：`groups.py` 纯逻辑 + `test_groups.py` 13 条全过（2026-11-15，python3.14）。
> 这里不写死 daemon 的改动，因为 sblinux 现在不在线，看不到当前 daemon.py 长什么样。
> 机器起来之后按下面顺序接，每一步都能单独验。

## 0. 落文件
```
cp groups.py ~/shit-projects/wxbot/src/wxbot/groups.py
cp groups.toml ~/shit-projects/wxbot/groups.toml
cp test_groups.py /tmp/   # 验完可删
cd ~/shit-projects/wxbot && PYTHONPATH=src python3 /tmp/test_groups.py
```

## 1. scope
`config.toml`
```toml
[bot]
scope = "private+group"     # 新值；private/group 也能单选
groups_cfg = "groups.toml"
```
daemon 里现在把 `@chatroom` 当 group 剔掉 —— 找到那个分支（`contact.db` 分类那行），
改成：`scope` 含 group 时**保留**，并且 group 会话走 Policy，不走私聊那套无条件回复。

## 2. 拉消息
现有 12 张表 UNION 的取消息函数，群和私聊同一个库、同一张表，不用另写。
每条要带：`gid=@chatroom` / `sender`(群昵称) / `sender_id`(wxid) / `text` / `ts` / `mid`。
`is_self` = sender_id == 自己 wxid（自己 wxid 在 contact.db 里能查到，缓存一次就行）。
`is_at_bot` = AT-SPI 树里这条气泡带 @ 节点；拿不到就交给 `_at(text)` 文本判断。

## 3. 观察 + 判定
```python
from wxbot import groups as G
pol = G.Policy(G.cfg_for(cfgs, gid, gname))

for m in new_msgs:            # 按 ts 升序
    pol.observe(m)
d = pol.decide(gid)
log({"ev": "group", "gid": gid, "reason": d.reason, "note": d.note})
if not d.ok: continue
pending[gid] = d              # 见第 4 步
```

## 4. 聚合窗口（别一条一条抢话）
`decide()` 只看“现在该怎么回”，**等不等由 daemon 决定**：
```python
if gid in pending and now - pending[gid].trigger.ts < pol.cfg.burst:
    continue                  # 群里还在刷，等落定
```
WAL 监听已经在，新消息会提前叫醒扫描，最多多等一个 `poll`，不会真拖 15s。

## 5. 出话
prompt 拼法：
```python
sys_extra = G.system_hint(gname, bot_name)
ctx = G.digest(d.merged, pol.cfg.bot_names)      # "阿强: @小助手 在吗"
text = G.trim(llm_reply, pol.cfg.max_reply_chars)
line = d.reply_prefix + text                     # "阿强：好的"
```
`reply_prefix` 默认是 `阿强：`，**不是 `@阿强`** —— 在微信输入框里打 `@` 会弹选人层，
把随后的 Enter 吞掉，消息发不出去还留个半截。要真 @ 得走点击选人，以后再说。

发送走现有的 ChatWnd 路径（`send_chatwnd`），群名就是会话名，不改发送层。
发完 `pol.sent(d)`。

## 6. 日志 / 面板
每轮给每个群只打一行 `{"ev":"group",...}`，别把 40 条消息铺进 bot.log。
`/api/chats`、手机面板顺手带上群（`kind: "group"`），方便盯。
`wxbot-digest` 加一节 `group`：各群 reason 分布 + reply 数，一眼看谁在乱回。

## 7. 第一次跑
```
wxbotctl bot off
bin/wxbot-daemon --list-groups        # 只打印群清单 + 每个群命中的配置，不发
bin/wxbot-daemon --inject "追 随便说句" --chat "摸鱼群"   # 默认 dry，不真发
wxbotctl bot on
```
先只开 1 个玩的群（`mode="always"` 那个），观察一小时 reason 分布，
确认没连发、没自问自答，再开 `*` 兜底。

## 红线
- 群回复不要复用私聊的 `reply_prefix="[BOT] "`，在群里太扎眼；用群自己的。
- `loop_window` 别关：微信有时候会把同一条消息读两遍，连着发就成复读机了。
- 群里发图/发语音先不做，只出文本。
