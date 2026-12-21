(() => {
  "use strict";

  const STARTERS = [
    "What is my monthly spend per currency?",
    "What active subscriptions do I have?",
    "What payments are due in the next 30 days?",
    "Which subscriptions look stale?",
  ];

  const EMAIL_TYPES = [
    "receipt",
    "renewal_reminder",
    "trial_ending",
    "payment_failed",
    "refund",
    "cancellation",
    "price_change",
  ];

  const FREQUENCIES = ["weekly", "monthly", "quarterly", "yearly", "one_time", "unknown"];

  const state = {
    subscriptions: [],
    statusFilter: "",
    search: "",
    sortKey: "display_name",
    sortDir: 1,
    upcomingDays: 30,
    currencies: [],
    insights: null,
    aiBrief: null,
    aiBriefBusy: false,
    reviewItems: [],
    showResolved: false,
    chatMessages: [],
    chatBusy: false,
    activeTab: "subscriptions",
  };

  const $ = (id) => document.getElementById(id);

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else if (v === true) node.setAttribute(k, "");
      else node.setAttribute(k, String(v));
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  function toast(message, kind = "ok") {
    const host = $("toast-host");
    const item = el("div", { class: `toast toast-${kind}`, text: message });
    host.append(item);
    setTimeout(() => item.remove(), 3800);
  }

  function getAsOf() {
    return $("use-custom-date").checked ? $("custom-date").value || null : null;
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const body = await res.json();
        if (body && body.detail) detail = body.detail;
      } catch {
        // fallback to statusText
      }
      throw new Error(`API ${res.status}: ${detail}`);
    }
    return res.json();
  }

  async function checkHealth() {
    const pill = $("api-status");
    const label = $("api-status-text");
    try {
      await api("/health");
      pill.className = "api-status ok";
      label.textContent = "Connected";
    } catch {
      pill.className = "api-status err";
      label.textContent = "Offline";
    }
  }

  async function refreshAll() {
    try {
      const asOf = getAsOf();
      const qs = (params) => {
        const sp = new URLSearchParams();
        for (const [k, v] of Object.entries(params)) {
          if (v !== null && v !== undefined && v !== "") sp.set(k, String(v));
        }
        const s = sp.toString();
        return s ? `?${s}` : "";
      };

      const [subs, upcoming30, upcomingView, spend, pendingReviews, reviewView, insights] =
        await Promise.all([
          api("/subscriptions"),
          api(`/payments/upcoming${qs({ days: 30, as_of: asOf })}`),
          api(`/payments/upcoming${qs({ days: state.upcomingDays, as_of: asOf })}`),
          api("/spend/summary"),
          api("/review?resolved=false"),
          api(`/review${state.showResolved ? "" : "?resolved=false"}`),
          api(`/insights${qs({ as_of: asOf })}`),
        ]);

      state.subscriptions = subs;
      state.currencies = spend.currencies || [];
      state.reviewItems = reviewView;
      if (state.aiBrief && state.aiBrief.snapshot_hash !== insights.snapshot_hash) {
        state.aiBrief = null;
      }
      state.insights = insights;

      const activeCount = subs.filter((s) => s.status === "active").length;
      $("kpi-active").textContent = String(activeCount);
      $("kpi-total").textContent = `${subs.length} tracked total`;
      $("kpi-upcoming").textContent = String(upcoming30.length);
      $("kpi-currencies").textContent = String(state.currencies.length);
      $("kpi-review").textContent = String(pendingReviews.length);

      const badge = $("tab-review-badge");
      badge.hidden = pendingReviews.length === 0;
      badge.textContent = String(pendingReviews.length);

      renderSubscriptions();
      renderUpcoming(upcomingView);
      renderSpend();
      renderInsights();
      renderReview();
      const now = new Date();
      $("last-updated").textContent =
        `Updated ${now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;

      if (
        state.subscriptions.length > 0 &&
        insights &&
        (!state.aiBrief || state.aiBrief.snapshot_hash !== insights.snapshot_hash)
      ) {
        requestAiInsights(false, { auto: true });
      }
    } catch (err) {
      toast(err.message, "err");
    }
  }

  function exportSubscriptionsCsv() {
    const headers = [
      "merchant",
      "plan_name",
      "amount",
      "currency",
      "frequency",
      "status",
      "account_hint",
      "last_charge_date",
      "next_renewal_date",
    ];
    const esc = (v) => {
      const s = v === null || v === undefined ? "" : String(v);
      return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
    };
    const lines = [
      headers.join(","),
      ...state.subscriptions.map((r) => headers.map((h) => esc(r[h])).join(",")),
    ];
    const blob = new Blob([lines.join("\n") + "\n"], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = el("a", { href: url, download: "reccur-subscriptions.csv" });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast(`Exported ${state.subscriptions.length} subscription(s) to CSV`);
  }

  function sortHeader(label, key, cls = "") {
    const active = state.sortKey === key;
    const arrow = active ? (state.sortDir === 1 ? "↑" : "↓") : "↕";
    const btn = el("button", {
      type: "button",
      class: "sort-btn",
      text: `${label} ${arrow}`,
      onclick: () => {
        if (state.sortKey === key) state.sortDir *= -1;
        else {
          state.sortKey = key;
          state.sortDir = 1;
        }
        renderSubscriptions();
      },
    });
    return el("th", { class: cls }, [btn]);
  }

  function renderSubscriptions() {
    const host = $("subs-container");
    host.replaceChildren();

    const needle = state.search.trim().toLowerCase();
    const rows = state.subscriptions
      .filter((r) => {
        if (state.statusFilter && r.status !== state.statusFilter) return false;
        if (!needle) return true;
        return (
          (r.display_name || "").toLowerCase().includes(needle) ||
          (r.plan_name || "").toLowerCase().includes(needle)
        );
      })
      .sort((a, b) => {
        const key = state.sortKey;
        if (key === "amount") {
          const av = a.amount === null ? -1 : Number(a.amount);
          const bv = b.amount === null ? -1 : Number(b.amount);
          return (av - bv) * state.sortDir;
        }
        const av = String(a[key] || "").toLowerCase();
        const bv = String(b[key] || "").toLowerCase();
        return av.localeCompare(bv) * state.sortDir;
      });

    if (!rows.length) {
      host.append(
        el("div", {
          class: "empty-state",
          text: "No matching subscriptions. Click “Load Demo Dataset” in the sidebar to populate.",
        })
      );
      return;
    }

    const thead = el("thead", {}, [
      el("tr", {}, [
        sortHeader("Merchant", "display_name"),
        el("th", { text: "Plan" }),
        sortHeader("Amount", "amount", "num"),
        el("th", { text: "Cycle" }),
        sortHeader("Status", "status"),
        el("th", { text: "Account" }),
        sortHeader("Last Charged", "last_charge_date"),
        sortHeader("Next Renewal", "next_renewal_date"),
      ]),
    ]);

    const tbody = el(
      "tbody",
      {},
      rows.map((r) => {
        const amt = r.amount !== null && r.amount !== undefined ? `${r.currency} ${r.amount}` : "—";
        const pillCls = `pill pill-${r.status}`;
        return el("tr", {}, [
          el("td", {}, [el("strong", { text: r.display_name })]),
          el("td", { class: "muted", text: r.plan_name || "—" }),
          el("td", { class: "num mono", text: amt }),
          el("td", { text: r.frequency }),
          el("td", {}, [el("span", { class: pillCls, text: r.status })]),
          el("td", { class: "mono muted", text: r.account_hint || "—" }),
          el("td", { class: "mono muted", text: r.last_charge_date || "—" }),
          el("td", { class: "mono muted", text: r.next_renewal_date || "—" }),
        ]);
      })
    );
    host.append(el("table", {}, [thead, tbody]));
  }

  function renderUpcoming(rows) {
    const host = $("upcoming-container");
    host.replaceChildren();
    $("upcoming-count").textContent = `${rows.length} renewal(s) in next ${state.upcomingDays} days`;

    if (!rows.length) {
      host.append(
        el("div", {
          class: "empty-state",
          text: "No scheduled renewals in this window. Try Custom reference date (e.g., 2026-09-01).",
        })
      );
      return;
    }

    const refStr = getAsOf();
    const refDate = refStr ? new Date(`${refStr}T00:00:00`) : new Date();
    refDate.setHours(0, 0, 0, 0);

    const thead = el("thead", {}, [
      el("tr", {}, [
        el("th", { text: "Renewal Date" }),
        el("th", { text: "Due In" }),
        el("th", { text: "Merchant" }),
        el("th", { text: "Plan" }),
        el("th", { class: "num", text: "Amount" }),
        el("th", { text: "Cycle" }),
      ]),
    ]);
    const tbody = el(
      "tbody",
      {},
      rows.map((r) => {
        let dueText = "—";
        let dueCls = "pill due-later";
        if (r.next_renewal_date) {
          const target = new Date(`${r.next_renewal_date}T00:00:00`);
          const diff = Math.round((target - refDate) / 86400000);
          dueText = diff <= 0 ? "Today" : diff === 1 ? "Tomorrow" : `In ${diff}d`;
          if (diff <= 7) dueCls = "pill due-soon";
        }
        return el("tr", {}, [
          el("td", { class: "mono", text: r.next_renewal_date || "—" }),
          el("td", {}, [el("span", { class: dueCls, text: dueText })]),
          el("td", {}, [el("strong", { text: r.display_name })]),
          el("td", { class: "muted", text: r.plan_name || "—" }),
          el("td", {
            class: "num mono",
            text: r.amount !== null ? `${r.currency} ${r.amount}` : "—",
          }),
          el("td", { text: r.frequency }),
        ]);
      })
    );
    host.append(el("table", {}, [thead, tbody]));
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const YEARLY_MULTIPLIER = { weekly: 52, monthly: 12, quarterly: 4, yearly: 1 };
  const CHART_COLORS = ["#6366f1", "#14b8a6", "#f59e0b", "#ec4899", "#38bdf8", "#a855f7"];

  function svgEl(tag, attrs = {}, children = []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== null && v !== undefined && v !== false) node.setAttribute(k, String(v));
    }
    for (const child of children) {
      if (child) node.append(child);
    }
    return node;
  }

  function showTooltip(e, title, value, sub) {
    const tt = $("chart-tooltip");
    if (!tt) return;
    tt.replaceChildren(
      el("div", { class: "tt-title", text: title }),
      el("div", { class: "tt-value", text: value }),
      sub ? el("div", { class: "tt-sub", text: sub }) : null
    );
    tt.hidden = false;
    moveTooltip(e);
  }

  function moveTooltip(e) {
    const tt = $("chart-tooltip");
    if (!tt || tt.hidden) return;
    const rect = tt.getBoundingClientRect();
    let x = e.clientX;
    let y = e.clientY;
    if (x === undefined || y === undefined) {
      const targetRect = e.currentTarget.getBoundingClientRect();
      x = targetRect.left + targetRect.width / 2;
      y = targetRect.top;
    }
    const maxLeft = window.innerWidth - rect.width - 18;
    const left = x > maxLeft ? Math.max(10, x - rect.width - 16) : x;
    const top = Math.max(rect.height / 2 + 8, Math.min(window.innerHeight - rect.height / 2 - 8, y));
    tt.style.left = `${left}px`;
    tt.style.top = `${top}px`;
  }

  function hideTooltip() {
    const tt = $("chart-tooltip");
    if (tt) tt.hidden = true;
  }

  function buildMerchantSlices(currency) {
    const grouped = new Map();
    for (const s of state.subscriptions) {
      if (s.status !== "active" || s.currency !== currency) continue;
      const mult = YEARLY_MULTIPLIER[s.frequency];
      if (!mult || s.amount === null || s.amount === undefined) continue;
      const monthly = (Number(s.amount) * mult) / 12;
      if (!Number.isFinite(monthly) || monthly <= 0) continue;
      const key = s.display_name || s.merchant;
      const prev = grouped.get(key) || { name: key, monthly: 0, count: 0 };
      prev.monthly += monthly;
      prev.count += 1;
      grouped.set(key, prev);
    }

    const sorted = [...grouped.values()].sort((a, b) => b.monthly - a.monthly);
    if (!sorted.length) return [];
    const maxSlices = 5;
    let top = sorted.slice(0, maxSlices);
    if (sorted.length > maxSlices + 1) {
      const rest = sorted.slice(maxSlices);
      top.push({
        name: "Other",
        monthly: rest.reduce((acc, r) => acc + r.monthly, 0),
        count: rest.reduce((acc, r) => acc + r.count, 0),
        isOther: true,
      });
    } else if (sorted.length === maxSlices + 1) {
      top = sorted;
    }
    const total = top.reduce((acc, r) => acc + r.monthly, 0);
    return top.map((r, i) => ({
      ...r,
      pct: total > 0 ? (r.monthly / total) * 100 : 0,
      color: CHART_COLORS[i % CHART_COLORS.length],
    }));
  }

  function applyMerchantFilter(merchant) {
    const isSame = state.statusFilter === "active" && state.search === merchant;
    if (isSame) {
      state.statusFilter = "";
      state.search = "";
      toast("Cleared merchant filter");
    } else {
      state.statusFilter = "active";
      state.search = merchant;
      toast(`Filtered active subscriptions to ${merchant}`);
    }
    $("subs-search").value = state.search;
    document.querySelectorAll(".seg").forEach((b) => {
      b.classList.toggle("active", (b.dataset.status || "") === state.statusFilter);
    });
    switchTab("subscriptions");
    renderSubscriptions();
    $("panel-subscriptions").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function fmtMoney(val, decimals = 2) {
    return Number(val).toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function buildDonutPanel(currency, fallbackMonthly) {
    const slices = buildMerchantSlices(currency);
    if (!slices.length) {
      return el("div", { class: "donut-panel" }, [
        el("span", { class: "donut-empty", text: "No recurring cycle data yet for breakdown." }),
      ]);
    }

    const totalMonthly = slices.reduce((acc, s) => acc + s.monthly, 0) || fallbackMonthly;
    const panel = el("div", { class: "donut-panel" });
    const wrap = el("div", { class: "donut-wrap" });

    const centerLabel = el("div", { class: "donut-center-label", text: "Monthly" });
    const centerVal = el("div", {
      class: "donut-center-val",
      text: `${currency} ${fmtMoney(totalMonthly, 0)}`,
    });
    const centerSub = el("div", {
      class: "donut-center-sub",
      text: `${slices.length} merchant${slices.length === 1 ? "" : "s"}`,
    });
    const center = el("div", { class: "donut-center" }, [centerLabel, centerVal, centerSub]);

    const r = 44;
    const circumference = 2 * Math.PI * r;
    const gap = slices.length > 1 ? 2 : 0;
    let offset = 0;

    const svg = svgEl("svg", {
      class: "donut-svg",
      viewBox: "0 0 120 120",
      role: "img",
      "aria-label": `${currency} monthly spend breakdown by merchant`,
    });
    svg.append(svgEl("circle", { class: "donut-track", cx: 60, cy: 60, r }));
    const slicesGroup = svgEl("g", { transform: "rotate(-90 60 60)" });
    svg.append(slicesGroup);

    const sliceNodes = [];
    const legendButtons = [];

    const setActive = (idx, e, showTip) => {
      if (idx === null) {
        panel.classList.remove("has-hover");
        sliceNodes.forEach((n) => n.classList.remove("is-active"));
        legendButtons.forEach((n) => n.classList.remove("is-active"));
        centerLabel.textContent = "Monthly";
        centerVal.textContent = `${currency} ${fmtMoney(totalMonthly, 0)}`;
        centerSub.textContent = `${slices.length} merchant${slices.length === 1 ? "" : "s"}`;
        hideTooltip();
        return;
      }
      const s = slices[idx];
      panel.classList.add("has-hover");
      sliceNodes.forEach((n, i) => n.classList.toggle("is-active", i === idx));
      legendButtons.forEach((n, i) => n.classList.toggle("is-active", i === idx));
      centerLabel.textContent = s.name;
      centerVal.textContent = `${currency} ${fmtMoney(s.monthly, 0)}`;
      centerSub.textContent = `${s.pct.toFixed(1)}% · ${s.count} sub${s.count === 1 ? "" : "s"}`;
      if (showTip && e) {
        const subText = s.isOther
          ? `${s.pct.toFixed(1)}% of monthly spend · ${s.count} subscriptions`
          : `${s.pct.toFixed(1)}% · ${s.count} active sub${s.count === 1 ? "" : "s"} · Click to filter`;
        showTooltip(e, s.name, `${currency} ${fmtMoney(s.monthly)} / mo`, subText);
      }
    };

    const legend = el("ul", { class: "donut-legend" });

    slices.forEach((s, idx) => {
      const segLen = (s.pct / 100) * circumference;
      const visibleLen = Math.max(1.5, segLen - gap);
      const circle = svgEl("circle", {
        class: "donut-slice",
        cx: 60,
        cy: 60,
        r,
        stroke: s.color,
        "stroke-dasharray": `${visibleLen.toFixed(2)} ${circumference.toFixed(2)}`,
        "stroke-dashoffset": `${(-offset).toFixed(2)}`,
        tabindex: "0",
        role: "button",
        "aria-label": `${s.name}: ${currency} ${fmtMoney(s.monthly)} per month (${s.pct.toFixed(1)}%)`,
      });
      offset += segLen;

      const onActivate = () => {
        hideTooltip();
        if (s.isOther) {
          switchTab("subscriptions");
          return;
        }
        applyMerchantFilter(s.name);
      };

      circle.addEventListener("mouseenter", (e) => setActive(idx, e, true));
      circle.addEventListener("mousemove", moveTooltip);
      circle.addEventListener("mouseleave", () => setActive(null));
      circle.addEventListener("focus", (e) => setActive(idx, e, true));
      circle.addEventListener("blur", () => setActive(null));
      circle.addEventListener("click", onActivate);
      circle.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onActivate();
        }
      });

      slicesGroup.append(circle);
      sliceNodes.push(circle);

      const legBtn = el("button", { type: "button", class: "legend-btn" }, [
        el("span", { class: "legend-dot", style: `background:${s.color};` }),
        el("span", { class: "legend-name", text: s.name }),
        el("span", { class: "legend-pct", text: `${s.pct.toFixed(0)}%` }),
      ]);
      legBtn.addEventListener("mouseenter", (e) => setActive(idx, e, true));
      legBtn.addEventListener("mousemove", moveTooltip);
      legBtn.addEventListener("mouseleave", () => setActive(null));
      legBtn.addEventListener("focus", (e) => setActive(idx, e, true));
      legBtn.addEventListener("blur", () => setActive(null));
      legBtn.addEventListener("click", onActivate);

      legend.append(el("li", {}, [legBtn]));
      legendButtons.push(legBtn);
    });

    wrap.append(svg, center);
    panel.append(wrap, legend);
    return panel;
  }

  function renderSpend() {
    const host = $("spend-container");
    host.replaceChildren();
    hideTooltip();

    if (!state.currencies.length) {
      host.append(
        el("div", {
          class: "card empty-state",
          text: "No spend data yet. Load the demo dataset from the sidebar first.",
        })
      );
      return;
    }

    const fillsToAnimate = [];

    for (const c of state.currencies) {
      const m = Number(c.monthly_recurring);
      const n = Number(c.net_spend);
      const y = Number(c.yearly_recurring);
      const maxVal = Math.max(m, n, y, 1);

      const barsHost = el("div", { class: "spend-bars" });
      const barItems = [
        {
          label: "Monthly",
          value: m,
          color: "#6366f1",
          desc: y > 0 ? `Normalized run rate (${((m / y) * 100).toFixed(1)}% of yearly)` : "Normalized monthly recurring",
        },
        {
          label: "Net Spend",
          value: n,
          color: "#14b8a6",
          desc: y > 0 ? `Billed minus refunds (${((n / y) * 100).toFixed(1)}% of yearly)` : "Total billed minus refunds",
        },
        {
          label: "Yearly",
          value: y,
          color: "#f59e0b",
          desc: "Projected 12-month recurring total",
        },
      ];

      const rowNodes = [];
      barItems.forEach((item, idx) => {
        const targetPct = Math.max(0, Math.min(100, (item.value / maxVal) * 100)).toFixed(1);
        const fill = el("div", {
          class: "bar-fill",
          style: `width:0%;background:${item.color};`,
        });
        fillsToAnimate.push({ fill, width: `${targetPct}%` });

        const row = el(
          "div",
          {
            class: "bar-row",
            tabindex: "0",
            role: "group",
            "aria-label": `${c.currency} ${item.label}: ${item.value.toFixed(2)}. ${item.desc}`,
          },
          [
            el("span", { class: "bar-label", text: item.label }),
            el("div", { class: "bar-track" }, [fill]),
            el("span", { class: "bar-val mono", text: fmtMoney(item.value) }),
          ]
        );

        const activate = (e) => {
          barsHost.classList.add("has-hover");
          rowNodes.forEach((rn, i) => rn.classList.toggle("is-active", i === idx));
          showTooltip(e, `${c.currency} · ${item.label}`, `${c.currency} ${fmtMoney(item.value)}`, item.desc);
        };
        const deactivate = () => {
          barsHost.classList.remove("has-hover");
          rowNodes.forEach((rn) => rn.classList.remove("is-active"));
          hideTooltip();
        };

        row.addEventListener("mouseenter", activate);
        row.addEventListener("mousemove", moveTooltip);
        row.addEventListener("mouseleave", deactivate);
        row.addEventListener("focus", activate);
        row.addEventListener("blur", deactivate);

        rowNodes.push(row);
        barsHost.append(row);
      });

      const leftCol = el("div", { class: "spend-top-block" }, [
        el("div", { class: "spend-metrics" }, [
          el("div", {}, [
            el("div", { class: "spend-metric-label", text: "Monthly" }),
            el("div", { class: "spend-metric-val", text: `${c.currency} ${fmtMoney(m)}` }),
          ]),
          el("div", {}, [
            el("div", { class: "spend-metric-label", text: "Net Spend" }),
            el("div", { class: "spend-metric-val", text: `${c.currency} ${fmtMoney(n)}` }),
          ]),
          el("div", {}, [
            el("div", { class: "spend-metric-label", text: "Yearly" }),
            el("div", { class: "spend-metric-val", text: `${c.currency} ${fmtMoney(y)}` }),
          ]),
        ]),
        barsHost,
      ]);

      host.append(
        el("article", { class: "card spend-card" }, [
          el("div", { class: "spend-card-head" }, [
            el("span", { class: "spend-currency", text: c.currency }),
            el("span", { class: "muted", text: `${c.active_subscriptions} active` }),
          ]),
          el("div", { class: "spend-body" }, [leftCol, buildDonutPanel(c.currency, m)]),
        ])
      );
    }

    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        for (const item of fillsToAnimate) {
          item.fill.style.width = item.width;
        }
      });
    });
  }

  function renderInsights() {
    const chipsHost = $("insight-chips");
    const briefBox = $("ai-brief");
    const briefBody = $("ai-brief-body");
    const briefMeta = $("ai-brief-meta");
    const genBtn = $("btn-ai-insights");
    const refreshBtn = $("btn-ai-refresh");
    chipsHost.replaceChildren();

    const highlights = (state.insights && state.insights.highlights) || [];
    if (!highlights.length) {
      chipsHost.append(
        el("div", {
          class: "muted",
          text: "No notable anomalies detected yet. Load a dataset to inspect insights.",
        })
      );
    } else {
      for (const h of highlights) {
        const clickable = Boolean(h.action_type || h.category === "stale");
        const tag = clickable ? "button" : "div";
        const cls = `insight-chip insight-chip-${h.level}${clickable ? " clickable" : ""}`;
        const attrs = clickable ? { type: "button", class: cls } : { class: cls };
        const node = el(tag, attrs, [
          el("div", { class: "insight-chip-title", text: h.title }),
          el("div", { class: "insight-chip-detail", text: h.detail }),
        ]);
        if (clickable) {
          node.addEventListener("click", () => {
            if (h.action_type === "filter_merchant" && h.action_target) {
              applyMerchantFilter(h.action_target);
            } else if (h.action_type === "tab_upcoming") {
              switchTab("upcoming");
              $("panel-upcoming").scrollIntoView({ behavior: "smooth", block: "nearest" });
            } else if (h.action_type === "tab_review") {
              switchTab("review");
              $("panel-review").scrollIntoView({ behavior: "smooth", block: "nearest" });
            } else if (h.category === "stale") {
              setChatPopupOpen(true);
              $("chat-input").value = "Which subscriptions look stale?";
              $("chat-input").focus();
            }
          });
        }
        chipsHost.append(node);
      }
    }

    if (state.aiBriefBusy && !state.aiBrief) {
      briefBox.hidden = false;
      genBtn.hidden = true;
      refreshBtn.hidden = true;
      briefBody.replaceChildren(
        el("span", { class: "chat-status", text: "Generating AI brief for this snapshot…" })
      );
      briefMeta.replaceChildren();
      return;
    }

    if (!state.aiBrief) {
      briefBox.hidden = true;
      genBtn.hidden = false;
      refreshBtn.hidden = true;
      return;
    }

    briefBox.hidden = false;
    genBtn.hidden = true;
    refreshBtn.hidden = false;
    briefBody.replaceChildren();
    appendMarkdownSafe(briefBody, state.aiBrief.summary);

    briefMeta.replaceChildren(
      el("span", {
        class: "tool-chip",
        text: state.aiBrief.cached ? "Saved summary" : "Just updated",
      })
    );
    if (state.aiBrief.ungrounded_numbers && state.aiBrief.ungrounded_numbers.length) {
      briefMeta.append(
        el("span", {
          class: "warn-chip",
          text: `Check numbers: ${state.aiBrief.ungrounded_numbers.join(", ")}`,
        })
      );
    }
    const followUp = el("button", {
      type: "button",
      class: "ai-followup-btn",
      text: "Ask follow-up →",
      onclick: () => {
        setChatPopupOpen(true);
        $("chat-input").value = "Explain my duplicate charges and highest recurring costs.";
        $("chat-input").focus();
      },
    });
    briefMeta.append(followUp);
  }

  async function requestAiInsights(forceRefresh = false, { auto = false } = {}) {
    if (state.aiBriefBusy) return;
    state.aiBriefBusy = true;
    const genBtn = $("btn-ai-insights");
    const regenBtn = $("btn-ai-refresh");
    genBtn.disabled = true;
    regenBtn.disabled = true;
    genBtn.textContent = "Analyzing…";
    regenBtn.textContent = "Regenerating…";
    if (!state.aiBrief) renderInsights();
    try {
      const data = await api("/insights/ai", {
        method: "POST",
        body: JSON.stringify({ as_of: getAsOf(), force_refresh: forceRefresh }),
      });
      state.aiBrief = data;
      if (!auto) {
        toast(data.cached ? "Loaded saved summary" : "Updated AI summary");
      }
    } catch (err) {
      toast(err.message, "err");
    } finally {
      state.aiBriefBusy = false;
      genBtn.disabled = false;
      regenBtn.disabled = false;
      genBtn.textContent = "✨ Generate AI Brief";
      regenBtn.textContent = "Regenerate";
      renderInsights();
    }
  }

  function renderReview() {
    const host = $("review-container");
    host.replaceChildren();

    if (!state.reviewItems.length) {
      host.append(
        el("div", {
          class: "card empty-state",
          text: "All caught up — no pending review items.",
        })
      );
      return;
    }

    const reasonLabels = {
      low_confidence: "Low confidence",
      validation_failed: "Needs check",
      multi_item_receipt: "Multiple items",
    };

    for (const row of state.reviewItems) {
      const draftItems = JSON.parse(JSON.stringify(row.extracted_json || []));
      const itemsHost = el("div", { class: "review-items" });

      const drawRows = () => {
        itemsHost.replaceChildren();
        draftItems.forEach((item, idx) => {
          const bindText = (key, placeholder) => {
            const inp = el("input", {
              class: "control",
              type: "text",
              placeholder,
              value: item[key] ?? "",
              disabled: row.resolved,
            });
            inp.addEventListener("input", () => {
              item[key] = inp.value.trim() || null;
            });
            return inp;
          };

          const freqSel = el(
            "select",
            { class: "control", disabled: row.resolved },
            FREQUENCIES.map((f) =>
              el("option", { value: f, text: f, selected: (item.frequency || "unknown") === f })
            )
          );
          freqSel.addEventListener("change", () => {
            item.frequency = freqSel.value;
          });

          const removeBtn = el("button", {
            type: "button",
            class: "btn btn-danger btn-sm",
            text: "Remove",
            disabled: row.resolved,
            onclick: () => {
              draftItems.splice(idx, 1);
              drawRows();
            },
          });

          itemsHost.append(
            el("div", { class: "review-item-row" }, [
              bindText("merchant", "Merchant"),
              bindText("plan_name", "Plan"),
              bindText("amount", "Amount"),
              bindText("currency", "INR"),
              freqSel,
              bindText("event_date", "YYYY-MM-DD"),
              removeBtn,
            ])
          );
        });
      };
      drawRows();

      const typeSel = el(
        "select",
        { class: "control", disabled: row.resolved },
        EMAIL_TYPES.map((t) => el("option", { value: t, text: t, selected: t === "receipt" }))
      );

      const actions = row.resolved
        ? el("span", { class: "muted", text: `Resolved by ${row.resolved_by || "human"}` })
        : el("div", { class: "review-actions" }, [
            typeSel,
            el("button", {
              type: "button",
              class: "btn btn-primary btn-sm",
              text: "Save Edit",
              onclick: async () => {
                try {
                  const res = await api(`/review/${row.id}/edit`, {
                    method: "POST",
                    body: JSON.stringify({
                      resolved_by: "web-ui",
                      email_type: typeSel.value,
                      items: draftItems,
                    }),
                  });
                  toast(`Saved! Persisted ${res.items_persisted} item(s).`);
                  await refreshAll();
                } catch (err) {
                  toast(err.message, "err");
                }
              },
            }),
            el("button", {
              type: "button",
              class: "btn btn-secondary btn-sm",
              text: "Approve",
              onclick: async () => {
                try {
                  const res = await api(`/review/${row.id}/approve`, {
                    method: "POST",
                    body: JSON.stringify({ resolved_by: "web-ui" }),
                  });
                  toast(`Approved! Persisted ${res.items_persisted} item(s).`);
                  await refreshAll();
                } catch (err) {
                  toast(err.message, "err");
                }
              },
            }),
            el("button", {
              type: "button",
              class: "btn btn-danger btn-sm",
              text: "Drop",
              onclick: async () => {
                try {
                  await api(`/review/${row.id}/drop`, {
                    method: "POST",
                    body: JSON.stringify({ resolved_by: "web-ui" }),
                  });
                  toast("Review item dropped.");
                  await refreshAll();
                } catch (err) {
                  toast(err.message, "err");
                }
              },
            }),
          ]);

      host.append(
        el("article", { class: "card" }, [
          el("div", { class: "review-head" }, [
            el("div", {
              class: "review-title",
              text: `#${row.id} · ${reasonLabels[row.reason] || row.reason.replaceAll("_", " ")}`,
            }),
            el("span", {
              class: `pill ${row.resolved ? "pill-cancelled" : "pill-stale"}`,
              text: row.resolved ? "resolved" : "pending",
            }),
          ]),
          itemsHost,
          actions,
        ])
      );
    }
  }

  /* Safe DOM-only Markdown renderer (createElement + createTextNode only) */
  function appendInlineMarkdown(parent, text) {
    const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g;
    let last = 0;
    let match;
    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > last) {
        parent.append(document.createTextNode(text.slice(last, match.index)));
      }
      const raw = match[0];
      if (raw.startsWith("**") && raw.endsWith("**")) {
        parent.append(el("strong", { text: raw.slice(2, -2) }));
      } else if (raw.startsWith("`") && raw.endsWith("`")) {
        parent.append(el("code", { class: "inline-code", text: raw.slice(1, -1) }));
      } else if (raw.startsWith("*") && raw.endsWith("*")) {
        parent.append(el("em", { text: raw.slice(1, -1) }));
      }
      last = match.index + raw.length;
    }
    if (last < text.length) {
      parent.append(document.createTextNode(text.slice(last)));
    }
  }

  function appendMarkdownSafe(container, text) {
    const lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
    let listNode = null;
    let listTag = null;

    const flushList = () => {
      if (listNode) {
        container.append(listNode);
        listNode = null;
        listTag = null;
      }
    };

    for (const rawLine of lines) {
      const line = rawLine.trim();
      if (!line) {
        flushList();
        continue;
      }
      const bulletMatch = line.match(/^[-*]\s+(.+)$/);
      const numMatch = line.match(/^\d+\.\s+(.+)$/);
      const headingMatch = line.match(/^#{1,3}\s+(.+)$/);

      if (bulletMatch || numMatch) {
        const tag = bulletMatch ? "ul" : "ol";
        if (listTag !== tag) {
          flushList();
          listNode = el(tag, { class: "md-list" });
          listTag = tag;
        }
        const li = el("li");
        appendInlineMarkdown(li, (bulletMatch || numMatch)[1]);
        listNode.append(li);
      } else if (headingMatch) {
        flushList();
        const h = el("div", { class: "md-heading" });
        appendInlineMarkdown(h, headingMatch[1]);
        container.append(h);
      } else {
        flushList();
        const p = el("p", { class: "md-p" });
        appendInlineMarkdown(p, line);
        container.append(p);
      }
    }
    flushList();
  }

  /* Chat rendering & real SSE streaming */
  function renderChatContainer(container) {
    container.replaceChildren();
    if (!state.chatMessages.length) {
      const grid = el(
        "div",
        { class: "starter-grid" },
        STARTERS.map((q) =>
          el("button", {
            type: "button",
            class: "starter-chip",
            text: q,
            onclick: () => sendChat(q),
          })
        )
      );
      container.append(grid);
      return;
    }

    for (const msg of state.chatMessages) {
      const box = el("div", { class: `msg msg-${msg.role}` });
      if (msg.status && !msg.content) {
        box.append(el("span", { class: "chat-status", text: msg.status }));
      } else if (msg.role === "assistant") {
        appendMarkdownSafe(box, msg.content);
        if (msg.streaming) {
          const target = box.lastElementChild || box;
          target.append(el("span", { class: "cursor" }));
        }
      } else {
        box.append(document.createTextNode(msg.content));
      }
      const hasMeta =
        (msg.ungrounded && msg.ungrounded.length) ||
        (msg.role === "assistant" && !msg.streaming && msg.content);
      if (hasMeta) {
        const meta = el("div", { class: "msg-meta" });
        if (msg.ungrounded && msg.ungrounded.length) {
          meta.append(
            el("span", {
              class: "warn-chip",
              text: `Check numbers: ${msg.ungrounded.join(", ")}`,
            })
          );
        }
        if (msg.role === "assistant" && !msg.streaming && msg.content) {
          meta.append(
            el("button", {
              type: "button",
              class: "copy-btn",
              text: "Copy",
              onclick: async () => {
                try {
                  await navigator.clipboard.writeText(msg.content);
                  toast("Copied reply");
                } catch {
                  toast("Copy failed", "err");
                }
              },
            })
          );
        }
        box.append(meta);
      }
      container.append(box);
    }
    container.scrollTop = container.scrollHeight;
  }

  function renderAllChats() {
    renderChatContainer($("chat-messages"));
    renderChatContainer($("dlg-messages"));
    $("chat-send").disabled = state.chatBusy;
    $("dlg-send").disabled = state.chatBusy;
  }

  async function sendChat(question) {
    const trimmed = question.trim();
    if (!trimmed || state.chatBusy) return;
    state.chatBusy = true;
    state.chatMessages.push({ role: "user", content: trimmed });
    const assistantMsg = {
      role: "assistant",
      content: "",
      status: "Thinking…",
      streaming: true,
      toolCalls: [],
      ungrounded: [],
    };
    state.chatMessages.push(assistantMsg);
    renderAllChats();

    try {
      const res = await fetch("/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: trimmed, as_of: getAsOf() }),
      });
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const errBody = await res.json();
          if (errBody && errBody.detail) detail = errBody.detail;
        } catch {
          // ignore
        }
        throw new Error(`API ${res.status}: ${detail}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";
        for (const chunk of parts) {
          for (const line of chunk.split("\n")) {
            if (!line.startsWith("data: ")) continue;
            const event = JSON.parse(line.slice(6));
            if (event.type === "tool_call") {
              assistantMsg.status = "Checking your subscriptions…";
            } else if (event.type === "tool_result") {
              assistantMsg.status = "Preparing answer…";
            } else if (event.type === "token") {
              assistantMsg.status = "";
              assistantMsg.content += event.text || "";
            } else if (event.type === "done") {
              assistantMsg.status = "";
              assistantMsg.content = event.answer || assistantMsg.content;
              assistantMsg.toolCalls = event.tool_calls || [];
              assistantMsg.ungrounded = event.ungrounded_numbers || [];
            } else if (event.type === "error") {
              assistantMsg.status = "";
              assistantMsg.content = `API error: ${event.detail || "Unknown error"}`;
            }
            renderAllChats();
          }
        }
      }
    } catch (err) {
      assistantMsg.status = "";
      assistantMsg.content = err.message;
    } finally {
      assistantMsg.streaming = false;
      state.chatBusy = false;
      renderAllChats();
    }
  }

  function clearChats() {
    state.chatMessages = [];
    renderAllChats();
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    for (const btn of document.querySelectorAll(".tab")) {
      const isActive = btn.dataset.tab === tabName;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    }
    for (const panel of document.querySelectorAll("[role='tabpanel']")) {
      panel.hidden = panel.id !== `panel-${tabName}`;
    }
  }

  function setChatPopupOpen(open) {
    $("chat-popup").hidden = !open;
    $("chat-fab").setAttribute("aria-expanded", String(open));
    if (open) $("chat-input").focus();
  }

  function initTheme() {
    const saved = localStorage.getItem("reccur-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    }
    const syncLabel = () => {
      $("btn-theme").textContent =
        document.documentElement.dataset.theme === "dark" ? "Light mode" : "Dark mode";
    };
    syncLabel();
    $("btn-theme").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("reccur-theme", next);
      syncLabel();
    });
  }

  function init() {
    initTheme();

    // Tabs + arrow-key navigation
    const tabs = [...document.querySelectorAll(".tab")];
    tabs.forEach((btn, idx) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight") tabs[(idx + 1) % tabs.length].click();
        if (e.key === "ArrowLeft") tabs[(idx - 1 + tabs.length) % tabs.length].click();
      });
    });

    // Status filter pills + search
    document.querySelectorAll(".seg").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".seg").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.statusFilter = btn.dataset.status || "";
        renderSubscriptions();
      });
    });
    $("subs-search").addEventListener("input", (e) => {
      state.search = e.target.value;
      renderSubscriptions();
    });

    // Upcoming days slider
    $("upcoming-days").addEventListener("input", (e) => {
      state.upcomingDays = Number(e.target.value);
      $("upcoming-days-val").textContent = `${state.upcomingDays} days`;
    });
    $("upcoming-days").addEventListener("change", refreshAll);

    // Demo controls
    $("demo-limit").addEventListener("input", (e) => {
      $("demo-limit-val").textContent = e.target.value;
    });
    $("use-custom-date").addEventListener("change", (e) => {
      $("custom-date").disabled = !e.target.checked;
      refreshAll();
    });
    $("custom-date").addEventListener("change", refreshAll);
    $("review-show-resolved").addEventListener("change", (e) => {
      state.showResolved = e.target.checked;
      refreshAll();
    });
    $("btn-refresh").addEventListener("click", refreshAll);
    $("btn-export-csv").addEventListener("click", exportSubscriptionsCsv);
    $("btn-ai-insights").addEventListener("click", () => requestAiInsights(false));
    $("btn-ai-refresh").addEventListener("click", () => requestAiInsights(true));

    $("btn-load-demo").addEventListener("click", async () => {
      const btn = $("btn-load-demo");
      const split = $("demo-split").value;
      btn.disabled = true;
      btn.textContent = "Scanning…";
      try {
        const s = await api("/scan", {
          method: "POST",
          body: JSON.stringify({
            split,
            limit: Number($("demo-limit").value),
            allow_live_calls: $("demo-live").checked,
            reset_existing: $("demo-replace").checked,
          }),
        });
        const note = $("scan-summary");
        note.hidden = false;
        note.textContent =
          `Loaded ${s.scanned} email${s.scanned === 1 ? "" : "s"} · ` +
          `${s.persisted} tracked · ${s.review_queue} to review`;
        toast(`Loaded ${s.persisted} tracked email(s)`);
        await refreshAll();
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btn.disabled = false;
        btn.textContent = "Load Demo Dataset";
      }
    });

    // Collapsible sidebar drawer
    const setDrawerOpen = (open) => {
      const sidebar = $("sidebar");
      const backdrop = $("sidebar-backdrop");
      const menuBtn = $("btn-menu");
      sidebar.classList.toggle("is-open", open);
      sidebar.setAttribute("aria-hidden", String(!open));
      sidebar.inert = !open;
      backdrop.hidden = !open;
      menuBtn.setAttribute("aria-expanded", String(open));
      if (open) $("btn-sidebar-close").focus();
      else menuBtn.focus();
    };
    $("btn-menu").addEventListener("click", () =>
      setDrawerOpen(!$("sidebar").classList.contains("is-open"))
    );
    $("btn-sidebar-close").addEventListener("click", () => setDrawerOpen(false));
    $("sidebar-backdrop").addEventListener("click", () => setDrawerOpen(false));

    // Chat popup & full-size dialog
    $("chat-fab").addEventListener("click", () => setChatPopupOpen($("chat-popup").hidden));
    $("chat-close").addEventListener("click", () => setChatPopupOpen(false));
    $("chat-clear").addEventListener("click", clearChats);
    $("dlg-clear").addEventListener("click", clearChats);
    $("chat-expand").addEventListener("click", () => {
      setChatPopupOpen(false);
      $("chat-dialog").showModal();
      $("dlg-input").focus();
    });
    $("dlg-close").addEventListener("click", () => $("chat-dialog").close());
    $("chat-dialog").addEventListener("click", (e) => {
      if (e.target === $("chat-dialog")) $("chat-dialog").close();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if ($("sidebar").classList.contains("is-open")) setDrawerOpen(false);
        else if (!$("chat-popup").hidden) setChatPopupOpen(false);
      }
    });

    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = $("chat-input");
      const val = inp.value;
      inp.value = "";
      sendChat(val);
    });
    $("dlg-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const inp = $("dlg-input");
      const val = inp.value;
      inp.value = "";
      sendChat(val);
    });

    renderAllChats();
    checkHealth();
    refreshAll();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
