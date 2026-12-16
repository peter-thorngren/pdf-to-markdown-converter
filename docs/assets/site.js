// pdfmd docs: theme toggle, mobile navigation, copy buttons. No dependencies.
(function () {
  var root = document.documentElement;
  var stored = null;
  try { stored = localStorage.getItem("pdfmd-theme"); } catch (e) { /* file:// may block storage */ }
  if (stored) root.setAttribute("data-theme", stored);

  function currentTheme() {
    var t = root.getAttribute("data-theme");
    if (t) return t;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  document.addEventListener("DOMContentLoaded", function () {
    var themeBtn = document.getElementById("theme-toggle");
    function label() {
      var dark = currentTheme() === "dark";
      themeBtn.textContent = dark ? "☀ Light" : "☾ Dark";
      themeBtn.setAttribute("aria-pressed", dark ? "true" : "false");
    }
    if (themeBtn) {
      label();
      themeBtn.addEventListener("click", function () {
        var next = currentTheme() === "dark" ? "light" : "dark";
        root.setAttribute("data-theme", next);
        try { localStorage.setItem("pdfmd-theme", next); } catch (e) { /* ignore */ }
        label();
      });
    }

    var navBtn = document.getElementById("nav-toggle");
    var nav = document.getElementById("sidebar");
    if (navBtn && nav) {
      navBtn.addEventListener("click", function () {
        var open = nav.classList.toggle("open");
        navBtn.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }

    document.querySelectorAll("pre > code").forEach(function (code) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "icon-btn copy-btn";
      btn.textContent = "Copy";
      btn.setAttribute("aria-label", "Copy code to clipboard");
      btn.addEventListener("click", function () {
        var text = code.innerText;
        function done(ok) {
          btn.textContent = ok ? "Copied" : "Press Ctrl+C";
          setTimeout(function () { btn.textContent = "Copy"; }, 1500);
        }
        if (navigator.clipboard && window.isSecureContext) {
          navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); });
        } else {
          var range = document.createRange();
          range.selectNodeContents(code);
          var sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          var ok = false;
          try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
          done(ok);
        }
      });
      code.parentNode.appendChild(btn);
    });
  });
})();
