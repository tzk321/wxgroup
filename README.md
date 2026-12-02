# wxgroup · 微信群消息分发模块

无头微信机器人（sblinux 上的 wxbot）的群消息处理逻辑：群白名单、消息路由、@ 判定、回复闸门。

## 内容

- `groups.py` 纯逻辑，可单测
- `groups.toml` 群配置
- `test_groups.py` 13 条用例
- `WIRE.md` 接入 daemon 的 7 个改动点

```bash
PYTHONPATH=src python3 test_groups.py
```

## License

MIT
