# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/overlay.py
import asyncio
import hmac
import json
import logging
import time
from collections import deque
from urllib.parse import parse_qs, urlparse

from . import config

log = logging.getLogger("ytlive.overlay")
WIDGETS = ("banner", "ticker", "chat", "alerts", "goal", "poll", "stats", "viewers")

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HeySolo overlay</title><style>
:root{--accent:#f5b301;--bg:rgba(12,14,20,.88);--fg:#f4f6fb;--muted:#9aa3b5;--good:#22c55e;--bad:#ef4444}
*{box-sizing:border-box}html,body{margin:0;background:transparent;color:var(--fg);font-family:Vazirmatn,"Segoe UI",Tahoma,Arial,sans-serif;overflow:hidden}
body[data-dir=rtl]{direction:rtl}
#banner{display:inline-flex;align-items:center;gap:18px;padding:10px 26px;background:var(--bg);border:3px solid var(--accent);border-radius:18px;box-shadow:0 0 24px rgba(245,179,1,.35)}
#banner .v{font-size:56px;font-weight:800;letter-spacing:1px;color:var(--accent);text-shadow:0 0 18px rgba(245,179,1,.55);font-variant-numeric:tabular-nums}
#banner .v.neg{color:var(--bad);text-shadow:0 0 18px rgba(239,68,68,.5)}#banner .v.pos{color:var(--good);text-shadow:0 0 18px rgba(34,197,94,.5)}
#banner .l{font-size:30px;font-weight:700}
#ticker{position:fixed;left:0;right:0;bottom:0;height:64px;background:var(--bg);border-top:3px solid var(--accent);display:flex;align-items:center;overflow:hidden;white-space:nowrap}
#ticker .track{display:inline-block;padding-inline-start:100%;animation:scroll var(--dur,40s) linear infinite;font-size:30px;font-weight:700}
#ticker .track span{margin-inline:48px}#ticker .track span:before{content:"◆";color:var(--accent);margin-inline-end:18px}
@keyframes scroll{from{transform:translateX(0)}to{transform:translateX(-100%)}}
body[data-dir=rtl] #ticker .track{animation-name:scrollr}@keyframes scrollr{from{transform:translateX(0)}to{transform:translateX(100%)}}
#chat{position:fixed;inset:0;display:flex;flex-direction:column;justify-content:flex-end;padding:10px;gap:6px}
.msg{background:var(--bg);border-radius:12px;padding:8px 14px;font-size:24px;line-height:1.35;animation:in .25s ease-out;border-inline-start:5px solid var(--muted);word-break:break-word}
.msg.owner{border-color:var(--accent)}.msg.mod{border-color:#5e84ff}.msg.member{border-color:var(--good)}.msg.bot{border-color:#c084fc}
.msg b{margin-inline-end:8px}.msg.owner b{color:var(--accent)}.msg.mod b{color:#8fa8ff}.msg.member b{color:var(--good)}.msg.bot b{color:#d8b4fe}
@keyframes in{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:none}}
#alerts{position:fixed;inset:0;display:flex;align-items:flex-start;justify-content:center;padding-top:30px}
.alert{background:var(--bg);border:3px solid var(--accent);border-radius:22px;padding:18px 34px;text-align:center;animation:pop .5s cubic-bezier(.2,1.4,.4,1);box-shadow:0 0 40px rgba(245,179,1,.4)}
.alert .t{font-size:44px;font-weight:800;color:var(--accent)}.alert .s{font-size:30px;margin-top:6px}.alert.out{animation:out .5s ease-in forwards}
@keyframes pop{from{opacity:0;transform:scale(.6)}to{opacity:1;transform:none}}@keyframes out{to{opacity:0;transform:translateY(-30px)}}
.card{display:inline-block;min-width:420px;background:var(--bg);border:3px solid var(--accent);border-radius:18px;padding:14px 22px}
.card h3{margin:0 0 8px;font-size:28px}.bar{height:26px;background:rgba(255,255,255,.12);border-radius:13px;overflow:hidden}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--accent),#ffd866);transition:width .6s}
.row{display:flex;justify-content:space-between;gap:20px;font-size:24px;margin-top:8px}.opt{margin-top:8px;font-size:24px}.opt .bar{height:20px;margin-top:4px}
.stat{display:inline-flex;gap:22px;background:var(--bg);border:3px solid var(--accent);border-radius:16px;padding:10px 22px;font-size:28px;font-weight:700}
.stat small{display:block;color:var(--muted);font-size:16px;font-weight:600}
</style></head><body><div id="root"></div><script>
const q=new URLSearchParams(location.search),T=q.get('t')||'',W=location.pathname.split('/').pop();
if(q.get('accent'))document.documentElement.style.setProperty('--accent',q.get('accent'));
const root=document.getElementById('root');let last='',shown=new Set();
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const R=r=>(r>0?'+':'')+Number(r).toFixed(2)+'R';
function render(s){document.body.dataset.dir=s.rtl?'rtl':'ltr';
 if(W==='banner'){const cls=s.r>0?'pos':(s.r<0?'neg':'');const k=JSON.stringify([s.r,s.banner_label]);if(k===last)return;last=k;
  root.innerHTML='<div id="banner"><span class="v '+cls+'">'+R(s.r)+'</span><span class="l">'+esc(s.banner_label)+'</span></div>';}
 else if(W==='ticker'){const k=JSON.stringify(s.ticker);if(k===last)return;last=k;
  const items=(s.ticker.length?s.ticker:['']).map(x=>'<span>'+esc(x)+'</span>').join('');
  root.innerHTML='<div id="ticker"><div class="track" style="--dur:'+Math.max(25,s.ticker.join('').length*0.45)+'s">'+items+'</div></div>';}
 else if(W==='chat'){const k=JSON.stringify(s.chat.map(m=>m.id));if(k===last)return;last=k;
  root.innerHTML='<div id="chat">'+s.chat.slice(-(+q.get('n')||8)).map(m=>'<div class="msg '+m.role+'"><b>'+esc(m.name)+'</b>'+esc(m.text)+'</div>').join('')+'</div>';}
 else if(W==='alerts'){const box=document.getElementById('alerts')||root.appendChild(Object.assign(document.createElement('div'),{id:'alerts'}));
  s.alerts.forEach(a=>{if(shown.has(a.id))return;shown.add(a.id);const d=document.createElement('div');d.className='alert';
   d.innerHTML='<div class="t">'+esc(a.title)+'</div><div class="s">'+esc(a.text)+'</div>';box.innerHTML='';box.appendChild(d);
   setTimeout(()=>{d.classList.add('out');setTimeout(()=>d.remove(),500)},a.ms||7000);});}
 else if(W==='goal'){const g=s.goal;const k=JSON.stringify(g);if(k===last)return;last=k;const p=g.target?Math.min(100,Math.round(g.current/g.target*100)):0;
  root.innerHTML='<div class="card"><h3>'+esc(g.title||'')+'</h3><div class="bar"><i style="width:'+p+'%"></i></div><div class="row"><span>'+g.current+' / '+g.target+'</span><span>'+p+'%</span></div></div>';}
 else if(W==='poll'){const p=s.poll;const k=JSON.stringify(p);if(k===last)return;last=k;if(!p||!p.question){root.innerHTML='';return;}
  const tot=p.votes.reduce((a,b)=>a+b,0)||1;
  root.innerHTML='<div class="card"><h3>'+esc(p.question)+(p.open?'':' ✔')+'</h3>'+p.options.map((o,i)=>'<div class="opt">'+(i+1)+'. '+esc(o)+' — '+p.votes[i]+'<div class="bar"><i style="width:'+Math.round(p.votes[i]/tot*100)+'%"></i></div></div>').join('')+'</div>';}
 else if(W==='stats'||W==='viewers'){const k=JSON.stringify([s.viewers,s.uptime,s.msgs,s.chatters]);if(k===last)return;last=k;
  root.innerHTML=W==='viewers'?'<div class="stat"><div>'+s.viewers+'<small>LIVE</small></div></div>':'<div class="stat"><div>'+s.viewers+'<small>viewers</small></div><div>'+esc(s.uptime)+'<small>uptime</small></div><div>'+s.msgs+'<small>messages</small></div><div>'+s.chatters+'<small>chatters</small></div></div>';}}
async function tick(){try{const r=await fetch('/api/state?t='+encodeURIComponent(T),{cache:'no-store'});if(r.ok)render(await r.json());}catch(e){}}
tick();setInterval(tick,1000);
</script></body></html>"""


def fmt_r(value: float) -> str:
    return f"{value:+.2f}R"


class Overlay:
    def __init__(self, get_cfg, path=None):
        self.get_cfg = get_cfg
        self.path = path or (config.BASE / "overlay_state.json")
        self.state = {
            "r": 0.0, "banner_label": "برآیند روز", "ticker": [], "goal": {"title": "", "current": 0, "target": 0},
            "poll": None, "viewers": 0, "uptime": "0s", "msgs": 0, "chatters": 0, "rtl": True,
        }
        self.chat: deque = deque(maxlen=40)
        self.alerts: deque = deque(maxlen=10)
        self._aid = 0
        self._server = None
        self._dirty = False
        self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for k in ("r", "banner_label", "ticker", "goal", "rtl"):
            if k in saved:
                self.state[k] = saved[k]

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            keep = {k: self.state[k] for k in ("r", "banner_label", "ticker", "goal", "rtl")}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("overlay state not saved: %s", e)

    def set(self, **kw) -> None:
        self.state.update(kw)
        if any(k in kw for k in ("r", "banner_label", "ticker", "goal", "rtl")):
            self.save()

    def add_r(self, delta: float) -> float:
        self.set(r=round(float(self.state["r"]) + delta, 2))
        return self.state["r"]

    def push_chat(self, mid: str, name: str, text: str, role: str = "") -> None:
        self.chat.append({"id": mid, "name": name, "text": text, "role": role})

    def push_alert(self, title: str, text: str, ms: int = 7000) -> None:
        self._aid += 1
        self.alerts.append({"id": f"{int(time.time())}-{self._aid}", "title": title, "text": text, "ms": ms})

    def snapshot(self) -> dict:
        out = dict(self.state)
        out["chat"] = list(self.chat)
        out["alerts"] = list(self.alerts)
        return out

    def urls(self, host: str | None = None) -> dict:
        cfg = self.get_cfg()["overlay"]
        host = host or f"{'localhost' if cfg['host'] in ('0.0.0.0', '127.0.0.1', '::') else cfg['host']}:{cfg['port']}"
        return {w: f"http://{host}/o/{w}?t={cfg['token']}" for w in WIDGETS}

    async def start(self) -> bool:
        cfg = self.get_cfg()["overlay"]
        if not cfg.get("enabled") or self._server:
            return bool(self._server)
        try:
            self._server = await asyncio.start_server(self._client, cfg["host"], int(cfg["port"]))
        except OSError as e:
            log.warning("overlay server failed to start: %s", e)
            return False
        log.info("overlay listening on %s:%s", cfg["host"], cfg["port"])
        return True

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None

    @property
    def running(self) -> bool:
        return self._server is not None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            parts = line.split()
            if len(parts) < 2 or parts[0] != "GET":
                await self._send(writer, 405, b"method not allowed", "text/plain")
                return
            url = urlparse(parts[1])
            token = (parse_qs(url.query).get("t") or [""])[0]
            want = str(self.get_cfg()["overlay"].get("token") or "")
            if url.path == "/health":
                await self._send(writer, 200, b"ok", "text/plain")
            elif not want or not hmac.compare_digest(token.encode(), want.encode()):
                await self._send(writer, 403, b"forbidden", "text/plain")
            elif url.path == "/api/state":
                await self._send(writer, 200, json.dumps(self.snapshot(), ensure_ascii=False).encode(), "application/json")
            elif url.path.startswith("/o/") and url.path[3:] in WIDGETS:
                await self._send(writer, 200, PAGE.encode(), "text/html")
            else:
                await self._send(writer, 404, b"not found", "text/plain")
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, UnicodeError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    async def _send(writer, status: int, body: bytes, ctype: str) -> None:
        names = {200: "OK", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed"}
        head = (f"HTTP/1.1 {status} {names.get(status, 'OK')}\r\nContent-Type: {ctype}; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
                "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n").encode()
        writer.write(head + body)
        await writer.drain()
