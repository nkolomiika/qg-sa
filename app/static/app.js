(function () {
  "use strict";

  function uiText(ru, en) { return document.documentElement.lang === "en" ? en : ru; }

  const avatarInput = document.querySelector('.avatar-form input[type="file"]');
  if (avatarInput) {
    const fileLabel = document.querySelector("[data-file-label]");
    const placeholder = fileLabel.textContent;
    avatarInput.addEventListener("change", () => {
      fileLabel.textContent = avatarInput.files[0]?.name || placeholder;
    });
  }
  const createDialog = document.querySelector("#create-key-dialog");
  if (createDialog) {
    document.querySelector("[data-create-key]").addEventListener("click", () => createDialog.showModal());
    createDialog.querySelector("[data-dismiss]").addEventListener("click", () => createDialog.close());
    createDialog.addEventListener("close", () => createDialog.querySelector("form").reset());
  }
  const copy = document.querySelector("[data-copy-key]");
  if (copy) copy.addEventListener("click", async () => {
    const field = document.getElementById("new-key");
    try {
      await navigator.clipboard.writeText(field.value);
      copy.textContent = copy.dataset.copied;
    } catch { field.select(); }
  });

  /* ---------- Toasts ---------- */
  var toasts = document.getElementById("toasts");
  function toast(message, kind, ttl, title) {
    if (!toasts || !message) return;
    var el = document.createElement("div");
    el.className = "toast toast-" + (kind || "error");
    el.setAttribute("role", "status");
    if (title) {
      var h = document.createElement("div"); h.className = "toast-title"; h.textContent = title; el.appendChild(h);
    }
    var body = document.createElement("div"); body.textContent = message; el.appendChild(body);
    var close = document.createElement("button");
    close.type = "button"; close.className = "toast-close"; close.setAttribute("aria-label", uiText("Закрыть", "Close"));
    close.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
    el.appendChild(close);
    toasts.appendChild(el);
    var t = ttl === 0 ? null : setTimeout(hide, ttl || 10000);
    el.addEventListener("click", hide);
    function hide() {
      clearTimeout(t);
      el.classList.add("is-leaving");
      setTimeout(function () { el.remove(); }, 200);
    }
  }
  if (window.__flash) toast(window.__flash.message, window.__flash.kind);
  if (window.__verdict) toast(window.__verdict.reason, window.__verdict.blocked ? "blocked" : "ok", 0, window.__verdict.title);
  window.toast = toast;

  /* ---------- Recent searches ---------- */
  var RECENT_KEY = "qg-sa.recent";
  var RECENT_MAX = 10;
  var X_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  function loadRecent() {
    try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); } catch (e) { return []; }
  }
  function storeRecent(list) {
    try { localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, RECENT_MAX))); } catch (e) { /* no storage */ }
  }
  function saveRecent(version) {
    if (!version) return;
    var list = loadRecent().filter(function (r) { return r.v && r.v !== version && !r.t; });
    list.unshift({ v: version });
    storeRecent(list);
  }
  /* Кнопка «Найти»: спиннер на время запроса */
  var LOADING_TIMEOUT_MS = 120000;   // страховка: не крутим бесконечно
  var loadingTimer = null;
  function setLoading(on) {
    clearTimeout(loadingTimer);
    document.querySelectorAll("[data-submit]").forEach(function (btn) {
      btn.classList.toggle("is-loading", on);
      btn.disabled = on;
    });
    if (on) loadingTimer = setTimeout(function () { setLoading(false); }, LOADING_TIMEOUT_MS);
  }
  document.querySelectorAll("[data-search-form]").forEach(function (form) {
    const field = form.elements.version;
    const list = form.querySelector('[role="listbox"]');
    let timer, controller, selected = -1;

    function closeSuggestions() {
      clearTimeout(timer);
      if (controller) controller.abort();
      selected = -1;
      field.removeAttribute("aria-activedescendant");
      field.setAttribute("aria-expanded", "false");
      list.hidden = true;
      list.replaceChildren();
    }
    function highlight(index) {
      selected = index;
      for (const [i, row] of Array.from(list.children).entries()) {
        row.setAttribute("aria-selected", String(i === index));
      }
      field.setAttribute("aria-activedescendant", list.children[index].id);
    }
    function pick(option) {
      field.value = option.dataset.code;
      closeSuggestions();
    }
    field.addEventListener("input", () => {
      closeSuggestions();
      const query = field.value.trim();
      if (!query) return;
      timer = setTimeout(async () => {
        controller = new AbortController();
        const signal = controller.signal;
        try {
          const url = (window.BASE || "") + "/product-codes?limit=5&q=" + encodeURIComponent(query);
          const response = await fetch(url, { signal });
          if (!response.ok) return;
          const products = await response.json();
          if (signal.aborted || document.activeElement !== field || !products.length) return;
          products.forEach(({code, name}, index) => {
            const row = document.createElement("div");
            row.id = "product-option-" + index;
            row.dataset.code = code;
            row.setAttribute("role", "option");
            row.setAttribute("aria-selected", "false");
            const title = document.createElement("strong");
            title.textContent = name;
            const subtitle = document.createElement("small");
            subtitle.textContent = code;
            row.append(title, subtitle);
            list.append(row);
          });
          list.hidden = false;
          field.setAttribute("aria-expanded", "true");
        } catch { /* Free text search remains available if the catalog is offline. */ }
      }, 150);
    });
    list.addEventListener("mousedown", event => event.preventDefault());
    list.addEventListener("click", event => {
      const row = event.target.closest('[role="option"]');
      if (row) pick(row);
    });
    form.addEventListener("focusout", event => {
      if (!form.contains(event.relatedTarget)) closeSuggestions();
    });
    field.addEventListener("keydown", event => {
      if (event.isComposing) return;
      if (event.key === "Escape" || event.key === "Tab") closeSuggestions();
      if (list.hidden) return;
      const count = list.children.length;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const next = event.key === "ArrowDown" ? selected + 1 : (selected < 0 ? count - 1 : selected - 1);
        highlight((next + count) % count);
      } else if (event.key === "Enter" && selected >= 0) {
        event.preventDefault();
        pick(list.children[selected]);
      }
    });
    form.addEventListener("submit", function () {
      closeSuggestions();
      setLoading(true);
      saveRecent(form.version.value.trim());
    });
  });
  // Возврат на страницу кнопкой «Назад» (страница из кэша браузера) — сбрасываем спиннер
  window.addEventListener("pageshow", function () { setLoading(false); });
  // Загрузку остановили (Esc / крестик в браузере) — тоже сбрасываем
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") setLoading(false); });

  var recentBox = document.querySelector("[data-recent]");
  function renderRecent() {
    if (!recentBox) return;
    // старые записи формата {тикер, версия} больше не используются
    var list = loadRecent().filter(function (r) { return r.v && !r.t; });
    recentBox.innerHTML = "";
    recentBox.hidden = list.length === 0;
    list.forEach(function (r, idx) {
      var a = document.createElement("a");
      a.className = "chip chip-recent";
      a.href = (window.BASE || "") + "/search?version=" + encodeURIComponent(r.v) + "&page=1&per_page=20";
      var b = document.createElement("b"); b.textContent = r.v; b.title = r.v; a.appendChild(b);
      var x = document.createElement("button");
      x.type = "button"; x.className = "chip-remove"; x.innerHTML = X_ICON;
      x.setAttribute("aria-label", uiText("Удалить", "Remove"));
      x.addEventListener("click", function (e) {
        e.preventDefault(); e.stopPropagation();
        var cur = loadRecent().filter(function (r) { return r.v && !r.t; });
        cur.splice(idx, 1); storeRecent(cur); renderRecent();
      });
      a.appendChild(x);
      recentBox.appendChild(a);
    });
  }
  renderRecent();

  var overview = document.querySelector("[data-load-overview]");
  if (overview) {
    var link = overview.querySelector("[data-overview-link]");
    var status = overview.querySelector("[data-overview-status]");
    link.hidden = true;
    status.textContent = uiText("Загружаем результаты АЗ…", "Loading assessments…");
    fetch(link.href).then(function (response) {
      if (!response.ok) throw new Error();
      return response.text();
    }).then(function (html) {
      var section = new DOMParser().parseFromString(html, "text/html").getElementById("products");
      if (!section || section.hasAttribute("data-load-overview")) throw new Error();
      overview.replaceWith(section);
    }).catch(function () {
      status.textContent = uiText("Не удалось загрузить результаты АЗ.", "Could not load assessments.");
      link.hidden = false;
      link.textContent = uiText("Повторить загрузку", "Retry");
    });
  }

  /* ---------- User menu ---------- */
  var menu = document.querySelector("[data-user-menu]");
  if (menu) {
    var toggle = menu.querySelector("[data-user-toggle]");
    var dd = menu.querySelector("[data-user-dropdown]");
    function setOpen(open) { dd.hidden = !open; toggle.setAttribute("aria-expanded", open ? "true" : "false"); }
    toggle.addEventListener("click", function (e) { e.stopPropagation(); setOpen(dd.hidden); });
    document.addEventListener("click", function (e) { if (!menu.contains(e.target)) setOpen(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") setOpen(false); });
  }

  /* ---------- Раскрытие задач STS ---------- */
  // Задачи STS — строки той же таблицы с data-parent="<ключ APPSEC>", поэтому
  // колонки совпадают с колонками APPSEC.
  var table = document.querySelector("[data-table]");
  var tbody = table ? table.tBodies[0] : null;
  function childRows(tr) {
    var out = [], key = tr.getAttribute("data-key"), next = tr.nextElementSibling;
    while (next && next.getAttribute("data-parent") === key) { out.push(next); next = next.nextElementSibling; }
    return out;
  }
  var EXPAND_MS = 240;
  var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function setExpanded(tr, open) {
    var btn = tr.querySelector("[data-toggle]");
    var rows = childRows(tr);
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");

    // прерываем предыдущую анимацию этой группы (быстрые повторные клики)
    clearTimeout(tr._hideTimer);
    var cells = [];
    rows.forEach(function (r) {
      Array.prototype.forEach.call(r.querySelectorAll(".sts-cell"), function (c) {
        if (c.getAnimations) c.getAnimations().forEach(function (an) { an.cancel(); });
        c.style.cssText = "";   // остатки прерванного сворачивания
        cells.push(c);
      });
    });

    if (reduceMotion || !Element.prototype.animate) {
      rows.forEach(function (r) { r.hidden = !open; });
      return;
    }
    if (open) rows.forEach(function (r) { r.hidden = false; });
    // высота каждой ячейки: 0 <-> полная, с плавным появлением
    // высота и вертикальные отступы ячейки: 0 <-> полные, с плавным появлением
    cells.forEach(function (c) {
      var cs = getComputedStyle(c);
      var full = { height: c.getBoundingClientRect().height + "px",
                   paddingTop: cs.paddingTop, paddingBottom: cs.paddingBottom, opacity: 1 };
      var zero = { height: "0px", paddingTop: "0px", paddingBottom: "0px", opacity: 0 };
      c.animate(open ? [zero, full] : [full, zero],
                { duration: EXPAND_MS, easing: "cubic-bezier(.2,.7,.2,1)" });
    });
    if (!open) {
      // скрываем строки, когда схлопнулись; на время анимации держим высоту 0
      cells.forEach(function (c) { c.style.cssText = "height:0;padding-top:0;padding-bottom:0;opacity:0"; });
      tr._hideTimer = setTimeout(function () {
        rows.forEach(function (r) { r.hidden = true; });
        cells.forEach(function (c) { c.style.cssText = ""; });
      }, EXPAND_MS);
    }
  }
  function toggleRow(tr) {
    var btn = tr.querySelector("[data-toggle]");
    setExpanded(tr, !(btn && btn.getAttribute("aria-expanded") === "true"));
  }
  if (table) {
    tbody.addEventListener("click", function (event) {
      var row = event.target.closest("tr[data-row]");
      if (row && (!event.target.closest("a, button") || event.target.closest("[data-toggle]"))) toggleRow(row);
    });
    var headers = Array.from(table.querySelectorAll("thead th[data-sort]"));
    var originalRows = Array.from(tbody.querySelectorAll("tr[data-row]"));
    var sortRows = function () {
      var header = headers.find(function (th) { return th.hasAttribute("aria-sort"); });
      var groups = originalRows.map(function (row) { return { row: row, children: childRows(row) }; });
      if (header) {
        var direction = header.getAttribute("aria-sort") === "ascending" ? 1 : -1;
        groups.sort(function (a, b) {
          return direction * cell(a.row, header.cellIndex).localeCompare(cell(b.row, header.cellIndex), document.documentElement.lang, { numeric: true, sensitivity: "base" });
        });
      }
      groups.forEach(function (group) {
        tbody.append(group.row, ...group.children);
      });
    };
    headers.forEach(function (header) {
      header.addEventListener("click", function () {
        var current = header.getAttribute("aria-sort");
        headers.forEach(function (th) { th.removeAttribute("aria-sort"); });
        if (current !== "descending") header.setAttribute("aria-sort", current ? "descending" : "ascending");
        sortRows();
      });
    });
  }

  document.addEventListener("click", async function (event) {
    var link = event.target.closest("[data-load-more]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    if (link.getAttribute("aria-disabled") === "true") return;
    var card = link.closest("[data-paged-table]");
    var footer = link.closest(".tasks-pagination");
    var label = link.textContent;
    var focusButton = document.activeElement === link;
    link.setAttribute("aria-disabled", "true");
    card.setAttribute("aria-busy", "true");
    link.textContent = uiText("Загружаем…", "Loading…");
    try {
      var response = await fetch(link.href, {headers: {"X-QG-Append": "1"}});
      if (!response.ok) throw new Error();
      var page = new DOMParser().parseFromString(await response.text(), "text/html");
      var next = page.querySelector("[data-paged-table]");
      if (!next) throw new Error();
      var body = card.querySelector("tbody");
      var known = new Set(Array.from(body.querySelectorAll("tr[data-key]"), function (row) { return row.dataset.key; }));
      var appendGroup = false;
      next.querySelectorAll("tbody > tr").forEach(function (row) {
        if (row.hasAttribute("data-key")) {
          appendGroup = !known.has(row.dataset.key);
          known.add(row.dataset.key);
        }
        if (appendGroup) {
          body.append(row);
          if (table && row.hasAttribute("data-row")) originalRows.push(row);
        }
      });
      if (table && headers.some(function (th) { return th.hasAttribute("aria-sort"); })) sortRows();
      var nextFooter = next.querySelector(".tasks-pagination");
      footer.replaceWith(nextFooter);
      if (focusButton) (nextFooter.querySelector("a") || nextFooter.querySelector("[role=status]")).focus({preventScroll: true});
    } catch {
      link.removeAttribute("aria-disabled");
      link.textContent = label;
      toast(uiText("Не удалось загрузить строки. Попробуйте ещё раз.", "Could not load rows. Try again."));
    } finally {
      card.removeAttribute("aria-busy");
    }
  });
  function cell(tr, idx) {
    var td = tr.cells[idx];
    return (td.getAttribute("data-value") || td.textContent).trim();
  }
})();