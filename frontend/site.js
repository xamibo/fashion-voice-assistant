"use strict";
// Page motion and layout for the storefront: units, load intro, smooth wheel scroll,
// section links, scroll-linked headings, the Looks runway and the pinned New-in track.
// Shop logic (chat, cart, checkout, account) lives in script.js; this file uses its
// globals: readResponse, safeImageUrl, sessionId, refreshCart, cartPanel, sendMessage,
// loadAllProducts, filterSearch, setProductsTitle.
(() => {
  const root = document.documentElement;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const FRAME_Q = matchMedia("(min-width:900px) and (min-height:560px) and (min-aspect-ratio:11/10)");
  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const rupees = n => "₹" + Math.round(Number(n)).toLocaleString("en-IN");
  const wait = ms => new Promise(r => setTimeout(r, ms));

  const nav = $("#nav");
  const sections = ["#top", "#looks", "#drop", "#shop", "#campaign"].map(s => $(s));
  let frame = FRAME_Q.matches;
  let unlocked = false;               // set when the intro has finished

  const frameUnit = () => Math.min(root.clientWidth / 1440, innerHeight / 900);
  function setUnits() {
    root.style.setProperty("--cw", root.clientWidth + "px");
    frame = FRAME_Q.matches;
  }

  // ------------------------------------------------------------------ intro
  function cssUrl(name) {
    const m = getComputedStyle(root).getPropertyValue(name).match(/url\(\s*["']?(.*?)["']?\s*\)/);
    return m ? m[1] : "";
  }
  function runIntro() {
    let anims = [];
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      anims.forEach(a => { try { a.commitStyles(); } catch (e) { /* element hidden */ } a.cancel(); });
      $$(".hero .sc, .hero .ln, .hero .dot, .ov").forEach(el => el.removeAttribute("style"));
      root.classList.remove("intro");
      root.classList.add("done");
      unlocked = true;
      update();
    };
    if (reduce) { finish(); return; }
    const hero = new Image();
    hero.src = cssUrl("--img-hero");
    const ready = Promise.all([document.fonts ? document.fonts.ready : null, hero.decode ? hero.decode().catch(() => {}) : null]);
    Promise.race([ready, wait(2200)]).then(() => {
      const ease = "cubic-bezier(.25,1,.5,1)", pop = "cubic-bezier(.22,1,.36,1)";
      const [l1, l2] = $$(".hero .ln");
      const run = (el, frames, delay, duration, easing) =>
        el.animate(frames, {delay, duration, easing, fill: "both"});
      anims = [
        run($(".ov-top"), [{transform: "translateX(0)"}, {transform: "translateX(-100%)"}], 425, 380, ease),
        run($(".ov-bot"), [{transform: "translateX(0)"}, {transform: "translateX(100%)"}], 425, 380, ease),
        run($(".sc", l1), [{transform: "scaleY(0)"}, {transform: "scaleY(1)"}], 550, 300, pop),
        run(l1, [{transform: "translateY(.085em)"}, {transform: "translateY(0)"}], 550, 550, "ease-out"),
        run($(".sc", l2), [{transform: "scaleY(0)"}, {transform: "scaleY(1)"}], 633, 300, pop),
        run(l2, [{transform: "translateY(.045em)"}, {transform: "translateY(0)"}], 633, 467, "ease-out"),
        run($(".hero .dot"), [{opacity: 0, transform: "scale(.4)"}, {opacity: 1, transform: "scale(1)"}], 783, 50, "linear"),
      ];
      Promise.all(anims.map(a => a.finished)).then(finish, finish);
      setTimeout(finish, 2600);       // failsafe
    });
  }

  // ------------------------------------------------------- smooth wheel scroll
  let target = scrollY, cur = scrollY, raf = 0, last = 0, tweening = false;
  const maxScroll = () => Math.max(0, root.scrollHeight - innerHeight);

  // Let inner scrollers (chat, drawer, lists) take the wheel while they can still move.
  function innerCanScroll(el, dy) {
    for (; el && el !== document.body && el !== root; el = el.parentElement) {
      const oy = getComputedStyle(el).overflowY;
      if ((oy === "auto" || oy === "scroll") && el.scrollHeight > el.clientHeight + 1) {
        if (dy > 0 ? el.scrollTop + el.clientHeight < el.scrollHeight - 1 : el.scrollTop > 0) return true;
      }
    }
    return false;
  }
  function loop(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    cur += (target - cur) * (1 - Math.exp(-6.3 * dt));
    if (Math.abs(target - cur) < 0.4) cur = target;
    scrollTo(0, cur);
    raf = cur !== target ? requestAnimationFrame(loop) : 0;
  }
  if (!reduce) {
    addEventListener("wheel", e => {
      if (e.ctrlKey || e.defaultPrevented || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
      if (!cartPanel.hidden || innerCanScroll(e.target, e.deltaY)) return;
      e.preventDefault();
      if (!raf) { cur = target = scrollY; }
      const d = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? innerHeight : 1);
      target = clamp(target + d, 0, maxScroll());
      if (!raf && !tweening) { last = performance.now(); raf = requestAnimationFrame(loop); }
    }, {passive: false});
  }
  addEventListener("scroll", () => {
    if (!raf && !tweening) cur = target = scrollY;
    update();
  }, {passive: true});

  function go(index, then) {
    const el = sections[index];
    if (!el) return;
    const to = clamp(el.getBoundingClientRect().top + scrollY, 0, maxScroll());
    if (reduce) { scrollTo(0, to); if (then) then(); return; }
    cancelAnimationFrame(raf); raf = 0; tweening = true;
    const from = scrollY, t0 = performance.now();
    const step = now => {
      const k = Math.min(1, (now - t0) / 1150);
      const y = from + (to - from) * (-(Math.cos(Math.PI * k) - 1) / 2);
      scrollTo(0, y);
      if (k < 1) requestAnimationFrame(step);
      else { tweening = false; cur = target = y; if (then) then(); }
    };
    requestAnimationFrame(step);
  }
  const focusChat = () => $("#message").focus({preventScroll: true});
  document.addEventListener("click", e => {
    const link = e.target.closest("[data-go]");
    if (!link) return;
    e.preventDefault();
    go(Number(link.dataset.go), link.hasAttribute("data-focus-chat") ? focusChat : null);
  });

  // ------------------------------------------------------------ scroll effects
  const heroH1 = $("#hero-h1"), heroL1 = $(".hero .l1"), heroL2 = $(".hero .l2");
  const campaign = $("#campaign"), campL1 = $(".camp-h .cl1"), campL2 = $(".camp-h .cl2");
  const easeOutCubic = x => 1 - Math.pow(1 - x, 3);
  function headings() {
    if (reduce) return;
    const vh = innerHeight, w = root.clientWidth, p = clamp(scrollY / vh, 0, 1);
    heroH1.style.transform = `translate3d(0,${(-0.4 * p * vh).toFixed(1)}px,0)`;
    heroL1.style.transform = `translate3d(${(-p * 0.14 * w).toFixed(1)}px,0,0)`;
    heroL2.style.transform = `translate3d(${(p * 0.14 * w).toFixed(1)}px,0,0)`;
    const q = easeOutCubic(clamp((vh - campaign.getBoundingClientRect().top) / (0.85 * vh), 0, 1));
    const shift = (1 - q) * 0.18 * w, opacity = (0.15 + 0.85 * q).toFixed(3);
    campL1.style.transform = `translate3d(${-shift.toFixed(1)}px,0,0)`;
    campL2.style.transform = `translate3d(${shift.toFixed(1)}px,0,0)`;
    campL1.style.opacity = campL2.style.opacity = opacity;
  }
  function update() {
    nav.classList.toggle("scrolled", scrollY > 8);
    scrubDrop();
    if (unlocked) headings();
    runwayVisibility();
  }

  // ------------------------------------------------------------- new in track
  const drop = $("#drop"), track = $("#drop-track"), fill = $("#drop-fill");
  let trackMax = 0;
  function measureDrop() {
    if (frame) {
      const u = frameUnit();
      trackMax = Math.max(0, track.scrollWidth - (1440 * u - 88 * u));
      drop.style.height = (innerHeight + trackMax) + "px";
    } else {
      trackMax = 0;
      drop.style.height = "";
      track.style.transform = "";
      trackScrolled();
    }
    scrubDrop();
  }
  function scrubDrop() {
    if (!frame) return;
    const p = trackMax ? clamp((scrollY - drop.offsetTop) / trackMax, 0, 1) : 0;
    track.style.transform = `translate3d(${(-p * trackMax).toFixed(1)}px,0,0)`;
    fill.style.transform = `scaleX(${0.375 + 0.625 * p})`;
  }
  function trackScrolled() {
    if (frame) return;
    const m = track.scrollWidth - track.clientWidth;
    fill.style.transform = `scaleX(${m > 0 ? 0.375 + 0.625 * track.scrollLeft / m : 1})`;
  }
  track.addEventListener("scroll", trackScrolled, {passive: true});

  function showInCatalogue(name) {
    filterSearch.value = name;
    loadAllProducts().catch(() => {});
    go(3);
  }
  function buildDrop(products) {
    const list = products.filter(p => Number(p.stock) > 0).slice(0, 10);
    track.replaceChildren(...list.map((p, i) => {
      const card = document.createElement("a");
      card.className = "dcard";
      card.href = "#shop";
      const ph = document.createElement("div");
      ph.className = "ph";
      const img = document.createElement("img");
      img.alt = p.name;
      img.loading = "lazy";
      img.src = safeImageUrl(p.image_url) || "";
      ph.append(img);
      const label = document.createElement("div");
      label.className = "dlabel";
      const sq = document.createElement("i");
      sq.className = "sq";
      label.append(sq, document.createTextNode(`${i + 1} / ${p.category || "Clothing"}`));
      const title = document.createElement("h3");
      title.className = "dtitle";
      title.textContent = p.name;
      const price = document.createElement("p");
      price.className = "dprice";
      price.textContent = rupees(p.price);
      card.append(ph, label, title, price);
      card.addEventListener("click", e => { e.preventDefault(); showInCatalogue(p.name); });
      return card;
    }));
    measureDrop();
  }

  // -------------------------------------------------------------- looks ring
  const looksSec = $("#looks"), ring = $("#ring"), panel = $("#look-panel");
  const models = $$(".model").sort((a, b) => a.dataset.i - b.dataset.i);
  const playBtn = $("#look-play");
  const LM = [1, 2, 0];                                   // look -> centre model
  const LOOKS = [
    {name: "Winter hoodie look", meta: "Example model  185 cm · 72 kg\nWears XL hoodie / 32 jeans",
     tags: ["Winter hoodie", "Slim fit jeans"], items: ["Winter Hoodie", "Slim Fit Jeans"]},
    {name: "Everyday tee look", meta: "Example model  182 cm · 70 kg\nWears L tee / 32 jeans",
     tags: ["Basic t shirt", "Slim fit jeans"], items: ["Basic T Shirt", "Slim Fit Jeans"]},
    {name: "Denim on denim", meta: "Example model  184 cm · 74 kg\nWears L jacket / 32 jeans",
     tags: ["Denim jacket", "Slim fit jeans"], items: ["Denim Jacket", "Slim Fit Jeans"]},
  ];
  const SLOT = {L: 245, C: 505, R: 770};
  const KT = Array.from({length: 52}, (_, i) => i / 60).concat(0.867);
  const PATHS = {
    C2L: [[0, 0.5, 350, 149], [0.5, 0.82, 149, 186]],
    R2C: [[0, 0.3, 520, 557], [0.3, 0.82, 557, 354]],
    L2R: [[0, 0.8, 187, 521]],
  };
  let look = 0, animating = false, queued = 0;
  let products = [];
  const chosen = LOOKS.map(() => ["", ""]);              // selected size per look and row

  const pathX = (phases, t) => {
    if (t <= phases[0][0]) return phases[0][2];
    for (const [t0, t1, x0, x1] of phases) {
      if (t <= t1) return x0 + (x1 - x0) * (1 - Math.cos(Math.PI * (t - t0) / (t1 - t0))) / 2;
    }
    return phases[phases.length - 1][3];
  };
  const reelToFrame = x => x <= 352 ? 505 + (x - 352) * 260 / 165 : 505 + (x - 352) * 265 / 168;
  const frontLook = x => { const k = Math.min(1.25, Math.abs(x - 505) / 262); return {s: 1 - 0.2 * k, o: 1 - 0.4 * k}; };
  const unitPx = () => frame ? frameUnit() : (models[0].offsetHeight / 595) * 0.8;
  const transformAt = (x, s, U) => `translate3d(${((x - 505) * U).toFixed(2)}px,0,0) scale(${s.toFixed(4)})`;
  function arrangement(k) {
    const c = LM[k];
    return {[c]: SLOT.C, [(c + 1) % 3]: SLOT.R, [(c + 2) % 3]: SLOT.L};
  }
  function placeAll() {
    const pos = arrangement(look), U = unitPx();
    models.forEach((m, i) => {
      const x = pos[i], f = frontLook(x);
      m.style.transform = transformAt(x, f.s, U);
      m.style.opacity = f.o;
      m.style.zIndex = x === SLOT.C ? 3 : 2;
    });
  }
  function updatePager() {
    $$(".pager button").forEach(b => b.setAttribute("aria-current", String(Number(b.dataset.k) === look)));
  }
  function step(dir) {
    if (animating) { queued = dir; return; }
    const c = LM[look], r = (c + 1) % 3, l = (c + 2) % 3;
    const roles = dir > 0 ? [[c, "C2L", false], [r, "R2C", false], [l, "L2R", true]]
                          : [[c, "R2C", false], [l, "C2L", false], [r, "L2R", true]];
    look = (look + dir + 3) % 3;
    updatePager();
    ring.classList.add("tags-off");
    panel.classList.add("panel-off");
    const done = () => {
      placeAll(); fillLook();
      ring.classList.remove("tags-off");
      panel.classList.remove("panel-off");
    };
    if (reduce) { done(); return; }
    animating = true;
    const U = unitPx(), dest = arrangement(look);
    const anims = roles.map(([i, name, back]) => {
      const m = models[i];
      m.style.zIndex = back ? 1 : dest[i] === SLOT.C ? 3 : 2;
      const frames = KT.map(t => {
        const tt = dir > 0 ? t : 0.867 - t;
        const x = reelToFrame(pathX(PATHS[name], tt));
        let s, o;
        if (back) { const w = Math.sin(Math.PI * t / 0.867); s = 0.8 - 0.1 * w; o = 0.6 - 0.42 * w; }
        else ({s, o} = frontLook(x));
        return {offset: t / 0.867, transform: transformAt(x, s, U), opacity: o};
      });
      return m.animate(frames, {duration: 850, easing: "linear", fill: "forwards"});
    });
    Promise.all(anims.map(a => a.finished)).then(() => {
      anims.forEach(a => { try { a.commitStyles(); } catch (e) { /* ignore */ } a.cancel(); });
      done();
      animating = false;
      if (queued) { const q = queued; queued = 0; step(q); }
    });
  }

  // Autoplay while the section is in view.
  let playing = !reduce, autoOn = false, firstTimer = 0, everyTimer = 0;
  function startAuto() {
    stopAuto(); autoOn = true;
    firstTimer = setTimeout(() => { step(1); everyTimer = setInterval(() => step(1), 1550); }, 520);
  }
  function stopAuto() { clearTimeout(firstTimer); clearInterval(everyTimer); autoOn = false; }
  function runwayVisibility() {
    const r = looksSec.getBoundingClientRect();
    const should = playing && unlocked && r.top < innerHeight * 0.6 && r.bottom > innerHeight * 0.4;
    if (should && !autoOn) startAuto();
    if (!should && autoOn) stopAuto();
  }
  function setPlaying(p) {
    playing = p;
    playBtn.setAttribute("aria-pressed", String(p));
    if (!p) stopAuto();
    runwayVisibility();
  }
  playBtn.setAttribute("aria-pressed", String(playing));
  playBtn.addEventListener("click", () => setPlaying(!playing));
  $("#look-prev").addEventListener("click", () => { setPlaying(false); step(-1); });
  $("#look-next").addEventListener("click", () => { setPlaying(false); step(1); });
  $$(".pager button").forEach(b => b.addEventListener("click", () => {
    const k = Number(b.dataset.k);
    if (k === look) return;
    setPlaying(false);
    step(k === (look + 1) % 3 ? 1 : -1);
  }));
  // Picking sizes or adding a look stops the carousel from changing under the shopper.
  panel.addEventListener("pointerdown", () => setPlaying(false));
  panel.addEventListener("focusin", () => setPlaying(false));

  // One drag = one step.
  let drag = null;
  const endDrag = () => {
    if (drag) { try { ring.releasePointerCapture(drag.id); } catch (e) { /* not captured */ } }
    drag = null;
    ring.classList.remove("dragging");
  };
  ring.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    drag = {x: e.clientX, id: e.pointerId};
    try { ring.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
    ring.classList.add("dragging");
  });
  ring.addEventListener("pointermove", e => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x;
    if (Math.abs(dx) > 40) { setPlaying(false); step(dx < 0 ? 1 : -1); endDrag(); }
  });
  ring.addEventListener("pointerup", endDrag);
  ring.addEventListener("pointercancel", endDrag);

  // Panel content from the live catalogue.
  const byName = name => products.find(p => p.name.toLowerCase() === name.toLowerCase());
  const sizesOf = p => String(p.size || "").split(",").map(s => s.trim()).filter(Boolean);
  function fillLook() {
    const data = LOOKS[look];
    $("#look-label").textContent = `Look ${look + 1} / Drop 01`;
    $("#look-name").textContent = data.name;
    $("#look-meta").textContent = data.meta;
    $("#tag1-text").textContent = data.tags[0];
    $("#tag2-text").textContent = data.tags[1];
    let total = 0, available = 0;
    $$(".look-row").forEach((row, ri) => {
      const p = byName(data.items[ri]);
      row.hidden = !p;
      if (!p) return;
      const img = $(".th", row);
      img.src = safeImageUrl(p.image_url) || "";
      img.alt = p.name;
      $(".pt", row).textContent = p.name;
      $(".pp", row).textContent = `${p.color || ""} · ${rupees(p.price)}`;
      const box = $(".sizes", row);
      box.replaceChildren();
      box.setAttribute("aria-label", `Size for ${p.name}`);
      const soldOut = Number(p.stock) <= 0;
      $(".ssize", row).textContent = soldOut ? "Sold out" : "Select size";
      if (soldOut) return;
      total += Number(p.price); available += 1;
      const sizes = sizesOf(p);
      box.style.gridTemplateColumns = `repeat(${Math.min(5, Math.max(1, sizes.length))},1fr)`;
      sizes.forEach(size => {
        const pill = document.createElement("button");
        pill.type = "button";
        pill.className = "pill" + (chosen[look][ri] === size ? " on" : "");
        pill.textContent = size;
        pill.setAttribute("aria-pressed", String(chosen[look][ri] === size));
        pill.addEventListener("click", () => {
          chosen[look][ri] = chosen[look][ri] === size ? "" : size;
          $$(".pill", box).forEach(b => {
            const on = b.textContent === chosen[look][ri];
            b.classList.toggle("on", on);
            b.setAttribute("aria-pressed", String(on));
          });
        });
        box.append(pill);
      });
    });
    const add = $("#look-add");
    add.disabled = !available;
    $("#look-add-text").textContent = available ? `Add look – ${rupees(total)}` : "Look sold out";
  }
  $("#look-add").addEventListener("click", async () => {
    const status = $("#look-status");
    const data = LOOKS[look];
    const items = data.items.map((name, ri) => ({p: byName(name), size: chosen[look][ri]}))
      .filter(x => x.p && Number(x.p.stock) > 0);
    const missing = items.find(x => sizesOf(x.p).length && !x.size);
    if (missing) { status.textContent = `Choose a size for ${missing.p.name}.`; return; }
    status.textContent = "Adding to your cart…";
    try {
      for (const {p, size} of items) {
        await readResponse(await fetch("/api/cart/add", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({session_id: sessionId, product_id: p.id, quantity: 1, size}),
        }));
      }
      await refreshCart();
      status.textContent = "Look added to your cart.";
      cartPanel.hidden = false;
    } catch (e) { status.textContent = e.message; }
  });

  // ------------------------------------------------------------------- misc
  $$(".chip").forEach(chip => chip.addEventListener("click", () => sendMessage(chip.dataset.q)));
  $$("[data-search]").forEach(b => b.addEventListener("click", () => showInCatalogue(b.dataset.search)));
  $("#search-toggle").addEventListener("click", () => go(3, () => filterSearch.focus({preventScroll: true})));
  $("#saved-toggle").addEventListener("click", () => go(3));
  $("#track-link").addEventListener("click", () => {
    cartPanel.hidden = false;
    refreshCart();
    $("#order-tracker").scrollIntoView({block: "start"});
    $("#track-order-number").focus({preventScroll: true});
  });
  $("#drawer-backdrop").addEventListener("click", () => { cartPanel.hidden = true; });
  addEventListener("keydown", e => { if (e.key === "Escape" && !cartPanel.hidden) cartPanel.hidden = true; });

  // ---------------------------------------------------------------- layout
  function layout() {
    setUnits();
    placeAll();
    measureDrop();
    update();
  }
  let resizeTimer = 0;
  addEventListener("resize", () => { cancelAnimationFrame(resizeTimer); resizeTimer = requestAnimationFrame(layout); });
  FRAME_Q.addEventListener?.("change", layout);

  layout();
  fillLook();
  runIntro();
  fetch("/api/products?include_sold_out=true").then(readResponse).then(data => {
    products = data.products || [];
    buildDrop(products);
    fillLook();
  }).catch(() => { /* the catalogue section shows the error */ });
})();
