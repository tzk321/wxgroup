"""wxbot 群聊策略层（纯逻辑，不碰 UI / 不碰 db）。

放在 src/wxbot/groups.py。daemon 只负责：
  1. 扫描时 GROUP 会话也从 session.db/contact.db 拉出来（@chatroom）
  2. 把每条群消息喂给 Policy.observe()
  3. Policy.decide() 说 ok，就把 Decision 交给 responder 出话
  4. 发完调 Policy.sent()

这样群这块可以离线跑单测，微信在不在都能验。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Iterable, Sequence

# ---------------------------------------------------------------- 数据结构


@dataclass(slots=True)
class Msg:
    gid: str            # 群 id（xxx@chatroom）或群名
    mid: str            # 消息 id / 时间戳+序号，用于去重
    sender: str         # 显示名
    sender_id: str      # wxid
    text: str
    ts: float
    is_at_bot: bool = False   # UI 层能从 AT-SPI 看出被 @ 就传 true
    is_self: bool = False     # 自己发的（db 里 sender == 自己 wxid）
    media: str = ""           # image/voice/video/""，只有它没文本时才有意义


@dataclass(slots=True)
class Decision:
    ok: bool
    reason: str                  # ok/off/denied/quiet/cooldown/budget/no_trigger/loop/self
    gid: str = ""
    session: str = ""            # LLM 上下文 key
    merged: list[Msg] = field(default_factory=list)
    reply_prefix: str = ""       # 发出去时前面拼什么，比如 "@阿强 "
    trigger: Msg | None = None   # 直接触发那条
    note: str = ""               # 进日志，方便事后看为什么回/不回


@dataclass(slots=True)
class GroupCfg:
    enabled: bool = True
    mode: str = "at"                    # off | at | prefix | keyword | always
    prefix: tuple[str, ...] = ()        # "追 xxx" 这种前缀触发
    keywords: tuple[str, ...] = ()
    allow: tuple[str, ...] = ("*",)     # 群名/群 id 白名单，支持 * 结尾
    deny: tuple[str, ...] = ()
    owner_names: tuple[str, ...] = ()   # 自己人群里说话不 @ 也算触发
    bot_names: tuple[str, ...] = ()     # 自身昵称，用于识别 @ 和防循环
    cooldown: float = 20.0              # 同群两次回复最小间隔
    burst: float = 8.0                  # 聚合窗口：最后一句话后等这么久再回
    max_per_hour: int = 20
    quiet: tuple[str, str] | None = None  # ("01:00","08:00") 本地时间
    context_msgs: int = 12
    one_session: bool = True            # 全群一个上下文；False=按人拆
    mention_in_reply: bool = False      # 真 @（会弹选人层，慎用）
    name_prefix: bool = True            # 不 @ 就写成「阿强：」
    max_reply_chars: int = 300
    loop_window: int = 4                # 连续 N 条都是自己 → 停手
    owner_always: bool = True           # 熟人说话不受 mode 限制


# ---------------------------------------------------------------- 状态


class GroupState:
    def __init__(self) -> None:
        self.seen: set[str] = set()                 # mid 去重
        self.ring: dict[str, list[Msg]] = {}        # 每群最近消息
        self.last_reply: dict[str, float] = {}
        self.hour: dict[str, list[float]] = {}      # 回复时间戳
        self.pending: dict[str, Decision] = {}      # 待发（聚合窗口里）
        self.bot_streak: dict[str, int] = {}

    def ring_of(self, gid: str, limit: int) -> list[Msg]:
        return self.ring.get(gid, [])[-limit:]


# ---------------------------------------------------------------- 策略


class Policy:
    def __init__(self, cfg: GroupCfg, state: GroupState | None = None) -> None:
        self.cfg = cfg
        self.st = state or GroupState()

    # -- 观察 ------------------------------------------------------------

    def observe(self, m: Msg) -> bool:
        """收一条消息。返回 False = 老消息/重复，不用管。"""
        if m.mid in self.st.seen:
            return False
        self.st.seen.add(m.mid)
        ring = self.st.ring.setdefault(m.gid, [])
        ring.append(m)
        if len(ring) > 120:
            del ring[:-120]
        if m.is_self:
            self.st.bot_streak[m.gid] = self.st.bot_streak.get(m.gid, 0) + 1
        elif m.text.strip():
            self.st.bot_streak[m.gid] = 0
        return True

    # -- 判定 ------------------------------------------------------------

    def decide(self, gid: str, now: float | None = None) -> Decision:
        cfg, st = self.cfg, self.st
        now = time.time() if now is None else now

        if not cfg.enabled or cfg.mode == "off":
            return Decision(False, "off", gid)
        if not self._allowed(gid):
            return Decision(False, "denied", gid, note="不在白名单")

        recent = st.ring_of(gid, 40)
        if not recent:
            return Decision(False, "no_trigger", gid)
        last = recent[-1]
        if last.is_self:
            return Decision(False, "self", gid)

        if self._quiet(now):
            return Decision(False, "quiet", gid, note="静默时段")

        streak = st.bot_streak.get(gid, 0)
        if streak >= cfg.loop_window:
            return Decision(False, "loop", gid, note=f"连着 {streak} 条都是自己")

        found = self._trigger(recent)
        if found is None:
            return Decision(False, "no_trigger", gid)
        hit, how = found

        # 只在“最后一条”触发：中间被刷走就不回，避免接两分钟前的茬
        if now - last.ts > cfg.burst:
            pass  # 聚合窗口已过，仍然按新消息回，不加额外延迟
        last_reply = st.last_reply.get(gid, 0.0)
        if now - last_reply < cfg.cooldown:
            return Decision(False, "cooldown", gid,
                            note=f"距上次回复 {now - last_reply:.0f}s")

        stamps = [t for t in st.hour.get(gid, []) if now - t < 3600]
        st.hour[gid] = stamps
        if len(stamps) >= cfg.max_per_hour:
            return Decision(False, "budget", gid, note=f"一小时已回 {len(stamps)} 条")

        # 聚合窗口：触发后把之后几条一起带上（daemon 里就是先记 pending，等窗口满）
        merged = self._merge(recent, hit)
        who = hit.sender
        if cfg.mention_in_reply and who and not hit.is_self:
            prefix = f"@{who} "
        elif cfg.name_prefix and who and not hit.is_self:
            prefix = f"{who}："
        else:
            prefix = ""
        d = Decision(
            True, "ok", gid,
            session=self._session(gid, hit),
            merged=merged,
            reply_prefix=prefix,
            trigger=hit,
            note=f"via {how}",
        )
        return d

    def sent(self, d: Decision, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.st.last_reply[d.gid] = now
        self.st.hour.setdefault(d.gid, []).append(now)
        self.st.bot_streak[d.gid] = 0

    # -- 工具 ------------------------------------------------------------

    def _allowed(self, gid: str) -> bool:
        if any(_glob(gid, p) for p in self.cfg.deny):
            return False
        return any(_glob(gid, p) for p in self.cfg.allow)

    def _quiet(self, now: float) -> bool:
        q = self.cfg.quiet
        if not q:
            return False
        lt = time.localtime(now)
        cur = lt.tm_hour * 60 + lt.tm_min
        a = _hhmm(q[0])
        b = _hhmm(q[1])
        return (a <= cur < b) if a <= b else (cur >= a or cur < b)

    def _trigger(self, recent: Sequence[Msg]) -> tuple[Msg, str] | None:
        cfg = self.cfg
        modes = {cfg.mode}
        if cfg.prefix:
            modes.add("prefix")
        if cfg.keywords:
            modes.add("keyword")

        for m in reversed(recent[-6:]):
            if m.is_self or not (m.text.strip() or m.media):
                continue
            text = m.text.strip()
            if cfg.owner_always and m.sender in cfg.owner_names:
                return m, "owner"
            if cfg.mode == "always":
                return m, "always"
            if "at" in modes and (m.is_at_bot or self._at(text)):
                return m, "at"
            if "prefix" in modes:
                for p in cfg.prefix:
                    if text.startswith(p):
                        return m, "prefix"
            if "keyword" in modes:
                for k in cfg.keywords:
                    if k and k.lower() in text.lower():
                        return m, "keyword"
        return None

    def _at(self, text: str) -> bool:
        if "@" not in text and "＠" not in text:
            return False
        for n in self.cfg.bot_names:
            if f"@{n}" in text or f"＠{n}" in text:
                return True
        return False

    def _merge(self, recent: Sequence[Msg], hit: Msg) -> list[Msg]:
        try:
            i = recent.index(hit)
        except ValueError:
            return [hit]
        out: list[Msg] = []
        for m in recent[i:]:
            if m.is_self:
                break
            out.append(m)
        return out[-self.cfg.context_msgs:] if out else [hit]

    def _session(self, gid: str, hit: Msg) -> str:
        return gid if self.cfg.one_session else f"{gid}#{hit.sender_id or hit.sender}"


# ---------------------------------------------------------------- 拼提示词


def digest(msgs: Iterable[Msg], bot_names: Sequence[str] = ()) -> str:
    """群消息 → "昵称: 内容"，给模型当上下文。"""
    lines: list[str] = []
    for m in msgs:
        body = m.text.strip()
        if not body:
            body = f"[{m.media or '空消息'}]"
        if m.is_self:
            name = bot_names[0] if bot_names else "我"
        else:
            name = m.sender or m.sender_id or "?"
        lines.append(f"{name}: {body}")
    return "\n".join(lines)


def system_hint(group_name: str, me: str, mention: bool = True) -> str:
    """粘在群回复的 system 前头，短，不啰嗦。"""
    tail = "被 @ 了就答，别自说自话；一条不超过两三句。" if mention else "短，别刷屏。"
    return (
        f"你在微信群「{group_name}」里，你的昵称是{me}。群里多人说话，"
        f"只接最后问你的那句，别替别人发言、别把整段复读一遍。{tail}"
    )


def trim(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("。", "！", "？", "\n", "，"):
        i = cut.rfind(sep)
        if i > limit * 0.5:
            return cut[: i + 1]
    return cut.rstrip() + "…"


# ---------------------------------------------------------------- 配置


def load_cfg(path: str) -> dict[str, GroupCfg]:
    """读 groups.toml -> {群名: GroupCfg}，键 "*" 是兜底。"""
    import tomllib  # py3.11+

    with open(path, "rb") as f:
        raw = tomllib.load(f)
    out: dict[str, GroupCfg] = {}
    for name, node in (raw.get("group") or {}).items():
        if not isinstance(node, dict):
            continue
        lim = node.get("limits") or {}
        ses = node.get("session") or {}
        quiet = lim.get("quiet")
        out[name] = GroupCfg(
            enabled=bool(node.get("enabled", True)),
            mode=str(node.get("mode", "at")),
            prefix=tuple(node.get("prefix") or ()),
            keywords=tuple(node.get("keywords") or ()),
            allow=tuple(node.get("allow") or ("*",)),
            deny=tuple(node.get("deny") or ()),
            owner_names=tuple(node.get("owner_names") or ()),
            bot_names=tuple(node.get("bot_names") or ()),
            cooldown=float(lim.get("cooldown", 20)),
            burst=float(lim.get("burst", 8)),
            max_per_hour=int(lim.get("max_per_hour", 20)),
            quiet=tuple(quiet) if quiet else None,  # type: ignore[arg-type]
            context_msgs=int(ses.get("context_msgs", 12)),
            one_session=bool(ses.get("one_session", True)),
            mention_in_reply=bool(ses.get("mention_in_reply", False)),
            name_prefix=bool(ses.get("name_prefix", True)),
            max_reply_chars=int(ses.get("max_reply_chars", 300)),
            loop_window=int(lim.get("loop_window", 4)),
            owner_always=bool(node.get("owner_always", True)),
        )
    return out


def cfg_for(cfgs: dict[str, GroupCfg], gid: str, name: str = "") -> GroupCfg:
    for k in (name, gid):
        if k and k in cfgs:
            return cfgs[k]
    for k, c in cfgs.items():
        if k != "*" and _glob(gid, k):
            return c
    return cfgs.get("*", GroupCfg())


# ---------------------------------------------------------------- 小工具


def _glob(s: str, pat: str) -> bool:
    if pat in ("*", "ALL", "ALL_GROUP"):
        return True
    if pat.endswith("*"):
        return s.startswith(pat[:-1])
    if pat.startswith("*"):
        return s.endswith(pat[1:])
    return re.fullmatch(re.escape(pat), s) is not None


def _hhmm(s: str) -> int:
    h, _, m = s.partition(":")
    return int(h) * 60 + int(m or 0)
