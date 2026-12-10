// The site's behaviour. No framework and no build step: this file is served as written.
(function () {
  var root = document.documentElement.dataset.root || "";

  // Theme: the choice is stored; with none stored, the OS preference applies (base.html).
  document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dark = document.documentElement.classList.toggle("dark");
      localStorage.setItem("rustest-theme", dark ? "dark" : "light");
    });
  });

  var still = matchMedia("(prefers-reduced-motion: reduce)").matches;

  // Run something once, when an element first scrolls into view.
  function onSight(el, fn) {
    if (!el) return;
    if (!("IntersectionObserver" in window)) return fn();
    var io = new IntersectionObserver(function (entries) {
      if (entries[0].isIntersecting) { io.disconnect(); fn(); }
    }, { threshold: 0.3 });
    io.observe(el);
  }

  // Home hero: one suite, both runners, at their real wall-clock times. Each square is one
  // test; both lanes fill in the same (seeded, illustrative) order.
  var duel = document.querySelector("[data-duel]");
  if (duel) {
    var n = +duel.dataset.tests, order = [], seed = 7, raf = 0;
    for (var i = 0; i < n; i++) order.push(i);
    for (i = n - 1; i > 0; i--) {
      seed = (seed * 16807) % 2147483647;
      var j = seed % (i + 1), swap = order[i];
      order[i] = order[j]; order[j] = swap;
    }
    var lanes = [].map.call(duel.querySelectorAll("[data-lane]"), function (el) {
      return { el: el, secs: +el.dataset.secs, color: el.dataset.color, canvas: el.querySelector("canvas"), clock: el.querySelector("[data-clock]"), shown: still ? n : 0 };
    });
    var cell = function (l, k) {
      l.g.fillRect(l.x + (k % l.cols) * l.pitch, l.y + Math.floor(k / l.cols) * l.pitch, l.size, l.size);
    };
    // Whole-pixel squares, the largest that fill the lane's width within its CSS height; the
    // canvas then shrinks to the rows it needs.
    var draw = function (l) {
      var c = l.canvas, dpr = devicePixelRatio || 1;
      c.style.height = "";
      var w = c.clientWidth, h = c.clientHeight, rows = n;
      for (l.pitch = Math.max(2, Math.floor(Math.sqrt((w * h) / n))); l.pitch > 2; l.pitch--) {
        l.cols = Math.floor(w / l.pitch);
        rows = Math.ceil(n / l.cols);
        if (rows * l.pitch <= h) break;
      }
      l.cols = Math.floor(w / l.pitch);
      rows = Math.ceil(n / l.cols);
      h = rows * l.pitch;
      c.style.height = h + "px";
      l.size = l.pitch - Math.max(1, Math.round(l.pitch / 4));
      l.x = Math.floor((w - l.cols * l.pitch) / 2);
      l.y = 0;
      c.width = w * dpr; c.height = h * dpr;
      l.g = c.getContext("2d");
      l.g.scale(dpr, dpr);
      l.g.fillStyle = "rgba(255,255,255,0.07)";
      for (var k = 0; k < n; k++) cell(l, k);
      l.g.fillStyle = l.color;
      for (k = 0; k < l.shown; k++) cell(l, order[k]);
    };
    var tick = function (t0) {
      return function frame(now) {
        var t = (now - t0) / 1000, going = false;
        lanes.forEach(function (l) {
          var p = Math.min(1, t / l.secs), k = Math.round(n * p);
          l.g.fillStyle = l.color;
          while (l.shown < k) cell(l, order[l.shown++]);
          l.clock.textContent = (p < 1 ? t : l.secs).toFixed(1) + "s";
          l.el.toggleAttribute("data-done", p >= 1);
          going = going || p < 1;
        });
        if (going) raf = requestAnimationFrame(frame);
      };
    };
    var run = function () {
      cancelAnimationFrame(raf);
      lanes.forEach(function (l) { l.shown = 0; l.el.removeAttribute("data-done"); draw(l); });
      raf = requestAnimationFrame(tick(performance.now()));
    };
    lanes.forEach(function (l) {
      if (still) l.el.setAttribute("data-done", "");
      else l.clock.textContent = "0.0s";
      draw(l);
    });
    addEventListener("resize", function () { lanes.forEach(draw); });
    duel.querySelector("[data-replay]").addEventListener("click", run);
    if (!still) onSight(duel, function () { setTimeout(run, 500); });
  }

  // Speed chart: the toggle flips data-run (both runs' widths are in the markup), and the
  // bars grow in once, when the chart is reached.
  var chart = document.querySelector("[data-chart]");
  if (chart) {
    var picks = chart.querySelectorAll("[data-run-pick]");
    picks.forEach(function (b) {
      b.addEventListener("click", function () {
        chart.dataset.run = b.dataset.runPick;
        picks.forEach(function (o) { o.setAttribute("aria-pressed", String(o === b)); });
      });
    });
    if (!still) {
      chart.dataset.armed = "";
      onSight(chart.querySelector("ol"), function () { requestAnimationFrame(function () { delete chart.dataset.armed; }); });
    }
  }

  // Built-in plugins: the pyproject diff plays once, line by line, when it is reached.
  var diff = document.querySelector("[data-diff]");
  if (diff && !still) {
    var lines = diff.querySelectorAll("[data-on]");
    lines.forEach(function (l) { l.removeAttribute("data-on"); });
    onSight(diff.querySelector("pre"), function () {
      lines.forEach(function (l, i) { setTimeout(function () { l.setAttribute("data-on", ""); }, 300 + i * 380); });
    });
  }

  // uv / pip command boxes: one choice for the whole page, remembered. uv is the default.
  var boxes = document.querySelectorAll("[data-install]");
  function pick(tool) {
    boxes.forEach(function (box) {
      if (!box.querySelector('[data-for="' + tool + '"]')) return;
      box.querySelectorAll("[data-pick]").forEach(function (b) { b.setAttribute("aria-selected", String(b.dataset.pick === tool)); });
      box.querySelectorAll("[data-for]").forEach(function (p) { p.hidden = p.dataset.for !== tool; });
    });
  }
  boxes.forEach(function (box) {
    box.querySelectorAll("[data-pick]").forEach(function (b) {
      b.addEventListener("click", function () { localStorage.setItem("rustest-installer", b.dataset.pick); pick(b.dataset.pick); });
    });
  });
  if (boxes.length && localStorage.getItem("rustest-installer")) pick(localStorage.getItem("rustest-installer"));

  // Mobile navigation.
  var sidebar = document.querySelector("[data-sidebar]");
  document.querySelectorAll("[data-nav-toggle]").forEach(function (btn) {
    btn.addEventListener("click", function () { sidebar && sidebar.classList.toggle("hidden"); });
  });

  // Terminal recordings. Each starts when the reader scrolls it into view: a recording that
  // plays at page load is over before anyone below the fold reaches it.
  var casts = document.querySelectorAll("[data-cast]");
  if (casts.length && window.AsciinemaPlayer) {
    var start = function (el) {
      if (el.dataset.started) return;
      el.dataset.started = "1";
      AsciinemaPlayer.create(root + "casts/" + el.dataset.cast + ".cast", el, {
        autoPlay: true, fit: "width", idleTimeLimit: 1.5,
        terminalFontFamily: "'JetBrains Mono', ui-monospace, monospace", terminalLineHeight: 1.3,
      });
    };
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) { if (e.isIntersecting) { io.unobserve(e.target); start(e.target); } });
      }, { threshold: 0.35 });
      casts.forEach(function (el) { io.observe(el); });
    } else {
      casts.forEach(start);
    }
  }

  // Tab sets: each `####` heading inside one starts a tab.
  document.querySelectorAll("[data-tabset]").forEach(function (set) {
    var bar = document.createElement("div");
    bar.className = "not-prose flex gap-1 border-b border-zinc-200 dark:border-zinc-800";
    bar.setAttribute("role", "tablist");
    var panels = [], current = null;
    Array.prototype.slice.call(set.children).forEach(function (child) {
      if (child.tagName === "H4") {
        current = document.createElement("div");
        current.setAttribute("role", "tabpanel");
        panels.push({ label: child.textContent, panel: current });
        child.remove();
        set.appendChild(current);
      } else if (current) {
        current.appendChild(child);
      }
    });
    var on = "border-oxide-600 text-zinc-950 dark:border-oxide-400 dark:text-white";
    var off = "border-transparent text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-200";
    panels.forEach(function (p, i) {
      var b = document.createElement("button");
      b.type = "button";
      b.setAttribute("role", "tab");
      b.textContent = p.label;
      b.className = "-mb-px border-b-2 px-3 py-2 text-sm font-medium " + (i ? off : on);
      b.addEventListener("click", function () {
        if (p.label === "uv" || p.label === "pip") localStorage.setItem("rustest-installer", p.label);
        panels.forEach(function (q, j) {
          q.panel.hidden = j !== i;
          q.button.className = "-mb-px border-b-2 px-3 py-2 text-sm font-medium " + (j === i ? on : off);
          q.button.setAttribute("aria-selected", String(j === i));
        });
      });
      p.button = b;
      p.panel.hidden = i !== 0;
      bar.appendChild(b);
    });
    set.insertBefore(bar, set.firstChild);
    var saved = localStorage.getItem("rustest-installer");
    panels.forEach(function (p) { if (p.label === saved) p.button.click(); });
  });

  // Copy buttons: on every code block, and on anything marked data-copy.
  function copyButton(getText) {
    var b = document.createElement("button");
    b.type = "button";
    b.textContent = "Copy";
    b.className = "absolute right-2 top-2 rounded px-2 py-1 font-sans text-xs text-zinc-400 opacity-0 transition hover:bg-zinc-800 hover:text-white focus:opacity-100 group-hover:opacity-100";
    b.addEventListener("click", function () {
      navigator.clipboard.writeText(getText()).then(function () {
        b.textContent = "Copied";
        setTimeout(function () { b.textContent = "Copy"; }, 1500);
      });
    });
    return b;
  }
  document.querySelectorAll("article pre").forEach(function (pre) {
    pre.parentElement.classList.add("group", "relative");
    pre.parentElement.appendChild(copyButton(function () { return pre.innerText; }));
  });
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    var src = btn.parentElement.querySelector("[data-copy-source]");
    btn.addEventListener("click", function () {
      navigator.clipboard.writeText(src.textContent).then(function () {
        btn.textContent = "Copied";
        setTimeout(function () { btn.textContent = "Copy"; }, 1500);
      });
    });
  });

  // "On this page": mark the section being read.
  var toc = document.querySelector("[data-toc]");
  if (toc && "IntersectionObserver" in window) {
    var links = {};
    toc.querySelectorAll("a").forEach(function (a) { links[a.getAttribute("href").slice(1)] = a; });
    var active = "text-oxide-700 border-oxide-600 dark:text-oxide-400 dark:border-oxide-400";
    var seen = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        Object.keys(links).forEach(function (id) {
          active.split(" ").forEach(function (c) { links[id].classList.toggle(c, id === e.target.id); });
        });
      });
    }, { rootMargin: "-10% 0px -75% 0px" });
    Object.keys(links).forEach(function (id) {
      var h = document.getElementById(id);
      if (h) seen.observe(h);
    });
  }

  // Search: titles, section headings and API names, from search.json.
  var dialog = document.querySelector("[data-search]");
  var input = document.querySelector("[data-search-input]");
  var results = document.querySelector("[data-search-results]");
  var index = null;
  function openSearch() {
    dialog.showModal();
    input.select();
    if (!index) fetch(root + "search.json").then(function (r) { return r.json(); }).then(function (d) { index = d; render(); });
  }
  function render() {
    var q = input.value.trim().toLowerCase();
    results.innerHTML = "";
    if (!index || !q) return;
    var words = q.split(/\s+/);
    var hits = index.filter(function (e) {
      var hay = (e.title + " " + e.page).toLowerCase();
      return words.every(function (w) { return hay.indexOf(w) !== -1; });
    }).sort(function (a, b) { return (a.title.toLowerCase().indexOf(q) === -1) - (b.title.toLowerCase().indexOf(q) === -1); }).slice(0, 12);
    if (!hits.length) {
      results.innerHTML = '<li class="px-3 py-6 text-center text-sm text-zinc-500">Nothing matches that. Try a flag, a fixture or a page name.</li>';
      return;
    }
    hits.forEach(function (h) {
      var li = document.createElement("li");
      var a = document.createElement("a");
      a.href = root + h.url;
      a.className = "block rounded-lg px-3 py-2 hover:bg-zinc-100 focus:bg-zinc-100 focus:outline-none dark:hover:bg-zinc-800 dark:focus:bg-zinc-800";
      a.innerHTML = '<span class="block text-sm font-medium text-zinc-900 dark:text-zinc-100"></span><span class="block text-xs text-zinc-500"></span>';
      a.firstChild.textContent = h.title;
      a.lastChild.textContent = h.page;
      li.appendChild(a);
      results.appendChild(li);
    });
  }
  if (dialog) {
    document.querySelectorAll("[data-search-open]").forEach(function (b) { b.addEventListener("click", openSearch); });
    input.addEventListener("input", render);
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { var first = results.querySelector("a"); if (first) first.click(); }
    });
    dialog.addEventListener("click", function (e) { if (e.target === dialog) dialog.close(); });
    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openSearch(); }
      else if (e.key === "/" && !/input|textarea/i.test(document.activeElement.tagName)) { e.preventDefault(); openSearch(); }
    });
  }
})();
