"""python3 test_groups.py 直接跑，不需要微信、不需要 db。"""
import time

from groups import GroupCfg, Msg, Policy, digest, trim

NOW = 1_764_000_000.0
G = "12345@chatroom"


def mk(p, sender, text, ts=NOW, at=False, self_=False, mid=None):
    m = Msg(G, mid or f"{sender}-{ts}-{text[:8]}", sender, f"{sender}_wxid",
            text, ts, is_at_bot=at, is_self=self_)
    p.observe(m)
    return m


def base(**kw):
    cfg = dict(
        mode="at", bot_names=("小助手",), owner_names=("tzk",),
        cooldown=0, burst=0, max_per_hour=99, mention_in_reply=True,
    )
    cfg.update(kw)
    return Policy(GroupCfg(**cfg))


def t1_at():
    p = base()
    mk(p, "阿强", "小助手 今天几号", at=True)
    d = p.decide(G, NOW + 1)
    assert d.ok and d.reason == "ok", d
    assert d.merged[-1].sender == "阿强"
    assert d.reply_prefix == "@阿强 "


def t2_plain_ignored():
    p = base()
    mk(p, "阿强", "今天好热")
    assert p.decide(G, NOW).reason == "no_trigger"


def t3_text_at():
    p = base()
    mk(p, "阿强", "@小助手 在吗")
    assert p.decide(G, NOW).ok


def t4_owner_override():
    p = base()
    mk(p, "tzk", "帮我看下日历")
    assert p.decide(G, NOW).ok, "自己人说话应当直接触发"


def t5_prefix_mode():
    p = base(mode="at", prefix=("追",))
    mk(p, "阿强", "追 讲个笑话")
    d = p.decide(G, NOW)
    assert d.ok and "prefix" in d.note


def t6_cooldown():
    p = base(cooldown=30)
    mk(p, "阿强", "@小助手 1", at=True)
    d = p.decide(G, NOW)
    assert d.ok
    p.sent(d, NOW)
    mk(p, "阿强", "@小助手 2", ts=NOW + 5, at=True)
    assert p.decide(G, NOW + 6).reason == "cooldown"
    assert p.decide(G, NOW + 31).ok


def t7_budget():
    p = base(cooldown=0, max_per_hour=2)
    for i in range(2):
        mk(p, "阿强", f"@小助手 {i}", ts=NOW + i * 100, at=True)
        p.sent(p.decide(G, NOW + i * 100), NOW + i * 100)
    mk(p, "阿强", "@小助手 3", ts=NOW + 300, at=True)
    assert p.decide(G, NOW + 301).reason == "budget"


def t8_quiet():
    # 现在是本地时间，用当前时间前后造一个覆盖全天的静默窗
    p = base(quiet=("00:00", "23:59"))
    mk(p, "阿强", "@小助手 在", at=True)
    assert p.decide(G, time.time()).reason == "quiet"


def t9_self_and_loop():
    p = base(loop_window=2)
    for i in range(2):
        mk(p, "小助手", f"我自己说的 {i}", self_=True)
    assert p.decide(G, NOW).reason == "self"
    mk(p, "阿强", "@小助手 喂", at=True)
    assert p.decide(G, NOW).ok  # 人一说话，bot_streak 归零


def t10_deny():
    p = base(allow=("*",), deny=("老板*",))
    p2 = Policy(GroupCfg(allow=("老板群*",)))
    mk(p, "阿强", "@小助手 在", at=True)
    assert p.decide(G, NOW).ok
    assert p.decide("老板群", NOW).reason == "denied"
    assert p2.decide("老板群", NOW).reason != "denied"


def t11_merge():
    p = base(context_msgs=10)
    mk(p, "阿强", "诶", ts=NOW - 5)
    mk(p, "小美", "@小助手 问你个事", ts=NOW - 2, at=True)
    mk(p, "小美", "就是那个链接", ts=NOW - 1)
    d = p.decide(G, NOW)
    texts = [m.text for m in d.merged]
    assert texts[0].startswith("@小助手") and texts[-1] == "就是那个链接", texts


def t12_digest_trim():
    p = base()
    a = mk(p, "阿强", "@小助手 说", at=True)
    b = Msg(G, "x", "小美", "x_wxid", "", NOW, media="image")
    s = digest([a, b], ("小助手",))
    assert s.splitlines()[0] == "阿强: @小助手 说"
    assert "[image]" in s
    assert len(trim("一二三四五六七八九十", 5)) <= 6


def t13_dedup():
    p = base()
    m = mk(p, "阿强", "@小助手 在", mid="dup", at=True)
    assert p.observe(m) is False


if __name__ == "__main__":
    ok = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("t") and "_" in name and callable(fn):
            fn()
            ok += 1
            print("ok", name)
    print(f"\n{ok} passed")
