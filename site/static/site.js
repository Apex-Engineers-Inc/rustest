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

  // Home hero: the field of node ids. Layers drift at their own depth as the page scrolls and
  // the pointer moves; a green copy sweeps across once ("the run"), then follows the pointer.
  var hero = document.querySelector("[data-hero]");
  var field = hero && hero.querySelector("[data-field]");
  if (field && !still) {
    var base = field.querySelector("[data-layers]");
    var passed = function () {
      var c = base.cloneNode(true);
      c.removeAttribute("data-layers");
      c.querySelectorAll("p").forEach(function (p) {
        p.style.color = "#4fd1bb";
        p.style.textShadow = "0 0 10px rgb(79 209 187 / 0.7)";
      });
      field.appendChild(c);
      return c;
    };
    var setMask = function (el, mask) { el.style.maskImage = mask; el.style.webkitMaskImage = mask; };

    var sweep = passed();
    var t0 = performance.now();
    (function frame(now) {
      var t = Math.min(1, (now - t0) / 2800), s = -15 + 135 * t * t * (3 - 2 * t);
      setMask(sweep, "linear-gradient(105deg, #000 " + s + "%, transparent " + (s + 12) + "%)");
      if (t < 1) return requestAnimationFrame(frame);
      sweep.style.transition = "opacity 1.6s ease";
      sweep.style.opacity = "0";
      setTimeout(function () { sweep.remove(); }, 1700);
    })(t0);

    var lens = passed();
    lens.style.transition = "opacity .4s ease";
    lens.style.opacity = "0";
    setMask(lens, "radial-gradient(240px circle at var(--lx) var(--ly), #000 25%, transparent)");

    var px = 0, py = 0, queued = false;
    var place = function () {
      queued = false;
      field.querySelectorAll("[data-depth]").forEach(function (p) {
        var d = +p.dataset.depth;
        p.style.transform = "translate3d(" + px * d * -40 + "px," + (scrollY * (0.6 - d) + py * d * -30) + "px,0)";
      });
    };
    var queue = function () { if (!queued) { queued = true; requestAnimationFrame(place); } };
    addEventListener("scroll", queue, { passive: true });
    hero.addEventListener("pointermove", function (e) {
      var r = hero.getBoundingClientRect();
      px = (e.clientX - r.left) / r.width - 0.5;
      py = (e.clientY - r.top) / r.height - 0.5;
      lens.style.setProperty("--lx", e.clientX - r.left + "px");
      lens.style.setProperty("--ly", e.clientY - r.top + "px");
      lens.style.opacity = "1";
      queue();
    });
    hero.addEventListener("pointerleave", function () { lens.style.opacity = "0"; });
    place();
  }

  // Cards that lean toward the pointer, with a glow under it.
  document.querySelectorAll("[data-tilt]").forEach(function (el) {
    el.addEventListener("pointermove", function (e) {
      var r = el.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
      el.style.setProperty("--mx", x * 100 + "%");
      el.style.setProperty("--my", y * 100 + "%");
      if (!still) {
        el.style.setProperty("--rx", (0.5 - y) * 8 + "deg");
        el.style.setProperty("--ry", (x - 0.5) * 10 + "deg");
      }
    });
    el.addEventListener("pointerleave", function () {
      el.style.setProperty("--rx", "0deg");
      el.style.setProperty("--ry", "0deg");
    });
  });

  // Run something once, when an element first scrolls into view.
  function onSight(el, fn) {
    if (!el) return;
    if (still || !("IntersectionObserver" in window)) return fn(true);
    var io = new IntersectionObserver(function (entries) {
      if (entries[0].isIntersecting) { io.disconnect(); fn(false); }
    }, { threshold: 0.3 });
    io.observe(el);
  }

  // Speed tiles: the bars start empty and fill when the grid is reached (home.html).
  var race = document.querySelector("[data-race]");
  if (race && !still) {
    race.dataset.state = "armed";
    onSight(race.querySelector("ol"), function () {
      requestAnimationFrame(function () { race.dataset.state = "run"; });
    });
  }

  // Built-in plugins: each pytest plugin is struck through as its rustest equivalent checks in.
  var stack = document.querySelector("[data-stack]");
  if (stack) {
    var checks = stack.querySelectorAll("[data-check]");
    if (!still) checks.forEach(function (c) { c.dataset.pending = ""; });
    onSight(stack, function (now) {
      checks.forEach(function (c, i) {
        setTimeout(function () {
          c.removeAttribute("data-pending");
          stack.querySelector('[data-step="' + c.dataset.check + '"]').dataset.on = "";
        }, now ? 0 : 400 + i * 450);
      });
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
