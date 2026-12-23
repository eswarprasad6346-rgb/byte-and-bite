/* byte&bite — Full Interactive Static Preview (persisted in localStorage) */

const SPA = (() => {
  const STORE_KEY = "bytebite_gh_pages_v1";
  const STATUSES = ["Placed", "Confirmed", "Preparing", "Out for Delivery", "Delivered"];
  const PROMOS = {
    BYTE20: { code: "BYTE20", label: "20% off up to ₹150", type: "percent", value: 20, max: 150, min: 399 },
    FIRSTBITE: { code: "FIRSTBITE", label: "Flat ₹100 off your order", type: "flat", value: 100, max: 100, min: 299 },
    FREEDEL: { code: "FREEDEL", label: "Free delivery on any order", type: "free_delivery", value: 0, max: 99, min: 0 },
  };
  const RIDERS = [
    { name: "Rohan Kulkarni", phone: "+91 98450 22190", vehicle: "Ather 450X · KA-03-EV-4821" },
    { name: "Meera Nair", phone: "+91 98801 77432", vehicle: "Ola S1 Pro · KA-01-EV-9104" },
    { name: "Kabir Verma", phone: "+91 97412 65018", vehicle: "TVS iQube · KA-05-EV-3372" },
  ];
  const TABLES = [
    ["Users", "bytebite_users", "user_id (S)", "— (GSI: email-index)"],
    ["Restaurants", "bytebite_restaurants", "restaurant_id (S)", "—"],
    ["Menu Items", "bytebite_menu_items", "restaurant_id (S)", "item_id (S)"],
    ["Orders", "bytebite_orders", "order_id (S)", "— (GSI: user_id-index)"],
    ["Reviews", "bytebite_reviews", "restaurant_id (S)", "review_id (S)"],
    ["SNS Notifications", "bytebite_notifications", "notification_id (S)", "—"],
    ["Carts", "bytebite_carts", "cart_id (S)", "—"],
  ];

  const esc = (s) => String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
  const money = (v) => `₹${Number(v || 0).toFixed(2).replace(/\.00$/, "")}`;
  const slug = (s) => String(s || "").toLowerCase().replace(/\s+/g, "-");
  const nowIso = () => new Date().toISOString().replace(/\.\d+Z$/, "Z");

  function loadState() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORE_KEY) || "null");
      if (saved && Array.isArray(saved.restaurants) && Array.isArray(saved.menu_items)) {
        return saved;
      }
    } catch (_) {}
    const seed = JSON.parse(JSON.stringify(window.BB_SEED));
    return {
      ...seed,
      cart: { restaurant_id: "", items: [], promo_code: "" },
    };
  }

  let db = loadState();
  let view = "home";
  let param = "";
  let ui = {
    homeCuisine: "all",
    dirQ: "",
    dirCuisine: "all",
    dirSort: "featured",
    dirOpenOnly: false,
    menuQ: "",
    vegOnly: false,
    orderFilter: "all",
    notifFilter: "all",
    partnerTab: "orders-tab",
    tip: 20,
    pay: "UPI",
  };

  function save() {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(db)); } catch (_) {}
    const badge = document.getElementById("navBagCount");
    if (badge) badge.textContent = db.cart.items.reduce((s, i) => s + i.quantity, 0);
  }

  function toast(msg, type = "default") {
    const wrap = document.getElementById("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 200); }, 3000);
  }

  function calcBill(items, feeBase, promoCode, tip = 0) {
    const subtotal = items.reduce((s, i) => s + Number(i.price) * Number(i.quantity), 0);
    if (!items.length || subtotal <= 0) {
      return { subtotal: 0, discount: 0, delivery_fee: 0, tax: 0, tip: 0, total: 0, promo_code: "" };
    }
    let fee = Number(feeBase || 30);
    let discount = 0;
    let applied = "";
    const code = String(promoCode || "").trim().toUpperCase();
    const rule = PROMOS[code];
    if (rule && subtotal >= rule.min) {
      applied = code;
      if (rule.type === "percent") discount = Math.min(Math.round(subtotal * rule.value) / 100, rule.max);
      else if (rule.type === "flat") discount = Math.min(rule.value, subtotal);
      else if (rule.type === "free_delivery") fee = 0;
    }
    const taxable = Math.max(0, subtotal - discount);
    const tax = Math.round(taxable * 5) / 100;
    const cleanTip = Math.max(0, Number(tip || 0));
    return { subtotal, discount, delivery_fee: fee, tax, tip: cleanTip, total: taxable + fee + tax + cleanTip, promo_code: applied };
  }

  function emitSNS(event_type, order_id, subject, message, recipient, attributes = {}) {
    const notif = {
      notification_id: "ntf_" + Math.random().toString(36).slice(2, 10),
      event_type, order_id, recipient: recipient || "ananya@bytebite.app",
      subject, message,
      topic_arn: "arn:aws:sns:ap-south-1:000000000000:bytebite-order-events",
      sns_message_id: "sim-" + Math.random().toString(16).slice(2, 12),
      channel: "local_simulation",
      status: "SIMULATED",
      attributes: { event_type, ...(order_id ? { order_id } : {}), ...attributes },
      created_at: nowIso(),
    };
    db.notifications.unshift(notif);
    save();
    return notif;
  }

  function getRest(id) { return db.restaurants.find((r) => r.restaurant_id === id); }

  function renderBag() {
    const body = document.getElementById("cartDrawerBody");
    const foot = document.getElementById("cartDrawerFoot");
    if (!db.cart.items.length) {
      body.innerHTML = `<div class="empty-state" style="margin-top:32px;padding:36px 18px;"><h3>Your bag is empty</h3><p>Add dishes from our curated kitchens to get started.</p><button class="btn btn-primary btn-sm" onclick="SPA.closeOverlays();SPA.nav('restaurants')">Browse Restaurants</button></div>`;
      foot.innerHTML = "";
      return;
    }
    const rest = getRest(db.cart.restaurant_id);
    const bill = calcBill(db.cart.items, rest ? rest.delivery_fee : 30, db.cart.promo_code);
    body.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;padding-bottom:10px;border-bottom:1px solid var(--border);margin-bottom:6px;">
        <div><div style="font-size:0.74rem;color:var(--ink-muted);font-weight:700;text-transform:uppercase;">Ordering from</div><strong>${esc(rest ? rest.name : "")}</strong></div>
        <button class="btn btn-ghost btn-sm" onclick="SPA.clearCart()">Clear</button>
      </div>
      ${db.cart.items.map((i) => `
        <div class="cart-item-row">
          <img src="${esc(i.image_url)}" alt="${esc(i.name)}">
          <div class="cart-item-meta">
            <h4 style="display:flex;align-items:center;gap:6px;"><span class="diet-dot ${i.is_veg ? "" : "nonveg"}"></span>${esc(i.name)}</h4>
            <span>${money(i.price)} each</span>
          </div>
          <div class="qty-stepper">
            <button type="button" onclick="SPA.setQty('${esc(i.item_id)}', ${i.quantity - 1})">−</button>
            <span>${i.quantity}</span>
            <button type="button" onclick="SPA.setQty('${esc(i.item_id)}', ${i.quantity + 1})">+</button>
          </div>
        </div>`).join("")}`;

    foot.innerHTML = `
      <div class="bill-line"><span>Subtotal</span><span>${money(bill.subtotal)}</span></div>
      ${bill.discount > 0 ? `<div class="bill-line discount"><span>Promo (${esc(bill.promo_code)})</span><span>−${money(bill.discount)}</span></div>` : ""}
      <div class="bill-line"><span>Delivery fee</span><span>${bill.delivery_fee === 0 ? "Free" : money(bill.delivery_fee)}</span></div>
      <div class="bill-line"><span>GST (5%)</span><span>${money(bill.tax)}</span></div>
      <div class="bill-total"><span>To pay</span><span>${money(bill.total)}</span></div>
      <button class="btn btn-primary btn-block btn-lg" style="margin-top:14px;" onclick="SPA.closeOverlays();SPA.nav('cart')">Proceed to Checkout</button>`;
  }

  function addToCart(itemId) {
    const item = db.menu_items.find((m) => m.item_id === itemId);
    if (!item || !item.is_available) return;
    const rest = getRest(item.restaurant_id);
    if (!rest || !rest.is_open) return toast("This kitchen is currently closed.", "error");
    if (db.cart.items.length && db.cart.restaurant_id && db.cart.restaurant_id !== rest.restaurant_id) {
      const cur = getRest(db.cart.restaurant_id);
      if (!confirm(`Your bag already has items from ${cur ? cur.name : "another kitchen"}. Replace it with ${rest.name}?`)) return;
      db.cart = { restaurant_id: rest.restaurant_id, items: [], promo_code: "" };
    }
    db.cart.restaurant_id = rest.restaurant_id;
    const existing = db.cart.items.find((i) => i.item_id === item.item_id);
    if (existing) existing.quantity = Math.min(20, existing.quantity + 1);
    else db.cart.items.push({ item_id: item.item_id, name: item.name, price: item.price, quantity: 1, is_veg: item.is_veg, image_url: item.image_url });
    save();
    renderBag();
    toast(`Added ${item.name} to your bag.`, "success");
    if (view === "cart") render();
  }

  function setQty(itemId, qty) {
    if (qty <= 0) db.cart.items = db.cart.items.filter((i) => i.item_id !== itemId);
    else { const x = db.cart.items.find((i) => i.item_id === itemId); if (x) x.quantity = Math.min(20, qty); }
    if (!db.cart.items.length) db.cart = { restaurant_id: "", items: [], promo_code: "" };
    save();
    renderBag();
    if (view === "cart") render();
  }

  function clearCart() {
    db.cart = { restaurant_id: "", items: [], promo_code: "" };
    save();
    renderBag();
    toast("Bag cleared");
    if (view === "cart") render();
  }

  function applyPromo(code) {
    const c = String(code || "").trim().toUpperCase();
    if (!c) { db.cart.promo_code = ""; save(); return render(); }
    const rule = PROMOS[c];
    const sub = db.cart.items.reduce((s, i) => s + i.price * i.quantity, 0);
    if (!rule) return toast(`Promo '${c}' is invalid. Try BYTE20, FIRSTBITE, or FREEDEL.`, "error");
    if (sub < rule.min) return toast(`${c} requires minimum order of ₹${rule.min}.`, "error");
    db.cart.promo_code = c;
    save();
    toast(`Promo ${c} applied!`, "success");
    render();
  }

  function placeOrder(e) {
    e.preventDefault();
    if (!db.cart.items.length) return;
    const rest = getRest(db.cart.restaurant_id);
    const name = document.getElementById("coName").value.trim();
    const email = document.getElementById("coEmail").value.trim();
    const addr = document.getElementById("coAddress").value.trim();
    const note = document.getElementById("coInst").value.trim();
    if (name.length < 2 || !email.includes("@") || addr.length < 8) return toast("Please enter valid name, email, and address.", "error");

    const bill = calcBill(db.cart.items, rest.delivery_fee, db.cart.promo_code, ui.tip);
    const oid = "BB-261223-" + Math.random().toString(36).slice(2, 8).toUpperCase();
    const order = {
      order_id: oid, user_id: "usr_demo", customer_name: name, customer_email: email,
      restaurant_id: rest.restaurant_id, restaurant_name: rest.name,
      items: db.cart.items.map((i) => ({ item_id: i.item_id, name: i.name, price: i.price, quantity: i.quantity, is_veg: i.is_veg })),
      subtotal: bill.subtotal, discount: bill.discount, delivery_fee: bill.delivery_fee,
      tax: bill.tax, tip: bill.tip, total: bill.total, promo_code: bill.promo_code,
      payment_method: ui.pay, delivery_address: addr, instructions: note,
      status: "Placed", status_history: [{ status: "Placed", timestamp: nowIso(), note: "Order received & queued for kitchen confirmation" }],
      rider: null, eta_minutes: rest.delivery_time_min, cancel_reason: "", created_at: nowIso(),
    };
    db.orders.unshift(order);
    emitSNS("ORDER_PLACED", oid, `[byte&bite] Order Placed #${oid}`, `Hi ${name}, your order from ${rest.name} totaling ${money(bill.total)} has been placed! ETA ~${rest.delivery_time_min} mins.`, email, { restaurant: rest.name, total_inr: bill.total.toFixed(2), payment_method: ui.pay });
    db.cart = { restaurant_id: "", items: [], promo_code: "" };
    save();
    toast(`Order ${oid} placed! SNS alert emitted.`, "success");
    nav("order", oid);
  }

  function advanceOrder(oid, targetStatus) {
    const o = db.orders.find((x) => x.order_id === oid);
    if (!o || ["Delivered", "Cancelled"].includes(o.status)) return;
    const idx = STATUSES.indexOf(o.status);
    const next = targetStatus || STATUSES[Math.min(idx + 1, STATUSES.length - 1)];
    if (next === o.status) return;
    o.status = next;
    let note = `Moved to ${next}`;
    if (next === "Confirmed") { o.eta_minutes = Math.max(12, (o.eta_minutes || 24) - 2); note = `Accepted by ${o.restaurant_name} kitchen`; }
    else if (next === "Preparing") { o.eta_minutes = Math.max(10, (o.eta_minutes || 20) - 4); note = "Freshly cooking your items"; }
    else if (next === "Out for Delivery") { o.rider = RIDERS[db.orders.indexOf(o) % RIDERS.length]; o.eta_minutes = 9; note = `Picked up by ${o.rider.name}`; }
    else if (next === "Delivered") { o.eta_minutes = 0; note = "Delivered safely at doorstep"; }
    else if (next === "Cancelled") { o.eta_minutes = 0; o.cancel_reason = "Cancelled during demo"; note = "Cancelled by user/kitchen"; }
    o.status_history.push({ status: next, timestamp: nowIso(), note });
    const ev = "ORDER_" + next.toUpperCase().replace(/\s+/g, "_");
    emitSNS(ev, oid, `[byte&bite] ${next} #${oid}`, `${o.restaurant_name}: ${note}`, o.customer_email, { status: next, restaurant: o.restaurant_name });
    save();
    toast(`Order ${oid} → ${next} (SNS alert sent)`, "success");
    render();
  }

  function reorder(oid) {
    const o = db.orders.find((x) => x.order_id === oid);
    const rest = o && getRest(o.restaurant_id);
    if (!o || !rest) return toast("Kitchen unavailable.", "error");
    db.cart = {
      restaurant_id: rest.restaurant_id, promo_code: "",
      items: o.items.map((i) => {
        const m = db.menu_items.find((x) => x.item_id === i.item_id);
        return { item_id: i.item_id, name: i.name, price: m ? m.price : i.price, quantity: i.quantity, is_veg: i.is_veg, image_url: m ? m.image_url : rest.image_url };
      }),
    };
    save();
    toast(`Loaded order from ${rest.name} into bag.`, "success");
    nav("cart");
  }

  function submitReview(e, rid) {
    e.preventDefault();
    const name = document.getElementById("revName").value.trim() || "Food Explorer";
    const rating = Number(document.getElementById("revRating").value);
    const comment = document.getElementById("revComment").value.trim();
    if (comment.length < 4) return toast("Please write a short review.", "error");
    db.reviews.unshift({ restaurant_id: rid, review_id: "rev_" + Date.now(), user_name: name, rating, comment, created_at: nowIso() });
    const rest = getRest(rid);
    if (rest) {
      rest.review_count = (rest.review_count || 0) + 1;
      rest.rating = Math.round(((Number(rest.rating) * 9) + rating) / 10 * 10) / 10;
    }
    save();
    toast("Thanks for your review!", "success");
    render();
  }

  function addDish(e) {
    e.preventDefault();
    const rid = document.getElementById("mRest").value;
    const name = document.getElementById("mName").value.trim();
    const category = document.getElementById("mCat").value.trim() || "Signatures";
    const price = Number(document.getElementById("mPrice").value);
    const rest = getRest(rid);
    if (!rest || !name || price <= 0) return toast("Enter valid dish details.", "error");
    db.menu_items.unshift({
      restaurant_id: rid, item_id: "itm_" + Date.now(), name, category, price, original_price: 0,
      description: document.getElementById("mDesc").value.trim() || "Freshly crafted by our kitchen team.",
      is_veg: document.getElementById("mVeg").checked, is_spicy: false, is_bestseller: false, is_available: true,
      calories: 380, prep_time_min: 12, image_url: rest.image_url,
    });
    save();
    toast(`Added "${name}" to ${rest.name}`, "success");
    render();
  }

  function toggleDish(id) {
    const m = db.menu_items.find((x) => x.item_id === id);
    if (m) { m.is_available = !m.is_available; save(); toast("Availability updated", "success"); render(); }
  }

  function deleteDish(id) {
    db.menu_items = db.menu_items.filter((x) => x.item_id !== id);
    save();
    toast("Dish deleted");
    render();
  }

  function toggleRest(id) {
    const r = getRest(id);
    if (r) { r.is_open = !r.is_open; save(); toast(`${r.name} marked ${r.is_open ? "Open" : "Closed"}`, "success"); render(); }
  }

  function deleteNotif(id) {
    db.notifications = db.notifications.filter((n) => n.notification_id !== id);
    save();
    toast("Notification deleted");
    render();
  }

  function restCardHtml(r) {
    return `
      <a href="#restaurant/${esc(r.restaurant_id)}" class="rest-card" onclick="return SPA.nav('restaurant','${esc(r.restaurant_id)}')">
        <div class="rest-media">
          <img src="${esc(r.image_url)}" alt="${esc(r.name)}">
          <span class="rest-badge-tl">${esc(r.cuisine)}</span>
          <span class="rest-badge-br">${r.delivery_time_min} mins</span>
          ${r.is_open ? "" : `<div class="rest-closed-overlay">Currently Closed</div>`}
        </div>
        <div class="rest-body">
          <div class="rest-title-row"><h3>${esc(r.name)}</h3><span class="rating-pill">★ ${r.rating}</span></div>
          <p class="rest-tagline">${esc(r.tagline)}</p>
          <div class="rest-meta-row"><span>${esc(r.address.split(",").slice(-1)[0].trim())} · ${esc(r.price_tier)}</span><span>₹${Math.round(r.delivery_fee)} delivery</span></div>
        </div>
      </a>`;
  }

  function viewHome() {
    const cuisines = [...new Set(db.restaurants.map((r) => r.cuisine))].sort();
    const list = db.restaurants.filter((r) => ui.homeCuisine === "all" || r.cuisine === ui.homeCuisine);
    const best = db.menu_items.filter((m) => m.is_bestseller && m.is_available).slice(0, 8);
    return `
      <section class="hero">
        <div class="container hero-grid">
          <div>
            <p class="hero-kicker">Curated Local Kitchens · Live Cloud Dispatch</p>
            <h1>Crave-worthy meals, <em>delivered</em> in minutes.</h1>
            <p class="hero-sub">Discover neighborhood favorites, customize your bag, and follow every kitchen milestone from order placement to doorstep via simulated AWS SNS alerts.</p>
            <form class="hero-search" onsubmit="event.preventDefault();SPA.searchHome()">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#867B71" stroke-width="2.2"><circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/></svg>
              <input type="text" id="heroSearchInput" placeholder="Search pizza, butter chicken, Korean bowls...">
              <button type="submit" class="btn btn-primary">Find food</button>
            </form>
            <div class="hero-meta">
              <div class="hero-stat"><strong>${db.restaurants.length}+</strong><span>Partner kitchens</span></div>
              <div class="hero-stat"><strong>18–28 min</strong><span>Avg. delivery ETA</span></div>
              <div class="hero-stat"><strong>5-step</strong><span>Live SNS tracking</span></div>
            </div>
          </div>
          <div class="hero-visual">
            <div class="hero-image-frame"><img src="./images/hero_feast.jpg" alt="Gourmet food spread"></div>
            <div class="hero-floating-card">
              <div class="hero-float-icon"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg></div>
              <div><strong>Instant Order Updates</strong><span>Amazon SNS · Interactive demo active</span></div>
            </div>
          </div>
        </div>
      </section>
      <section class="section-tight"><div class="container"><div class="chip-row">
        <button class="filter-chip ${ui.homeCuisine === "all" ? "active" : ""}" onclick="SPA.setHomeCuisine('all')">All Kitchens</button>
        ${cuisines.map((c) => `<button class="filter-chip ${ui.homeCuisine === c ? "active" : ""}" onclick="SPA.setHomeCuisine('${esc(c)}')">${esc(c)}</button>`).join("")}
      </div></div></section>
      <section class="section" style="padding-top:16px;"><div class="container">
        <div class="section-head"><div><h2>Featured Kitchens</h2><p>Handpicked spots cooking fresh to order across Bengaluru</p></div><button class="btn btn-outline btn-sm" onclick="SPA.nav('restaurants')">View all kitchens →</button></div>
        <div class="restaurant-grid">${list.map(restCardHtml).join("")}</div>
      </div></section>
      <section class="section"><div class="container"><div class="promo-strip">
        <div><h3>Hungry right now? Stack instant savings.</h3><p>Tap any code to copy and apply inside your checkout bag.</p></div>
        <div class="promo-codes-group">${Object.values(PROMOS).map((p) => `<button class="promo-ticket" onclick="SPA.copyPromo('${p.code}')"><code>${p.code}</code><span>${p.label}</span></button>`).join("")}</div>
      </div></div></section>
      <section class="section"><div class="container">
        <div class="section-head"><div><h2>Trending Dishes</h2><p>Most-ordered favorites ready to drop straight into your bag</p></div><button class="btn btn-ghost btn-sm" onclick="SPA.nav('restaurants')">Explore menus →</button></div>
        <div class="dish-grid">${best.map((m) => {
          const r = getRest(m.restaurant_id);
          return `<article class="dish-card">
            <a href="#restaurant/${esc(m.restaurant_id)}" class="dish-thumb" onclick="return SPA.nav('restaurant','${esc(m.restaurant_id)}')"><img src="${esc(m.image_url)}" alt="${esc(m.name)}"></a>
            <div class="dish-body">
              <div class="dish-eyebrow"><span class="diet-dot ${m.is_veg ? "" : "nonveg"}"></span><span>${esc(r ? r.name : "")}</span></div>
              <h4>${esc(m.name)}</h4>
              <div class="dish-footer"><div><span class="price">₹${Math.round(m.price)}</span>${m.original_price > m.price ? `<span class="price-old">₹${Math.round(m.original_price)}</span>` : ""}</div><button class="btn btn-primary btn-sm" onclick="SPA.addToCart('${esc(m.item_id)}')">+ Add</button></div>
            </div></article>`;
        }).join("")}</div>
      </div></section>
      <section class="aws-band"><div class="container">
        <div class="section-head"><div><h2>Built for Cloud Scale on AWS</h2><p>Full Flask + Boto3 backend ready for EC2, DynamoDB, IAM Roles, and SNS</p></div><button class="btn btn-dark btn-sm" onclick="SPA.nav('notifications')">Inspect Live Alerts →</button></div>
        <div class="aws-grid">
          <div class="aws-card"><div class="aws-label">Amazon EC2</div><h4>Production Hosting</h4><p>Flask + Gunicorn behind Nginx with systemd supervision.</p></div>
          <div class="aws-card"><div class="aws-label">Amazon DynamoDB</div><h4>NoSQL Persistence</h4><p>7 purpose-built tables for users, kitchens, menus, orders, reviews, carts, and logs.</p></div>
          <div class="aws-card"><div class="aws-label">AWS IAM Roles</div><h4>Zero-Secret Auth</h4><p>Least-privilege EC2 instance profile using Boto3's default credential chain.</p></div>
          <div class="aws-card"><div class="aws-label">Amazon SNS</div><h4>Event Notifications</h4><p>Structured alerts emitted on placement, prep, dispatch, delivery, and cancellation.</p></div>
        </div>
      </div></section>`;
  }

  function viewRestaurants() {
    const cuisines = [...new Set(db.restaurants.map((r) => r.cuisine))].sort();
    const q = ui.dirQ.trim().toLowerCase();
    let list = db.restaurants.filter((r) => {
      if (ui.dirCuisine !== "all" && r.cuisine !== ui.dirCuisine) return false;
      if (ui.dirOpenOnly && !r.is_open) return false;
      if (!q) return true;
      const dishMatch = db.menu_items.some((m) => m.restaurant_id === r.restaurant_id && (m.name.toLowerCase().includes(q) || m.description.toLowerCase().includes(q)));
      return r.name.toLowerCase().includes(q) || r.cuisine.toLowerCase().includes(q) || r.tagline.toLowerCase().includes(q) || dishMatch;
    });
    if (ui.dirSort === "rating") list.sort((a, b) => b.rating - a.rating);
    if (ui.dirSort === "time") list.sort((a, b) => a.delivery_time_min - b.delivery_time_min);
    if (ui.dirSort === "fee") list.sort((a, b) => a.delivery_fee - b.delivery_fee);

    return `
      <div class="page-header"><div class="container"><h1>Explore Kitchens</h1><p>Filter by cuisine, delivery speed, or search any dish across all partner menus.</p></div></div>
      <section class="section" style="padding-top:0;"><div class="container">
        <div class="card" style="padding:16px 20px;margin-bottom:22px;"><div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center;">
          <input class="input" style="flex:1;min-width:220px;" placeholder="Search restaurants, cuisines, or dishes..." value="${esc(ui.dirQ)}" oninput="SPA.setDir('dirQ', this.value)">
          <select class="select" style="width:auto;min-width:170px;" onchange="SPA.setDir('dirCuisine', this.value)">
            <option value="all">All Cuisines</option>${cuisines.map((c) => `<option value="${esc(c)}" ${ui.dirCuisine === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
          </select>
          <select class="select" style="width:auto;min-width:160px;" onchange="SPA.setDir('dirSort', this.value)">
            <option value="featured" ${ui.dirSort === "featured" ? "selected" : ""}>Sort: Featured</option>
            <option value="rating" ${ui.dirSort === "rating" ? "selected" : ""}>Sort: Highest Rated</option>
            <option value="time" ${ui.dirSort === "time" ? "selected" : ""}>Sort: Fastest Delivery</option>
            <option value="fee" ${ui.dirSort === "fee" ? "selected" : ""}>Sort: Lowest Fee</option>
          </select>
          <label class="check-label"><input type="checkbox" ${ui.dirOpenOnly ? "checked" : ""} onchange="SPA.setDir('dirOpenOnly', this.checked)"> Open now</label>
        </div></div>
        <div style="margin-bottom:14px;font-size:0.88rem;color:var(--ink-secondary);">Showing ${list.length} kitchen(s)</div>
        <div class="restaurant-grid">${list.length ? list.map(restCardHtml).join("") : `<div class="empty-state" style="grid-column:1/-1;"><h3>No kitchens matched</h3><p>Try clearing your search filter.</p></div>`}</div>
      </div></section>`;
  }

  function viewRestaurant(rid) {
    const r = getRest(rid) || db.restaurants[0];
    const q = ui.menuQ.trim().toLowerCase();
    const items = db.menu_items.filter((m) => m.restaurant_id === r.restaurant_id && (!ui.vegOnly || m.is_veg) && (!q || m.name.toLowerCase().includes(q) || m.description.toLowerCase().includes(q)));
    const cats = {};
    items.forEach((m) => { (cats[m.category] = cats[m.category] || []).push(m); });
    const reviews = db.reviews.filter((x) => x.restaurant_id === r.restaurant_id);
    return `
      <section class="rest-hero"><div class="container rest-hero-grid">
        <div>
          <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;">
            <a href="#restaurants" onclick="return SPA.nav('restaurants')" style="font-size:0.84rem;font-weight:700;color:var(--ink-muted);">← All kitchens</a>
            <span class="status-badge ${r.is_open ? "status-delivered" : "status-cancelled"}">${r.is_open ? "Open for delivery" : "Closed"}</span>
          </div>
          <h1>${esc(r.name)}</h1>
          <p style="font-size:1.02rem;color:var(--ink-secondary);margin:0 0 10px;">${esc(r.tagline)}</p>
          <p style="font-size:0.9rem;color:var(--ink-muted);margin:0;max-width:600px;">${esc(r.description)}</p>
          <div class="rest-info-strip"><span class="rating-pill">★ ${r.rating} (${r.review_count})</span><span>⏱ ${r.delivery_time_min} mins ETA</span><span>🛵 ₹${Math.round(r.delivery_fee)} delivery</span><span>Min order ₹${Math.round(r.min_order)}</span><span>📍 ${esc(r.address)}</span></div>
        </div>
        <div class="rest-hero-img"><img src="${esc(r.image_url)}" alt="${esc(r.name)}"></div>
      </div></section>
      <section class="section"><div class="container">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:24px;">
          <input class="input" style="width:240px;" placeholder="Filter dishes..." value="${esc(ui.menuQ)}" oninput="SPA.setDir('menuQ', this.value)">
          <label class="check-label"><input type="checkbox" ${ui.vegOnly ? "checked" : ""} onchange="SPA.setDir('vegOnly', this.checked)"> Veg only</label>
        </div>
        ${Object.entries(cats).map(([cat, list]) => `
          <div class="category-block">
            <h2 class="category-title">${esc(cat)} <span>${list.length} item(s)</span></h2>
            <div class="menu-list">${list.map((m) => `
              <article class="menu-item-card ${m.is_available ? "" : "unavailable"}">
                <div class="menu-item-info">
                  <div class="menu-item-tags"><span class="diet-dot ${m.is_veg ? "" : "nonveg"}"></span>${m.is_bestseller ? `<span class="mini-tag bestseller">Bestseller</span>` : ""}${m.is_spicy ? `<span class="mini-tag spicy">Spicy</span>` : ""}${!m.is_available ? `<span class="mini-tag soldout">Sold out</span>` : ""}</div>
                  <h4>${esc(m.name)}</h4>
                  <div><span class="price">₹${Math.round(m.price)}</span>${m.original_price > m.price ? `<span class="price-old">₹${Math.round(m.original_price)}</span>` : ""}</div>
                  <p>${esc(m.description)}</p>
                  <div class="menu-item-meta">${m.calories} kcal · Prep ~${m.prep_time_min} min</div>
                </div>
                <div class="menu-item-right">
                  <img src="${esc(m.image_url)}" alt="${esc(m.name)}">
                  ${m.is_available && r.is_open ? `<button class="btn btn-primary btn-sm btn-block" onclick="SPA.addToCart('${esc(m.item_id)}')">+ Add</button>` : `<button class="btn btn-outline btn-sm btn-block" disabled>Unavailable</button>`}
                </div>
              </article>`).join("")}</div>
          </div>`).join("") || `<div class="empty-state"><p style="margin:0;">No dishes matched your filter.</p></div>`}
        <hr style="border:none;border-top:1px solid var(--border);margin:36px 0;">
        <div class="reviews-layout">
          <div><h2 style="margin:0 0 16px;">Customer Reviews</h2>${reviews.map((rev) => `<div class="review-card"><div class="review-top"><strong>${esc(rev.user_name)}</strong><span class="rating-pill">★ ${rev.rating}</span></div><p style="margin:0 0 6px;font-size:0.9rem;color:var(--ink-secondary);">${esc(rev.comment)}</p><div class="review-date">${esc((rev.created_at || "").slice(0, 10))}</div></div>`).join("") || `<div class="empty-state"><p>No reviews yet.</p></div>`}</div>
          <div class="card"><h3 class="card-title">Leave a Review</h3>
            <form onsubmit="SPA.submitReview(event,'${esc(r.restaurant_id)}')">
              <div class="form-group"><label>Your Name</label><input id="revName" class="input" placeholder="e.g. Rohan" required></div>
              <div class="form-group"><label>Rating</label><select id="revRating" class="select"><option value="5">★★★★★ — Exceptional</option><option value="4">★★★★ — Great</option><option value="3">★★★ — Good</option></select></div>
              <div class="form-group"><label>Experience</label><textarea id="revComment" class="textarea" placeholder="Share taste & delivery feedback..." required></textarea></div>
              <button class="btn btn-dark btn-block" type="submit">Post Review</button>
            </form>
          </div>
        </div>
      </div></section>`;
  }

  function viewCart() {
    if (!db.cart.items.length) {
      return `<div class="page-header"><div class="container"><h1>Checkout Bag</h1><p>Review dishes and place your order.</p></div></div>
        <section class="section" style="padding-top:0;"><div class="container"><div class="empty-state"><h3>Your bag is currently empty</h3><p>Explore curated kitchens and add dishes to place your order.</p><button class="btn btn-primary btn-lg" onclick="SPA.nav('restaurants')">Explore Restaurants</button></div></div></section>`;
    }
    const rest = getRest(db.cart.restaurant_id);
    const bill = calcBill(db.cart.items, rest.delivery_fee, db.cart.promo_code, ui.tip);
    return `
      <div class="page-header"><div class="container"><h1>Checkout Bag</h1><p>Review dishes, apply promo savings, and confirm delivery details.</p></div></div>
      <section class="section" style="padding-top:0;"><div class="container"><div class="checkout-grid">
        <div>
          <div class="card" style="margin-bottom:20px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;"><div><div style="font-size:0.74rem;font-weight:700;color:var(--ink-muted);text-transform:uppercase;">Kitchen</div><h3 style="margin:0;">${esc(rest.name)}</h3></div><button class="btn btn-ghost btn-sm" onclick="SPA.clearCart()">Clear bag</button></div>
            ${db.cart.items.map((i) => `<div class="cart-item-row"><img src="${esc(i.image_url)}" alt="${esc(i.name)}"><div class="cart-item-meta"><h4 style="display:flex;align-items:center;gap:6px;"><span class="diet-dot ${i.is_veg ? "" : "nonveg"}"></span>${esc(i.name)}</h4><span>${money(i.price)} × ${i.quantity} = <strong>${money(i.price * i.quantity)}</strong></span></div><div class="qty-stepper"><button onclick="SPA.setQty('${esc(i.item_id)}',${i.quantity - 1})">−</button><span>${i.quantity}</span><button onclick="SPA.setQty('${esc(i.item_id)}',${i.quantity + 1})">+</button></div></div>`).join("")}
          </div>
          <div class="card"><h3 class="card-title">Delivery &amp; Contact Details</h3>
            <form onsubmit="SPA.placeOrder(event)">
              <div class="form-grid">
                <div class="form-group"><label>Full Name</label><input id="coName" class="input" value="Ananya Sharma" required></div>
                <div class="form-group"><label>Email (for SNS alerts)</label><input id="coEmail" type="email" class="input" value="ananya@bytebite.app" required></div>
              </div>
              <div class="form-group"><label>Delivery Address</label><textarea id="coAddress" class="textarea" required>42, 12th Main Road, Indiranagar, Bengaluru 560038</textarea></div>
              <div class="form-group"><label>Instructions (optional)</label><input id="coInst" class="input" placeholder="Leave at door, ring once..."></div>
              <div class="form-group"><label>Rider Tip</label><div class="tip-pills">${[0,20,40,60].map((t) => `<button type="button" class="pill-btn ${ui.tip === t ? "active" : ""}" onclick="SPA.setUI('tip',${t})">${t === 0 ? "No tip" : "₹" + t}</button>`).join("")}</div></div>
              <div class="form-group"><label>Payment Method</label><div class="payment-pills">${["UPI","Card","Cash on Delivery"].map((p) => `<button type="button" class="pill-btn ${ui.pay === p ? "active" : ""}" onclick="SPA.setUI('pay','${p}')">${p}</button>`).join("")}</div></div>
              <button type="submit" class="btn btn-primary btn-block btn-lg">Place Order · ${money(bill.total)}</button>
            </form>
          </div>
        </div>
        <aside><div class="card" style="position:sticky;top:92px;">
          <h3 class="card-title">Apply Promo Code</h3>
          <div style="display:flex;gap:8px;margin-bottom:10px;"><input id="promoInput" class="input mono" value="${esc(db.cart.promo_code)}" placeholder="BYTE20"><button class="btn btn-dark" onclick="SPA.applyPromo(document.getElementById('promoInput').value)">Apply</button></div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:18px;">${Object.values(PROMOS).map((p) => `<button class="filter-chip" style="padding:5px 10px;font-size:0.76rem;" onclick="SPA.applyPromo('${p.code}')">${p.code}</button>`).join("")}</div>
          <h3 class="card-title" style="padding-top:12px;border-top:1px solid var(--border);">Bill Summary</h3>
          <div class="bill-line"><span>Item subtotal</span><span>${money(bill.subtotal)}</span></div>
          ${bill.discount > 0 ? `<div class="bill-line discount"><span>Promo (${bill.promo_code})</span><span>−${money(bill.discount)}</span></div>` : ""}
          <div class="bill-line"><span>Delivery fee</span><span>${bill.delivery_fee === 0 ? "Free" : money(bill.delivery_fee)}</span></div>
          <div class="bill-line"><span>GST (5%)</span><span>${money(bill.tax)}</span></div>
          ${bill.tip > 0 ? `<div class="bill-line"><span>Rider tip</span><span>${money(bill.tip)}</span></div>` : ""}
          <div class="bill-total"><span>Total to Pay</span><span>${money(bill.total)}</span></div>
        </div></aside>
      </div></div></section>`;
  }

  function viewOrders() {
    const list = db.orders.filter((o) => ui.orderFilter === "all" || o.status === ui.orderFilter);
    return `
      <div class="page-header"><div class="container" style="display:flex;justify-content:space-between;align-items:flex-end;gap:14px;flex-wrap:wrap;">
        <div><h1>Your Orders</h1><p>Track active deliveries live or reorder past favorites in one click.</p></div>
        <div class="chip-row">${["all","Placed","Preparing","Out for Delivery","Delivered"].map((st) => `<button class="filter-chip ${ui.orderFilter === st ? "active" : ""}" onclick="SPA.setUI('orderFilter','${st}')">${st === "all" ? "All" : st}</button>`).join("")}</div>
      </div></div>
      <section class="section" style="padding-top:0;"><div class="container">
        ${list.map((o) => `
          <article class="order-card">
            <div class="order-card-head">
              <div><div class="mono" style="font-size:0.78rem;color:var(--ink-muted);font-weight:700;">${esc(o.order_id)}</div><h3 style="margin:2px 0 0;font-size:1.15rem;">${esc(o.restaurant_name)}</h3><div style="font-size:0.8rem;color:var(--ink-muted);">${esc((o.created_at || "").slice(0, 16).replace("T", " "))} UTC · ${esc(o.payment_method)}</div></div>
              <div style="text-align:right;"><span class="status-badge status-${slug(o.status)}">${esc(o.status)}</span>${o.eta_minutes && !["Delivered","Cancelled"].includes(o.status) ? `<div style="font-size:0.8rem;color:var(--ink-secondary);font-weight:700;margin-top:6px;">ETA ~${o.eta_minutes} mins</div>` : ""}</div>
            </div>
            <div class="order-items-inline">${o.items.map((i) => `<span style="margin-right:12px;"><strong>${i.quantity}×</strong> ${esc(i.name)}</span>`).join("")}</div>
            <div class="order-card-foot">
              <div><span style="font-size:0.82rem;color:var(--ink-muted);">Total:</span><strong style="font-size:1.05rem;margin-left:4px;">${money(o.total)}</strong></div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;"><button class="btn btn-outline btn-sm" onclick="SPA.reorder('${esc(o.order_id)}')">Reorder</button><button class="btn btn-primary btn-sm" onclick="SPA.nav('order','${esc(o.order_id)}')">Track Order →</button></div>
            </div>
          </article>`).join("") || `<div class="empty-state"><h3>No matching orders</h3></div>`}
      </div></section>`;
  }

  function viewOrderDetail(oid) {
    const o = db.orders.find((x) => x.order_id === oid) || db.orders[0];
    if (!o) return viewOrders();
    const curIdx = STATUSES.indexOf(o.status);
    const notifs = db.notifications.filter((n) => n.order_id === o.order_id);
    return `
      <div class="page-header"><div class="container" style="display:flex;justify-content:space-between;align-items:flex-end;gap:14px;flex-wrap:wrap;">
        <div><a href="#orders" onclick="return SPA.nav('orders')" style="font-size:0.84rem;font-weight:700;color:var(--ink-muted);">← Back to orders</a><h1 style="margin-top:4px;">${esc(o.restaurant_name)}</h1><p class="mono" style="font-size:0.85rem;">Order ID: ${esc(o.order_id)}</p></div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <span class="status-badge status-${slug(o.status)}" style="font-size:0.86rem;padding:7px 14px;">${esc(o.status)}</span>
          <button class="btn btn-outline btn-sm" onclick="SPA.reorder('${esc(o.order_id)}')">Reorder</button>
          ${["Placed","Confirmed"].includes(o.status) ? `<button class="btn btn-danger btn-sm" onclick="SPA.advanceOrder('${esc(o.order_id)}','Cancelled')">Cancel Order</button>` : ""}
        </div>
      </div></div>
      <section class="section" style="padding-top:0;"><div class="container"><div class="checkout-grid">
        <div>
          <div class="card" style="margin-bottom:20px;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;"><h3 class="card-title" style="margin:0;">Live Delivery Progress</h3><span style="font-weight:800;color:var(--accent);">${o.status === "Delivered" ? "Arrived safely" : o.status === "Cancelled" ? "Order cancelled" : `Est. ${o.eta_minutes} mins away`}</span></div>
            ${o.status === "Cancelled" ? `<div class="alert alert-error" style="margin-top:16px;">Order cancelled.</div>` : `
              <div class="tracker-steps">${STATUSES.map((st, idx) => `<div class="tracker-step ${idx < curIdx ? "done" : idx === curIdx ? "current" : ""}"><div class="step-circle">${idx < curIdx ? "✓" : idx + 1}</div><div class="step-label">${st}</div></div>`).join("")}</div>
              ${o.status !== "Delivered" ? `<div style="margin-top:18px;padding:12px 14px;border-radius:var(--radius-sm);background:var(--bg);border:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;"><span style="font-size:0.84rem;color:var(--ink-secondary);">Simulate kitchen/rider milestone (triggers SNS alert):</span><button class="btn btn-dark btn-sm" onclick="SPA.advanceOrder('${esc(o.order_id)}')">Advance Status →</button></div>` : ""}`}
          </div>
          ${o.rider ? `<div class="card" style="margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;"><div><div style="font-size:0.74rem;font-weight:700;color:var(--ink-muted);text-transform:uppercase;">Assigned Rider</div><strong style="font-size:1.05rem;">${esc(o.rider.name)}</strong><div style="font-size:0.86rem;color:var(--ink-secondary);">${esc(o.rider.vehicle)}</div></div><span class="mono" style="font-size:0.86rem;font-weight:700;color:var(--veg);">${esc(o.rider.phone)}</span></div>` : ""}
          <div class="card" style="margin-bottom:20px;"><h3 class="card-title">Status Timeline</h3><ul class="timeline-list">${[...o.status_history].reverse().map((h) => `<li><strong>${esc(h.status)}</strong><span style="font-size:0.78rem;color:var(--ink-muted);margin-left:8px;">${esc((h.timestamp || "").slice(0, 19).replace("T", " "))} UTC</span><div style="font-size:0.87rem;color:var(--ink-secondary);">${esc(h.note)}</div></li>`).join("")}</ul></div>
          <div class="card"><div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;"><h3 class="card-title" style="margin:0;">SNS Alerts for This Order</h3><a href="#notifications" onclick="return SPA.nav('notifications')" style="font-size:0.82rem;font-weight:700;color:var(--accent);">Open full feed →</a></div>
            ${notifs.map((n) => `<div style="padding:12px;border:1px solid var(--border);border-radius:var(--radius-sm);margin-bottom:10px;background:var(--bg);"><div style="display:flex;justify-content:space-between;margin-bottom:4px;"><strong class="mono" style="font-size:0.78rem;">${esc(n.event_type)}</strong><span class="status-badge status-simulated">${esc(n.status)}</span></div><div style="font-size:0.86rem;font-weight:600;">${esc(n.subject)}</div><div style="font-size:0.82rem;color:var(--ink-secondary);">${esc(n.message)}</div></div>`).join("") || `<p style="color:var(--ink-muted);font-size:0.88rem;margin:0;">No alerts yet.</p>`}
          </div>
        </div>
        <aside><div class="card" style="position:sticky;top:92px;">
          <h3 class="card-title">Order Receipt</h3>
          ${o.items.map((i) => `<div class="bill-line"><span><span class="diet-dot ${i.is_veg ? "" : "nonveg"}" style="vertical-align:middle;margin-right:6px;"></span>${i.quantity}× ${esc(i.name)}</span><span>${money(i.price * i.quantity)}</span></div>`).join("")}
          <hr style="border:none;border-top:1px solid var(--border);margin:12px 0;">
          <div class="bill-line"><span>Subtotal</span><span>${money(o.subtotal)}</span></div>
          ${o.discount > 0 ? `<div class="bill-line discount"><span>Promo (${esc(o.promo_code)})</span><span>−${money(o.discount)}</span></div>` : ""}
          <div class="bill-line"><span>Delivery fee</span><span>${o.delivery_fee === 0 ? "Free" : money(o.delivery_fee)}</span></div>
          <div class="bill-line"><span>GST (5%)</span><span>${money(o.tax)}</span></div>
          ${o.tip > 0 ? `<div class="bill-line"><span>Rider tip</span><span>${money(o.tip)}</span></div>` : ""}
          <div class="bill-total"><span>Total (${esc(o.payment_method)})</span><span>${money(o.total)}</span></div>
          <div style="margin-top:18px;padding-top:14px;border-top:1px solid var(--border);font-size:0.85rem;"><strong>Deliver to</strong><div style="color:var(--ink-secondary);">${esc(o.customer_name)}</div><div style="color:var(--ink-secondary);">${esc(o.delivery_address)}</div></div>
        </div></aside>
      </div></div></section>`;
  }

  function viewPartner() {
    const rev = db.orders.filter((o) => o.status !== "Cancelled").reduce((s, o) => s + Number(o.total || 0), 0);
    const active = db.orders.filter((o) => !["Delivered","Cancelled"].includes(o.status)).length;
    const openR = db.restaurants.filter((r) => r.is_open).length;
    return `
      <div class="page-header"><div class="container"><h1>Partner &amp; Operations Console</h1><p>Manage incoming order fulfillment, restaurants, menu CRUD, and DynamoDB table design.</p></div></div>
      <section class="section" style="padding-top:0;"><div class="container">
        <div class="kpi-grid">
          <div class="kpi-card"><span>Total Revenue</span><strong>₹${Math.round(rev)}</strong></div>
          <div class="kpi-card"><span>Active Orders</span><strong>${active}</strong></div>
          <div class="kpi-card"><span>Open Kitchens</span><strong>${openR} / ${db.restaurants.length}</strong></div>
          <div class="kpi-card"><span>SNS Alerts Sent</span><strong>${db.notifications.length}</strong></div>
        </div>
        <div class="tabs-bar">
          ${[["orders-tab",`Live Orders (${db.orders.length})`],["menu-tab",`Menu CRUD (${db.menu_items.length})`],["rest-tab",`Restaurants (${db.restaurants.length})`],["cloud-tab","AWS & DynamoDB"]].map(([id, lbl]) => `<button class="tab-btn ${ui.partnerTab === id ? "active" : ""}" onclick="SPA.setUI('partnerTab','${id}')">${lbl}</button>`).join("")}
        </div>
        ${ui.partnerTab === "orders-tab" ? `<div class="table-wrap"><table><thead><tr><th>Order ID</th><th>Customer</th><th>Kitchen</th><th>Total</th><th>Status</th><th>Action</th></tr></thead><tbody>${db.orders.map((o) => `<tr><td class="mono"><a href="#order/${esc(o.order_id)}" onclick="return SPA.nav('order','${esc(o.order_id)}')" style="color:var(--accent);font-weight:700;">${esc(o.order_id)}</a></td><td>${esc(o.customer_name)}</td><td>${esc(o.restaurant_name)}</td><td><strong>${money(o.total)}</strong></td><td><span class="status-badge status-${slug(o.status)}">${esc(o.status)}</span></td><td>${["Delivered","Cancelled"].includes(o.status) ? `<span style="font-size:0.8rem;color:var(--ink-muted);">Completed</span>` : `<button class="btn btn-dark btn-sm" onclick="SPA.advanceOrder('${esc(o.order_id)}')">Next Step →</button>`}</td></tr>`).join("")}</tbody></table></div>` : ""}
        ${ui.partnerTab === "menu-tab" ? `
          <div class="card" style="margin-bottom:16px;"><h3 class="card-title">Add Menu Dish</h3>
            <form onsubmit="SPA.addDish(event)" class="form-grid" style="align-items:end;">
              <div class="form-group" style="margin:0;"><label>Kitchen</label><select id="mRest" class="select">${db.restaurants.map((r) => `<option value="${esc(r.restaurant_id)}">${esc(r.name)}</option>`).join("")}</select></div>
              <div class="form-group" style="margin:0;"><label>Dish Name</label><input id="mName" class="input" placeholder="Truffle Garlic Bread" required></div>
              <div class="form-group" style="margin:0;"><label>Category</label><input id="mCat" class="input" value="Signatures"></div>
              <div class="form-group" style="margin:0;"><label>Price (₹)</label><input id="mPrice" type="number" min="1" class="input" placeholder="299" required></div>
              <div class="form-group full" style="margin:0;"><label>Description</label><input id="mDesc" class="input" placeholder="Short appetizing description..."></div>
              <label class="check-label"><input type="checkbox" id="mVeg" checked> Vegetarian</label>
              <div><button class="btn btn-primary" type="submit">+ Add Dish</button></div>
            </form>
          </div>
          <div class="table-wrap"><table><thead><tr><th>Dish</th><th>Kitchen</th><th>Category</th><th>Price</th><th>Available</th><th>Actions</th></tr></thead><tbody>${db.menu_items.map((m) => { const r = getRest(m.restaurant_id); return `<tr><td><div style="display:flex;align-items:center;gap:8px;"><span class="diet-dot ${m.is_veg ? "" : "nonveg"}"></span><strong>${esc(m.name)}</strong></div></td><td>${esc(r ? r.name : "")}</td><td>${esc(m.category)}</td><td><strong>₹${Math.round(m.price)}</strong></td><td><button class="status-badge ${m.is_available ? "status-delivered" : "status-cancelled"}" style="border:none;cursor:pointer;" onclick="SPA.toggleDish('${esc(m.item_id)}')">${m.is_available ? "Available" : "Sold Out"}</button></td><td><button class="btn btn-danger btn-sm" onclick="SPA.deleteDish('${esc(m.item_id)}')">Delete</button></td></tr>`; }).join("")}</tbody></table></div>` : ""}
        ${ui.partnerTab === "rest-tab" ? `<div class="table-wrap"><table><thead><tr><th>Kitchen</th><th>Cuisine</th><th>ETA / Fee</th><th>Rating</th><th>Status</th></tr></thead><tbody>${db.restaurants.map((r) => `<tr><td><strong>${esc(r.name)}</strong><div style="font-size:0.78rem;color:var(--ink-muted);">${esc(r.address)}</div></td><td>${esc(r.cuisine)}</td><td>${r.delivery_time_min} min · ₹${Math.round(r.delivery_fee)}</td><td><span class="rating-pill">★ ${r.rating}</span></td><td><button class="status-badge ${r.is_open ? "status-delivered" : "status-cancelled"}" style="border:none;cursor:pointer;" onclick="SPA.toggleRest('${esc(r.restaurant_id)}')">${r.is_open ? "Open" : "Closed"}</button></td></tr>`).join("")}</tbody></table></div>` : ""}
        ${ui.partnerTab === "cloud-tab" ? `<div class="table-wrap"><table><thead><tr><th>Entity</th><th>DynamoDB Table</th><th>Partition Key</th><th>Sort Key / GSI</th></tr></thead><tbody>${TABLES.map(([e,t,pk,sk]) => `<tr><td>${e}</td><td class="mono">${t}</td><td class="mono">${pk}</td><td class="mono">${sk}</td></tr>`).join("")}</tbody></table></div>` : ""}
      </div></section>`;
  }

  function viewNotifications() {
    const list = db.notifications.filter((n) => ui.notifFilter === "all" || n.event_type === ui.notifFilter);
    return `
      <div class="page-header"><div class="container"><h1>Amazon SNS Alert Feed &amp; Cloud Status</h1><p>Inspect every simulated order notification payload and test connectivity alerts live.</p></div></div>
      <section class="section" style="padding-top:0;"><div class="container">
        <div class="card" style="margin-bottom:22px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:12px;">
            <div><span class="mode-chip" style="margin-bottom:8px;"><span class="dot"></span>Interactive Browser Demo</span><p style="margin:6px 0 0;color:var(--ink-secondary);font-size:0.9rem;">All data persists in your browser's localStorage. Full Python Flask + Boto3 + EC2/DynamoDB/IAM/SNS backend is available in the linked GitHub repo.</p></div>
            <button class="btn btn-primary btn-sm" onclick="SPA.sendTestSNS()">Send Test SNS Alert</button>
          </div>
          <div class="notif-meta-grid"><div>AWS Region<code>ap-south-1</code></div><div>SNS Topic ARN<code>arn:aws:sns:ap-south-1:000000000000:bytebite-order-events</code></div><div>Storage Backend<code>localStorage (GitHub Pages Demo)</code></div></div>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px;">
          <div class="chip-row">${[["all","All Events"],["ORDER_PLACED","Placed"],["ORDER_PREPARING","Preparing"],["ORDER_OUT_FOR_DELIVERY","Dispatched"],["ORDER_DELIVERED","Delivered"],["TEST_ALERT","Test Alerts"]].map(([k,l]) => `<button class="filter-chip ${ui.notifFilter === k ? "active" : ""}" onclick="SPA.setUI('notifFilter','${k}')">${l}</button>`).join("")}</div>
          <span style="font-size:0.84rem;color:var(--ink-muted);">${list.length} event(s)</span>
        </div>
        ${list.map((n) => `<article class="notif-card">
          <div class="notif-head"><div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;"><span class="mono" style="font-weight:700;font-size:0.82rem;color:var(--accent);">${esc(n.event_type)}</span><span class="status-badge status-simulated">${esc(n.status)}</span></div><div style="display:flex;align-items:center;gap:10px;"><span style="font-size:0.78rem;color:var(--ink-muted);">${esc((n.created_at || "").slice(0, 19).replace("T", " "))} UTC</span><button class="btn btn-ghost btn-sm" onclick="SPA.deleteNotif('${esc(n.notification_id)}')">Delete</button></div></div>
          <h4 style="margin:0 0 4px;">${esc(n.subject)}</h4>
          <p style="margin:0;font-size:0.9rem;color:var(--ink-secondary);">${esc(n.message)}</p>
          <div class="notif-meta-grid"><div>Recipient<code>${esc(n.recipient)}</code></div><div>SNS Message ID<code>${esc(n.sns_message_id)}</code></div><div>Order ID<code>${n.order_id ? `<a href="#order/${esc(n.order_id)}" onclick="return SPA.nav('order','${esc(n.order_id)}')" style="color:var(--accent);">${esc(n.order_id)}</a>` : "—"}</code></div></div>
          <pre class="payload-pre">${esc(JSON.stringify(n.attributes, null, 2))}</pre>
        </article>`).join("") || `<div class="empty-state"><h3>No matching alerts</h3></div>`}
      </div></section>`;
  }

  function render() {
    document.querySelectorAll(".nav-link[data-nav]").forEach((el) => {
      const target = el.dataset.nav;
      el.classList.toggle("active", view === target || (view === "restaurant" && target === "restaurants") || (view === "order" && target === "orders"));
    });
    const root = document.getElementById("appRoot");
    if (view === "home") root.innerHTML = viewHome();
    else if (view === "restaurants") root.innerHTML = viewRestaurants();
    else if (view === "restaurant") root.innerHTML = viewRestaurant(param);
    else if (view === "cart") root.innerHTML = viewCart();
    else if (view === "orders") root.innerHTML = viewOrders();
    else if (view === "order") root.innerHTML = viewOrderDetail(param);
    else if (view === "partner") root.innerHTML = viewPartner();
    else if (view === "notifications") root.innerHTML = viewNotifications();
    else root.innerHTML = viewHome();
    save();
  }

  function nav(nextView, nextParam = "") {
    view = nextView;
    param = nextParam;
    if (nextView === "partner" && nextParam) ui.partnerTab = nextParam;
    document.getElementById("navLinks")?.classList.remove("open");
    render();
    window.scrollTo({ top: 0, behavior: "smooth" });
    return false;
  }

  window.addEventListener("DOMContentLoaded", () => {
    const h = (location.hash || "#home").slice(1);
    if (h.startsWith("restaurant/")) nav("restaurant", h.split("/")[1]);
    else if (h.startsWith("order/")) nav("order", h.split("/")[1]);
    else if (["home","restaurants","cart","orders","partner","notifications"].includes(h)) nav(h);
    else nav("home");
    renderBag();
  });

  return {
    nav, render, addToCart, setQty, clearCart, applyPromo, placeOrder, advanceOrder, reorder,
    submitReview, addDish, toggleDish, deleteDish, toggleRest, deleteNotif,
    setHomeCuisine: (c) => { ui.homeCuisine = c; render(); },
    searchHome: () => { ui.dirQ = document.getElementById("heroSearchInput").value.trim(); nav("restaurants"); },
    setDir: (k, v) => { ui[k] = v; render(); },
    setUI: (k, v) => { ui[k] = v; render(); },
    copyPromo: (code) => { if (navigator.clipboard) navigator.clipboard.writeText(code).catch(() => {}); toast(`Promo ${code} copied! Apply it in your bag.`, "success"); },
    sendTestSNS: () => { emitSNS("TEST_ALERT", "", "[byte&bite] Live SNS Verification Alert", "Connectivity test triggered from the SNS Alert Feed console.", "ops@bytebite.app", { source: "github_pages_demo" }); toast("SNS event emitted (SIMULATED).", "success"); render(); },
    toggleBag: (open) => { document.getElementById("cartDrawer").classList.toggle("open", open); document.getElementById("globalOverlay").classList.toggle("open", open); if (open) renderBag(); },
    closeOverlays: () => { document.getElementById("cartDrawer").classList.remove("open"); document.getElementById("globalOverlay").classList.remove("open"); },
    resetDemo: () => { localStorage.removeItem(STORE_KEY); db = loadState(); toast("Demo data reset!", "success"); nav("home"); },
  };
})();
