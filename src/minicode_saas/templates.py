"""Self-contained HTML pages for the SaaS gateway."""

from __future__ import annotations

import html

PAGE_STYLE = """
  :root {
    color-scheme: light;
    --bg: #f5f7fb; --panel: #fff; --text: #172033; --muted: #667085;
    --border: #e4e7ec; --accent: #2563eb; --error: #b42318; --warn: #b45309;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: grid; place-items: center;
    background: radial-gradient(circle at top left, #e8f0ff, var(--bg) 55%);
    color: var(--text);
    font: 14px/1.6 -apple-system, "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
  }
  .card {
    width: min(480px, calc(100vw - 32px)); background: var(--panel);
    border: 1px solid var(--border); border-radius: 16px; padding: 28px;
    box-shadow: 0 18px 50px rgb(25 45 90 / 10%);
  }
  .card.wide { width: min(1100px, calc(100vw - 32px)); }
  .brand { display: flex; align-items: center; gap: 9px; font-weight: 700; margin-bottom: 18px; }
  .logo {
    display: grid; place-items: center; width: 30px; height: 30px;
    border-radius: 9px; background: var(--accent); color: #fff;
  }
  h1 { font-size: 21px; margin: 0 0 6px; }
  .muted { color: var(--muted); font-size: 12px; margin: 0 0 20px; }
  label { display: block; font-size: 12px; color: var(--muted); margin: 14px 0 6px; }
  input {
    width: 100%; padding: 10px 12px; border: 1px solid var(--border);
    border-radius: 9px; background: #fff; color: var(--text);
  }
  input:focus { outline: 2px solid #bfd3ff; border-color: var(--accent); }
  button, .button {
    display: inline-block; padding: 10px 13px; border: 0; border-radius: 9px;
    background: var(--accent); color: #fff; font: inherit; font-weight: 600;
    cursor: pointer; text-decoration: none;
  }
  button.secondary, .button.secondary { background: #e9eef7; color: var(--text); }
  button.danger { background: #fef3f2; color: var(--error); }
  button.full { width: 100%; margin-top: 20px; padding: 11px; }
  .error {
    color: var(--error); background: #fef3f2; border: 1px solid #fecdca;
    border-radius: 8px; padding: 9px 11px; font-size: 12px; margin-bottom: 12px;
  }
  .notice {
    color: var(--warn); background: #fffaeb; border: 1px solid #fedf89;
    border-radius: 8px; padding: 10px 12px; font-size: 12px; margin: 0 0 18px;
  }
  .switch { display: block; text-align: center; margin-top: 16px; color: var(--muted); font-size: 12px; }
  .switch a { color: var(--accent); text-decoration: none; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); font-weight: 600; }
  .actions { display: flex; gap: 6px; flex-wrap: wrap; }
  .actions form { margin: 0; }
  .tag { display: inline-block; padding: 1px 7px; border-radius: 999px; background: #eef2ff; color: #3730a3; }
"""


def _shell(title: str, body: str, wide: bool = False) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · minicode SaaS</title>
<style>{PAGE_STYLE}</style>
</head>
<body>
  <main class="card{' wide' if wide else ''}">
    <div class="brand"><span class="logo">m</span><span>minicode SaaS</span></div>
    {body}
  </main>
</body>
</html>"""


def auth_page(
    mode: str = "login",
    error: str = "",
    next_url: str = "/",
    notice: str = "",
) -> str:
    is_signup = mode == "signup"
    title = "注册" if is_signup else "登录"
    other = "login" if is_signup else "signup"
    other_label = "已有账号？登录" if is_signup else "没有账号？注册"
    action = "/signup" if is_signup else "/login"
    notice_html = f'<div class="notice">{html.escape(notice)}</div>' if notice else ""
    body = f"""
    <h1>{title}</h1>
    <p class="muted">每个账号拥有独立工作区、模型 key 与任务历史。</p>
    {notice_html}
    {f'<div class="error">{html.escape(error)}</div>' if error else ''}
    <form method="post" action="{action}">
      <input type="hidden" name="next" value="{html.escape(next_url, quote=True)}">
      <label for="email">邮箱</label>
      <input id="email" name="email" type="email" autocomplete="email" required>
      <label for="password">密码</label>
      <input id="password" name="password" type="password" autocomplete="{'new-password' if is_signup else 'current-password'}" minlength="8" required>
      <button class="full" type="submit">{title}</button>
    </form>
    <a class="switch" href="/{other}{('?next=' + html.escape(next_url, quote=True)) if next_url != '/' else ''}">{other_label}</a>
    """
    return _shell(title, body)


def account_page(
    email: str,
    has_key: bool,
    masked_key: str,
    error: str = "",
    saved: bool = False,
) -> str:
    key_state = (
        f'<p class="muted">当前已配置：<span class="tag">{html.escape(masked_key)}</span></p>'
        if has_key else
        '<p class="notice">还没有配置自己的模型 key。未配置时会使用平台演示 key，可能随时停用。</p>'
    )
    saved_html = '<div class="notice">保存成功。下次启动租户时会使用新 key。</div>' if saved else ""
    body = f"""
    <h1>账户设置</h1>
    <p class="muted">{html.escape(email)}</p>
    {saved_html}
    {f'<div class="error">{html.escape(error)}</div>' if error else ''}
    {key_state}
    <form method="post" action="/account/api-key">
      <label for="api_key">DeepSeek / Anthropic 兼容 API Key</label>
      <input id="api_key" name="api_key" type="password" autocomplete="off" placeholder="sk-...">
      <button class="full" type="submit">保存模型 key</button>
    </form>
    <form method="post" action="/account/api-key/delete">
      <button class="full danger" type="submit">删除我的模型 key</button>
    </form>
    <a class="switch" href="/">返回应用</a>
    """
    return _shell("账户设置", body)


def admin_page(rows, admin_user: str = "admin") -> str:
    table_rows = []
    for row in rows:
        table_rows.append(f"""
        <tr>
          <td>{row.user_id}</td>
          <td>{html.escape(row.email)}</td>
          <td><span class="tag">{html.escape(row.status)}</span></td>
          <td>{html.escape(row.container_name)}</td>
          <td>{row.last_active_at}</td>
          <td>
            <div class="actions">
              <form method="post" action="/admin/tenants/{row.user_id}/start"><button class="secondary" type="submit">启动</button></form>
              <form method="post" action="/admin/tenants/{row.user_id}/stop"><button class="secondary" type="submit">停止</button></form>
              <form method="post" action="/admin/tenants/{row.user_id}/delete" onsubmit="return confirm('删除这个租户容器和数据卷？')"><button class="danger" type="submit">删除</button></form>
            </div>
          </td>
        </tr>""")
    body = f"""
    <h1>管理后台</h1>
    <p class="muted">登录身份：{html.escape(admin_user)}</p>
    <table>
      <thead><tr><th>ID</th><th>邮箱</th><th>状态</th><th>容器</th><th>最近活跃</th><th>操作</th></tr></thead>
      <tbody>{''.join(table_rows) or '<tr><td colspan="6">暂无租户</td></tr>'}</tbody>
    </table>
    <a class="switch" href="/">返回应用</a>
    """
    return _shell("管理后台", body, wide=True)


def error_page(status: int, message: str) -> str:
    body = f"<h1>{status}</h1><p class='muted'>{html.escape(message)}</p>"
    return _shell(f"错误 {status}", body)
