/* byte&bite — Interactive Frontend Controller */

const BB = (() => {
  const esc = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const money = (val) => `₹${Number(val || 0).toFixed(2).replace(/\.00$/, "")}`;

  const statusSlug = (s) => String(s || "").toLowerCase().replace(/\s+/g, "-");

  function toast(message, type = "default") {
    let wrap = document.getElementById("toastContainer");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "toastContainer";
      wrap.className = "toast-container";
      document.body.appendChild(wrap);
    }
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    wrap.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(8px)";
      setTimeout(() => el.remove(), 220);
    }, 3400);
  }

  async function api(url, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const resp = await fetch(url, opts);
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok) {
      const err = new Error(data.error || `Request failed (${resp.status})`);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function updateCartBadges(count) {
    document.querySelectorAll("[data-cart-count]").forEach((el) => {
      el.textContent = count;
    });
  }

  function renderDrawerCart(cart) {
    updateCartBadges(cart.item_count || 0);
    const body = document.getElementById("cartDrawerBody");
    const foot = document.getElementById("cartDrawerFoot");
    if (!body || !foot) return;

    if (!cart.items || cart.items.length === 0) {
      body.innerHTML = `
        <div class="empty-state" style="margin-top:32px;padding:36px 18px;">
          <h3>Your bag is empty</h3>
          <p>Add dishes from our curated kitchens to get started.</p>
          <a href="/restaurants" class="btn btn-primary btn-sm">Browse Restaurants</a>
        </div>`;
      foot.innerHTML = "";
      return;
    }

    body.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;padding-bottom:10px;border-bottom:1px solid var(--border);margin-bottom:6px;">
        <div>
          <div style="font-size:0.74rem;color:var(--ink-muted);font-weight:700;text-transform:uppercase;">Ordering from</div>
          <strong>${esc(cart.restaurant_name)}</strong>
        </div>
        <button class="btn btn-ghost btn-sm" onclick="BB.clearCart()">Clear</button>
      </div>
      ${cart.items
        .map(
          (i) => `
        <div class="cart-item-row">
          <img src="${esc(i.image_url || "/static/images/hero_feast.jpg")}" alt="${esc(i.name)}">
          <div class="cart-item-meta">
            <h4 style="display:flex;align-items:center;gap:6px;">
              <span class="diet-dot ${i.is_veg ? "" : "nonveg"}"></span>
              ${esc(i.name)}
            </h4>
            <span>${money(i.price)} each</span>
          </div>
          <div class="qty-stepper">
            <button type="button" onclick="BB.setCartQty('${esc(i.item_id)}', ${i.quantity - 1})" aria-label="Decrease quantity">−</button>
            <span>${i.quantity}</span>
            <button type="button" onclick="BB.setCartQty('${esc(i.item_id)}', ${i.quantity + 1})" aria-label="Increase quantity">+</button>
          </div>
        </div>`
        )
        .join("")}`;

    foot.innerHTML = `
      <div class="bill-line"><span>Subtotal</span><span>${money(cart.subtotal)}</span></div>
      ${cart.discount > 0 ? `<div class="bill-line discount"><span>Promo (${esc(cart.promo_code)})</span><span>−${money(cart.discount)}</span></div>` : ""}
      <div class="bill-line"><span>Delivery fee</span><span>${cart.delivery_fee === 0 ? "Free" : money(cart.delivery_fee)}</span></div>
      <div class="bill-line"><span>GST (5%)</span><span>${money(cart.tax)}</span></div>
      <div class="bill-total"><span>To pay</span><span>${money(cart.total)}</span></div>
      <a href="/cart" class="btn btn-primary btn-block btn-lg" style="margin-top:14px;">Proceed to Checkout</a>`;
  }

  async function refreshCart() {
    try {
      const cart = await api("/api/cart");
      renderDrawerCart(cart);
      return cart;
    } catch (e) {
      console.warn("Cart refresh failed:", e);
      return null;
    }
  }

  async function addToCart(itemId, restaurantId, qty = 1, openDrawer = false) {
    try {
      const res = await api("/api/cart/items", {
        method: "POST",
        body: JSON.stringify({ item_id: itemId, restaurant_id: restaurantId, quantity: qty }),
      });
      renderDrawerCart(res);
      toast(res.message || "Added to your bag", "success");
      if (openDrawer) toggleCartDrawer(true);
      if (typeof window.onCartUpdated === "function") window.onCartUpdated(res);
      return res;
    } catch (err) {
      if (err.status === 409 && err.data && err.data.code === "DIFFERENT_RESTAURANT") {
        const ok = window.confirm(
          `Your bag already has items from ${err.data.current_restaurant}. Replace it with items from ${err.data.new_restaurant}?`
        );
        if (!ok) return null;
        const res = await api("/api/cart/items", {
          method: "POST",
          body: JSON.stringify({
            item_id: itemId,
            restaurant_id: restaurantId,
            quantity: qty,
            replace_cart: true,
          }),
        });
        renderDrawerCart(res);
        toast(res.message || "Bag replaced and item added", "success");
        if (openDrawer) toggleCartDrawer(true);
        if (typeof window.onCartUpdated === "function") window.onCartUpdated(res);
        return res;
      }
      toast(err.message, "error");
      return null;
    }
  }

  async function setCartQty(itemId, qty) {
    try {
      const res = await api(`/api/cart/items/${encodeURIComponent(itemId)}`, {
        method: "PUT",
        body: JSON.stringify({ quantity: qty }),
      });
      renderDrawerCart(res);
      if (typeof window.onCartUpdated === "function") window.onCartUpdated(res);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function clearCart() {
    try {
      const res = await api("/api/cart", { method: "DELETE" });
      renderDrawerCart(res);
      toast("Bag cleared");
      if (typeof window.onCartUpdated === "function") window.onCartUpdated(res);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function closeAllOverlays() {
    document.getElementById("globalOverlay")?.classList.remove("open");
    document.getElementById("cartDrawer")?.classList.remove("open");
    document.querySelectorAll(".modal.open").forEach((m) => m.classList.remove("open"));
  }

  function toggleCartDrawer(open) {
    const drawer = document.getElementById("cartDrawer");
    const overlay = document.getElementById("globalOverlay");
    if (!drawer || !overlay) return;
    const shouldOpen = open !== undefined ? open : !drawer.classList.contains("open");
    closeAllOverlays();
    if (shouldOpen) {
      drawer.classList.add("open");
      overlay.classList.add("open");
      refreshCart();
    }
  }

  function openModal(id) {
    const modal = document.getElementById(id);
    const overlay = document.getElementById("globalOverlay");
    if (!modal || !overlay) return;
    closeAllOverlays();
    modal.classList.add("open");
    overlay.classList.add("open");
  }

  function switchAuthTab(mode) {
    const loginForm = document.getElementById("loginForm");
    const regForm = document.getElementById("registerForm");
    document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.authTab === mode);
    });
    if (loginForm && regForm) {
      loginForm.style.display = mode === "login" ? "block" : "none";
      regForm.style.display = mode === "register" ? "block" : "none";
    }
  }

  function fillDemoCreds(email, password) {
    switchAuthTab("login");
    const emailEl = document.getElementById("loginEmail");
    const pwEl = document.getElementById("loginPassword");
    if (emailEl) emailEl.value = email;
    if (pwEl) pwEl.value = password;
  }

  async function submitLogin(e) {
    e.preventDefault();
    const email = document.getElementById("loginEmail").value.trim();
    const password = document.getElementById("loginPassword").value;
    const errBox = document.getElementById("authError");
    errBox.style.display = "none";
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      toast(res.message || "Signed in!", "success");
      setTimeout(() => window.location.reload(), 300);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.style.display = "block";
    }
  }

  async function submitRegister(e) {
    e.preventDefault();
    const errBox = document.getElementById("authError");
    errBox.style.display = "none";
    const payload = {
      name: document.getElementById("regName").value.trim(),
      email: document.getElementById("regEmail").value.trim(),
      phone: document.getElementById("regPhone").value.trim(),
      password: document.getElementById("regPassword").value,
      role: document.getElementById("regRole").value,
      address: document.getElementById("regAddress").value.trim(),
    };
    try {
      const res = await api("/api/auth/register", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      toast(res.message || "Account created!", "success");
      setTimeout(() => window.location.reload(), 350);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.style.display = "block";
    }
  }

  async function logout() {
    try {
      await api("/api/auth/logout", { method: "POST" });
      toast("Signed out");
      setTimeout(() => window.location.reload(), 250);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async function reorder(orderId) {
    try {
      const res = await api(`/api/orders/${encodeURIComponent(orderId)}/reorder`, { method: "POST" });
      toast(res.message || "Order added to your bag", "success");
      window.location.href = "/cart";
    } catch (err) {
      toast(err.message, "error");
    }
  }

  function copyPromo(code) {
    if (navigator.clipboard) {
      navigator.clipboard.writeText(code).catch(() => {});
    }
    toast(`Promo code ${code} copied! Apply it at checkout.`, "success");
  }

  function toggleMobileNav() {
    document.getElementById("navLinks")?.classList.toggle("open");
  }

  document.addEventListener("DOMContentLoaded", () => {
    refreshCart();
    document.getElementById("globalOverlay")?.addEventListener("click", closeAllOverlays);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeAllOverlays();
    });
  });

  return {
    esc,
    money,
    statusSlug,
    toast,
    api,
    refreshCart,
    renderDrawerCart,
    addToCart,
    setCartQty,
    clearCart,
    toggleCartDrawer,
    openModal,
    closeAllOverlays,
    switchAuthTab,
    fillDemoCreds,
    submitLogin,
    submitRegister,
    logout,
    reorder,
    copyPromo,
    toggleMobileNav,
  };
})();
