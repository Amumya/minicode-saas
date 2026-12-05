"""Small self-contained HTML pages for the SaaS gateway.

The tenant's own minicode UI is served/proxied after login; only auth pages are
rendered by the gateway.
"""

from __future__ import annotations

import html


def auth_page(mode: str = "login", error: str = "", next_url: str = "/") -> str:
    is_signup = mode == "signup"
    title = "注册" if is_signup else "登录"
    other = "login" if is_signup else "signup"
    other_label = "已有账号？登录" if is_signup else "没有账号？注册"
    action = "/signup" if is_signup else "/login"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · minicode SaaS</title>
<style>
  :root {{
    color-scheme: light;
    --bg: #f5f7fb;
    --panel: #ffffff;
    --text: #172033;
    --muted: #667085;
    --border: #e4e7ec;
    --accent: #2563eb;
    --error: #b42318;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: radial-gradient(circle at top left, #e8f0ff, var(--bg) 55%);
    color: var(--text);
    font: 14px/1.6 -apple-system, "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
  }}
  .card {{
    width: min(390px, calc(100vw - 32px));
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 16px; padding: 28px; box-shadow: 0 18px 50px rgb(25 45 90 / 10%);
  }}
  .brand {{ display: flex; align-items: center; gap: 9px; font-weight: 700; margin-bottom: 18px; }}
  .logo {{
    display: grid; place-items: center; width: 30px; height: 30px;
    border-radius: 9px; background: var(--accent); color: #fff;
  }}
  h1 {{ font-size: 21px; margin: 0 0 6px; }}
  .muted {{ color: var(--muted); font-size: 12px; margin: 0 0 20px; }}
  label {{ display: block; font-size: 12px; color: var(--muted); margin: 14px 0 6px; }}
  input {{
    width: 100%; padding: 10px 12px; border: 1px solid var(--border);
    border-radius: 9px; background: #fff; color: var(--text);
  }}
  input:focus {{ outline: 2px solid #bfd3ff; border-color: var(--accent); }}
  button {{
    width: 100%; margin-top: 20px; padding: 11px; border: 0; border-radius: 9px;
    background: var(--accent); color: #fff; font: inherit; font-weight: 600; cursor: pointer;
  }}
  .error {{
    color: var(--error); background: #fef3f2; border: 1px solid #fecdca;
    border-radius: 8px; padding: 9px 11px; font-size: 12px; margin-bottom: 12px;
  }}
  .switch {{ display: block; text-align: center; margin-top: 16px; color: var(--muted); font-size: 12px; }}
  .switch a {{ color: var(--accent); text-decoration: none; }}
</style>
</head>
<body>
  <main class="card">
    <div class="brand"><span class="logo">m</span><span>minicode SaaS</span></div>
    <h1>{title}</h1>
    <p class="muted">每个账号拥有独立工作区与任务历史。</p>
    {f'<div class="error">{html.escape(error)}</div>' if error else ''}
    <form method="post" action="{action}">
      <input type="hidden" name="next" value="{html.escape(next_url, quote=True)}">
      <label for="email">邮箱</label>
      <input id="email" name="email" type="email" autocomplete="email" required>
      <label for="password">密码</label>
      <input id="password" name="password" type="password" autocomplete="{'new-password' if is_signup else 'current-password'}" minlength="8" required>
      <button type="submit">{title}</button>
    </form>
    <a class="switch" href="/{other}{('?next=' + html.escape(next_url, quote=True)) if next_url != '/' else ''}">{other_label}</a>
  </main>
</body>
</html>"""


def error_page(status: int, message: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{status}</title>
<style>body{{font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f7fb;color:#172033}}main{{max-width:520px;padding:28px;background:#fff;border:1px solid #e4e7ec;border-radius:14px}}h1{{margin:0 0 8px;font-size:20px}}p{{color:#667085;margin:0}}</style>
</head><body><main><h1>{status}</h1><p>{html.escape(message)}</p></main></body></html>"""
