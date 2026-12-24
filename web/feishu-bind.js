// 飞书卡片内嵌落地：
// 1) 首屏处理 ?feishu_login=<ticket> 一键免登直达（立即从地址栏抹除票据，保留 hash 目标页）；
// 2) 首屏处理 ?feishu_bind=<token> 参数（轮询 sw_token 后发绑定，落到 #/settings/credentials）。
// 非 module、普通同步脚本（index.html 里紧跟其它 <script> 之后加载），时序与原先的内联版本一致。
(function () {
  var qs = new URLSearchParams(location.search);
  var loginTok = (qs.get('feishu_login') || '').trim();
  if (loginTok) {
    qs.delete('feishu_login');
    var cleanRest = qs.toString();
    try {
      history.replaceState(null, '', location.pathname + (cleanRest ? '?' + cleanRest : '') + location.hash);
    } catch (e) {}
    window.__feishuLoginPromise = fetch('/sw-api/api/feishu/login-by-token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: loginTok })
    }).then(function (r) {
      return r.json().then(function (d) { return { ok: r.ok, d: d }; });
    }).then(function (res) {
      if (res.ok && res.d && res.d.ok && res.d.token) {
        try { localStorage.setItem('sw_token', res.d.token); } catch (e) {}
        return res.d.token;
      }
      window.__feishuLoginNotice = (res.d && (res.d.detail || res.d.message)) || '免登链接已过期，请使用账号密码登录';
      return '';
    }).catch(function () {
      window.__feishuLoginNotice = '免登链接校验失败，请使用账号密码登录';
      return '';
    });
  }
  var bindTok = (qs.get('feishu_bind') || '').trim();
  if (!bindTok) return;
  window.__feishuBindHandled = true;
  var done = false;
  function tryBind() {
    if (done) return;
    var swTok = '';
    try { swTok = localStorage.getItem('sw_token') || ''; } catch (e) {}
    if (!swTok) return;
    done = true;
    fetch('/sw-api/api/feishu/bind', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'x-token': swTok },
      body: JSON.stringify({ token: bindTok })
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        qs.delete('feishu_bind');
        var rest = qs.toString();
        history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + '#/settings/credentials');
        if (res.ok && res.d && res.d.ok) {
          if (typeof toast === 'function') toast('飞书账号绑定成功！', 'ok');
          location.hash = '#/settings/credentials';
          if (typeof route === 'function') route();
        } else {
          var msg = (res.d && (res.d.detail || res.d.message)) || '飞书账号绑定失败';
          if (typeof toast === 'function') toast(msg, 'err');
        }
      }).catch(function () { done = false; });
  }
  tryBind();
  var attempts = 0;
  var MAX_ATTEMPTS = 100; // 600ms × 100 ≈ 60 秒，未登录时不再永久空转
  var timer = setInterval(function () {
    if (done) { clearInterval(timer); return; }
    attempts += 1;
    if (attempts > MAX_ATTEMPTS) { clearInterval(timer); return; }
    tryBind();
    if (done) clearInterval(timer);
  }, 600);
})();
