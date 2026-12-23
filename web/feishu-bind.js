// 飞书卡片内嵌落地：首屏处理 ?feishu_bind=<token> 参数。
// 登录态（localStorage 有 sw_token）下轮询一次即发 /sw-api/api/feishu/bind 完成绑定，
// 并清掉 URL 参数、落到 #/settings/credentials。
// 非 module、普通同步脚本（index.html 里紧跟其它 <script> 之后加载），时序与原先的内联版本一致。
(function () {
  var qs = new URLSearchParams(location.search);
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
