/* 社工工作台 · 落地页交互
   只做三件小事：复制终端文本、年份、导航高亮。没有依赖。 */
(() => {
  "use strict";

  /* ---------- 1. 复制 ---------- */
  const readTarget = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return "";
    const rows = el.querySelectorAll(".t-line");
    if (rows.length) {
      return [...rows]
        .map((r) => {
          const label = r.querySelector(".t-label");
          if (!label) return r.textContent.replace(/[ \t]+/g, " ").trim();
          const value = r.querySelector(".t-ok");
          const l = label.textContent.trim();
          const v = value ? value.textContent.trim() : "";
          return v ? `${l}  ${v}` : l;
        })
        .join("\n");
    }
    return el.textContent.trim();
  };

  const writeClipboard = async (text) => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) {
      /* 继续走兜底 */
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;left:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (e) {
      ok = false;
    }
    ta.remove();
    return ok;
  };

  document.querySelectorAll("[data-copy]").forEach((btn) => {
    const label = btn.textContent;
    btn.addEventListener("click", async () => {
      const text = readTarget(btn.dataset.copy);
      if (!text) return;
      const ok = await writeClipboard(text);
      btn.textContent = ok ? "已复制" : "复制失败";
      btn.classList.toggle("is-done", ok);
      window.setTimeout(() => {
        btn.textContent = label;
        btn.classList.remove("is-done");
      }, 1600);
    });
  });

  /* ---------- 2. 年份 ---------- */
  const year = document.getElementById("year");
  if (year) year.textContent = String(new Date().getFullYear());

  /* ---------- 3. 导航高亮 ---------- */
  const links = [...document.querySelectorAll(".nav a[href^='#']")];
  if (links.length && "IntersectionObserver" in window) {
    const byId = new Map();
    links.forEach((a) => {
      const target = document.querySelector(a.getAttribute("href"));
      if (target) byId.set(target, a);
    });
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          links.forEach((a) => a.classList.remove("is-here"));
          const link = byId.get(entry.target);
          if (link) link.classList.add("is-here");
        });
      },
      { rootMargin: "-45% 0px -50% 0px", threshold: 0 }
    );
    byId.forEach((_, section) => io.observe(section));
  }
})();
