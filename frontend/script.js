const chatBox = document.getElementById("chat");
const form = document.getElementById("chat-form");
const input = document.getElementById("message");
const statusText = document.getElementById("status");
const micButton = document.getElementById("mic");
const productSection = document.getElementById("product-section");
const productsBox = document.getElementById("products");
const cartPanel = document.getElementById("cart-panel");
const cartItemsBox = document.getElementById("cart-items");
const cartCount = document.getElementById("cart-count");
const cartTotal = document.getElementById("cart-total");
const filterSearch = document.getElementById("filter-search");
const filterCategory = document.getElementById("filter-category");
const filterColor = document.getElementById("filter-color");
const filterSize = document.getElementById("filter-size");
const filterMin = document.getElementById("filter-min");
const filterMax = document.getElementById("filter-max");
let currentProducts = [];
let filterTimer = null;
const productsTitle = document.getElementById("products-title");
function setProductsTitle(text) { if (productsTitle) productsTitle.textContent = text; }

const API_BASE = "";
const SESSION_KEY = "fashion_shop_session_id";
let sessionId = localStorage.getItem(SESSION_KEY);
if (!sessionId) {
    sessionId = (crypto.randomUUID ? crypto.randomUUID() : `session-${Date.now()}`);
    localStorage.setItem(SESSION_KEY, sessionId);
}

let recorder = null;
let activeStream = null;
let audioChunks = [];
let isRecording = false;
let isProcessingVoice = false;

function addBubble(text, who) {
    const bubble = document.createElement("div");
    bubble.className = `bubble ${who}`;
    bubble.textContent = text;
    chatBox.appendChild(bubble);
    chatBox.scrollTop = chatBox.scrollHeight;
}
function setStatus(message) { statusText.textContent = message; }
function setMicLabel(label) { micButton.textContent = label; }
function setChatBusy(busy) { form.querySelector('button[type="submit"]').disabled = busy; }

function speak(text, responseLanguage = "english") {
    if (!("speechSynthesis" in window) || !text) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    const language = responseLanguage === "hindi" ? "hi-IN" :
                     responseLanguage === "hinglish" ? "hi-IN" : "en-IN";
    const voices = window.speechSynthesis.getVoices();
    const preferred = voices.find(v => v.lang.toLowerCase() === language.toLowerCase()) ||
                      voices.find(v => v.lang.toLowerCase().startsWith(language.slice(0,2)));
    if (preferred) utterance.voice = preferred;
    utterance.lang = language;
    utterance.rate = 0.94;
    utterance.pitch = 1;
    window.speechSynthesis.speak(utterance);
}

async function readResponse(response) {
    let data;
    try { data = await response.json(); }
    catch { throw new Error("The server returned an invalid response."); }
    if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
    return data;
}

function safeImageUrl(value) {
    try {
        const url = new URL(value, window.location.origin);
        return ["http:", "https:"].includes(url.protocol) ? url.href : "";
    } catch { return ""; }
}

function renderProducts(products) {
    currentProducts = Array.isArray(products) ? products : [];
    productsBox.replaceChildren();
    if (!currentProducts.length) {
        const empty = document.createElement("p");
        empty.textContent = "No products match these filters.";
        productsBox.append(empty);
        productSection.hidden = false;
        return;
    }
    productSection.hidden = false;
    currentProducts.forEach(product => {
        const card = document.createElement("article");
        card.className = "product-card";
        const img = document.createElement("img");
        img.alt = product.name;
        const placeholder = "data:image/svg+xml;charset=UTF-8," + encodeURIComponent(
            `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="500"><rect width="100%" height="100%" fill="#BFBAB6"/><text x="50%" y="50%" text-anchor="middle" dominant-baseline="middle" fill="#565957" font-family="Arial" font-size="22">Add product image in Admin</text></svg>`
        );
        img.src = safeImageUrl(product.image_url) || placeholder;
        img.loading = "lazy";
        img.onerror = () => { img.onerror = null; img.src = placeholder; };
        const photo = document.createElement("div");
        photo.className = "ph";
        photo.append(img);
        const label = document.createElement("div");
        label.className = "clabel";
        const square = document.createElement("i");
        square.className = "sq";
        label.append(square, document.createTextNode(product.category || "Clothing"));
        const title = document.createElement("h3");
        title.textContent = product.name;
        const detail = document.createElement("p");
        detail.textContent = `${product.color || ""} · Sizes ${product.size || "Ask shop"}`;
        const price = document.createElement("strong");
        const soldOut = Number(product.stock) <= 0;
        const amount = `₹${Math.round(Number(product.price)).toLocaleString("en-IN")}`;
        price.textContent = soldOut ? `${amount} · Sold out` : amount;
        const actions = document.createElement("div");
        actions.className = "product-actions";
        const save = saveButton(product);
        if (soldOut) {
            card.classList.add("sold-out");
            const notify = document.createElement("button");
            notify.textContent = "Notify me";
            notify.addEventListener("click", () => notify.replaceWith(backInStockForm(product)));
            actions.append(notify, save);
            card.append(photo, label, title, detail, price, actions);
            productsBox.appendChild(card);
            return;
        }
        const sizes = String(product.size || "").split(",").map(s => s.trim()).filter(Boolean);
        let sizeSelect = null;
        if (sizes.length) {
            sizeSelect = document.createElement("select");
            sizeSelect.className = "size-select";
            sizeSelect.setAttribute("aria-label", `Size for ${product.name}`);
            sizeSelect.add(new Option("Size", ""));
            sizes.forEach(s => sizeSelect.add(new Option(s, s)));
            actions.append(sizeSelect);
        }
        const add = document.createElement("button");
        add.textContent = "Add to cart";
        add.addEventListener("click", () => {
            if (sizeSelect && !sizeSelect.value) {
                setStatus(`Please choose a size for ${product.name}.`);
                sizeSelect.focus();
                return;
            }
            addCart(product.id, sizeSelect ? sizeSelect.value : "");
        });
        const recommend = document.createElement("button");
        recommend.textContent = "Similar items";
        recommend.className = "secondary";
        recommend.addEventListener("click", () => loadRecommendations(product.id));
        actions.append(add, recommend, save);
        card.append(photo, label, title, detail, price, actions);
        productsBox.appendChild(card);
    });
}

// ------------------------------ wishlist ------------------------------
let savedIds = new Set();

function showSavedCount() {
    document.getElementById("saved-count").textContent = savedIds.size;
}

async function loadWishlist() {
    try {
        const data = await readResponse(await fetch(`/api/wishlist/${encodeURIComponent(sessionId)}`));
        savedIds = new Set(data.products.map(p => p.id));
        showSavedCount();
        return data.products;
    } catch (e) { setStatus(e.message); return []; }
}

function saveButton(product) {
    const button = document.createElement("button");
    button.className = "secondary save-button";
    const paint = () => {
        const saved = savedIds.has(product.id);
        button.textContent = saved ? "♥ Saved" : "♡ Save";
        button.setAttribute("aria-pressed", String(saved));
        button.setAttribute("aria-label", `${saved ? "Remove" : "Save"} ${product.name} ${saved ? "from" : "to"} your saved items`);
    };
    paint();
    button.addEventListener("click", async () => {
        const saved = savedIds.has(product.id);
        try {
            const data = await readResponse(await fetch(
                saved ? `/api/wishlist/${encodeURIComponent(sessionId)}/${product.id}` : "/api/wishlist",
                saved ? {method: "DELETE"} : {method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({session_id: sessionId, product_id: product.id})}));
            savedIds = new Set(data.products.map(p => p.id));
            showSavedCount(); paint();
        } catch (e) { setStatus(e.message); }
    });
    return button;
}

function backInStockForm(product) {
    const form = document.createElement("form");
    form.className = "notify-form";
    const phone = document.createElement("input");
    phone.type = "tel"; phone.required = true; phone.placeholder = "Your phone number";
    phone.setAttribute("aria-label", `Phone number to tell you when ${product.name} is back`);
    const send = document.createElement("button");
    send.type = "submit"; send.textContent = "Tell me";
    const note = document.createElement("small");
    note.textContent = "One WhatsApp/SMS message when it's back. Nothing else.";
    form.append(phone, send, note);
    form.addEventListener("submit", async event => {
        event.preventDefault();
        send.disabled = true;
        try {
            await readResponse(await fetch("/api/back-in-stock", {method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({product_id: product.id, phone: phone.value})}));
            const done = document.createElement("small");
            done.textContent = `We'll message you when ${product.name} is back.`;
            form.replaceWith(done);
        } catch (e) { setStatus(e.message); send.disabled = false; }
    });
    return form;
}

document.getElementById("saved-toggle").addEventListener("click", async () => {
    const products = await loadWishlist();
    renderProducts(products);
    setProductsTitle("Your saved items");
    setStatus(products.length ? "Your saved items." : "You haven't saved anything yet. Use ♡ Save on a product.");
});

async function loadAllProducts() {
    const params = new URLSearchParams();
    if (filterSearch.value.trim()) params.set("q", filterSearch.value.trim());
    if (filterCategory.value) params.set("category", filterCategory.value);
    if (filterColor.value) params.set("color", filterColor.value);
    if (filterSize.value) params.set("size", filterSize.value);
    if (filterMin.value !== "") params.set("min_price", filterMin.value);
    if (filterMax.value !== "") params.set("max_price", filterMax.value);
    if (!params.has("q")) params.set("include_sold_out", "true");   // sold-out items last, with "Notify me"
    const data = await readResponse(await fetch(`/api/products?${params.toString()}`));
    renderProducts(data.products || []);
    setProductsTitle(params.has("q") ? `Results for “${params.get("q")}”` : "All products");
}
async function loadFilterOptions() {
    try {
        const data = await readResponse(await fetch("/api/products"));
        const products = data.products || [];
        const fill = (select, values, label) => {
            const selected = select.value;
            select.replaceChildren(new Option(label, ""));
            [...new Set(values.flatMap(v => String(v || "").split(",").map(x => x.trim()).filter(Boolean)))].sort()
                .forEach(value => select.add(new Option(value, value)));
            select.value = selected;
        };
        fill(filterCategory, products.map(p => p.category), "All categories");
        fill(filterColor, products.map(p => p.color), "All colours");
        fill(filterSize, products.map(p => p.size), "All sizes");
    } catch (e) { setStatus(e.message); }
}
function scheduleProductFilter() {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => loadAllProducts().catch(e => setStatus(e.message)), 250);
}
[filterSearch, filterCategory, filterColor, filterSize, filterMin, filterMax].forEach(control =>
    control.addEventListener(control === filterSearch ? "input" : "change", scheduleProductFilter)
);
document.getElementById("filter-clear").addEventListener("click", () => {
    filterSearch.value = ""; filterCategory.value = ""; filterColor.value = "";
    filterSize.value = ""; filterMin.value = ""; filterMax.value = "";
    loadAllProducts().catch(e => setStatus(e.message));
});

async function loadRecommendations(productId) {
    try {
        const data = await readResponse(await fetch(`${API_BASE}/api/recommendations/${productId}`));
        renderProducts(data.recommendations);
        setProductsTitle("Similar items");
        setStatus("Showing similar products.");
    } catch (e) { setStatus(e.message); }
}

async function addCart(productId, size = "") {
    try {
        await readResponse(await fetch("/api/cart/add", {
            method: "POST", headers: {"Content-Type":"application/json"},
            body: JSON.stringify({session_id: sessionId, product_id: productId, quantity: 1, size})
        }));
        await refreshCart();
        cartPanel.hidden = false;
        setStatus("Added to your cart.");
    } catch (e) { setStatus(e.message); }
}

async function refreshCart() {
    try {
        const cart = await readResponse(await fetch(`/api/cart/${encodeURIComponent(sessionId)}`));
        cartItemsBox.replaceChildren();
        let count = 0;
        cart.items.forEach(item => {
            count += item.quantity;
            const row = document.createElement("div");
            row.className = "cart-row";
            const info = document.createElement("span");
            const sizeLabel = item.size ? ` (${item.size})` : "";
            info.textContent = `${item.name}${sizeLabel} × ${item.quantity} — ₹${Number(item.subtotal).toFixed(0)}`;
            const remove = document.createElement("button");
            remove.textContent = "Remove";
            remove.className = "secondary";
            remove.addEventListener("click", async () => {
                const sizeParam = `?size=${encodeURIComponent(item.size || "")}`;
                await fetch(`/api/cart/${encodeURIComponent(sessionId)}/${item.product_id}${sizeParam}`, {method:"DELETE"});
                refreshCart();
            });
            row.append(info, remove);
            cartItemsBox.appendChild(row);
        });
        cartCount.textContent = count;
        cartTotal.textContent = `Total: ₹${Number(cart.total).toFixed(0)}`;
        if (!cart.items.length) cartItemsBox.textContent = "Your cart is empty.";
    } catch (e) { setStatus(e.message); }
}

// Keep the current cards when the assistant found no products (e.g. a policy
// question), and refresh the cart badge when the assistant changed the cart.
function showAssistantResult(data) {
    if (Array.isArray(data.products) && data.products.length) {
        renderProducts(data.products);
        setProductsTitle("Picked by the assistant");
    }
    if (data.cart_updated) refreshCart();
}

async function sendMessage(message) {
    const cleaned = message.trim();
    if (!cleaned) return;
    addBubble(cleaned, "customer");
    setStatus("Assistant is thinking...");
    setChatBusy(true);
    try {
        const data = await readResponse(await fetch("/chat", {
            method: "POST", headers: {"Content-Type":"application/json"},
            body: JSON.stringify({message: cleaned, session_id: sessionId})
        }));
        addBubble(data.reply, "assistant");
        showAssistantResult(data);
        speak(data.reply, data.response_language || "english");
        setStatus(data.cart_updated ? "Your cart was updated." : "Ready.");
    } catch (e) {
        addBubble(`Sorry, I could not connect. ${e.message}`, "assistant");
        setStatus("Connection error.");
    } finally { setChatBusy(false); }
}

form.addEventListener("submit", async event => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message) return;
    input.value = "";
    await sendMessage(message);
});

function getRecordingOptions() {
    if (!window.MediaRecorder?.isTypeSupported) return {};
    const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
    const mimeType = candidates.find(type => MediaRecorder.isTypeSupported(type));
    return mimeType ? {mimeType} : {};
}
function getRecordingExtension(mimeType) {
    const type = (mimeType || "").toLowerCase();
    if (type.includes("mp4")) return "m4a";
    if (type.includes("ogg")) return "ogg";
    if (type.includes("wav")) return "wav";
    return "webm";
}
function stopMicrophoneTracks() {
    if (activeStream) {
        activeStream.getTracks().forEach(track => track.stop());
        activeStream = null;
    }
}
async function processRecording(blob, mimeType) {
    if (!blob || blob.size === 0) { setStatus("No audio was recorded."); return; }
    isProcessingVoice = true;
    micButton.disabled = true;
    setStatus("Transcribing audio...");
    try {
        const formData = new FormData();
        formData.append("file", blob, `recording.${getRecordingExtension(mimeType)}`);
        formData.append("session_id", sessionId);
        const data = await readResponse(await fetch("/voice", {method:"POST", body:formData}));
        // Show the transcript separately so the customer can spot recognition errors.
        addBubble(`You said: ${data.transcript}`, "customer");
        addBubble(data.reply, "assistant");
        showAssistantResult(data);
        speak(data.reply, data.response_language || "english");
        const confidence = Number.isFinite(data.language_probability)
            ? ` · confidence ${Math.round(data.language_probability * 100)}%` : "";
        setStatus(`Detected language: ${data.detected_language || "unknown"}${confidence}. Check the transcript above.`);
    } catch (e) {
        addBubble(`Voice error: ${e.message}`, "assistant");
        setStatus(`Voice error: ${e.message}`);
    } finally {
        isProcessingVoice = false;
        micButton.disabled = false;
        setMicLabel("Speak");
    }
}
async function startRecording() {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        setStatus("Microphone recording is not supported in this browser."); return;
    }
    try {
        activeStream = await navigator.mediaDevices.getUserMedia({
            audio: {echoCancellation:true, noiseSuppression:true, autoGainControl:true}
        });
        recorder = new MediaRecorder(activeStream, getRecordingOptions());
        audioChunks = [];
        recorder.addEventListener("dataavailable", event => {
            if (event.data?.size) audioChunks.push(event.data);
        });
        recorder.addEventListener("stop", async () => {
            const mimeType = recorder?.mimeType || "audio/webm";
            const blob = new Blob(audioChunks, {type:mimeType});
            stopMicrophoneTracks();
            recorder = null; audioChunks = []; isRecording = false;
            await processRecording(blob, mimeType);
        }, {once:true});
        recorder.start();
        isRecording = true;
        setMicLabel("Stop");
        setStatus("Recording... Speak clearly, then click Stop.");
    } catch (e) {
        stopMicrophoneTracks(); recorder = null; isRecording = false;
        setMicLabel("Speak");
        setStatus(`Microphone permission/error: ${e.message}`);
    }
}
function stopRecording() {
    if (!recorder || recorder.state === "inactive") return;
    setStatus("Finishing recording...");
    setMicLabel("Wait…");
    recorder.stop();
}
micButton.addEventListener("click", async () => {
    if (isProcessingVoice) return;
    if (isRecording) stopRecording();
    else await startRecording();
});

document.getElementById("cart-toggle").addEventListener("click", () => {
    cartPanel.hidden = false; refreshCart();
});
document.getElementById("cart-close").addEventListener("click", () => cartPanel.hidden = true);


// ------------------------------ PAYMENTS ------------------------------------
const checkoutStatus = document.getElementById("checkout-status");
const payNowButton = document.getElementById("pay-now");
const placeOrderButton = document.getElementById("place-order");
let pendingOrderNumber = null;

async function loadPaymentOptions() {
    try {
        const config = await readResponse(await fetch("/api/payments/config"));
        const online = document.getElementById("pay-online-option");
        const cod = document.getElementById("pay-cod-option");
        online.hidden = !config.online_enabled;
        cod.hidden = !config.cod_enabled;
        document.getElementById("payment-test-note").hidden = !(config.online_enabled && config.test_mode);
        document.getElementById("whatsapp-updates-option").hidden = !config.order_updates_available;
        const first = [online, cod].find(option => !option.hidden);
        if (first) first.querySelector("input").checked = true;
        placeOrderButton.disabled = !first;
        if (!first) checkoutStatus.textContent = "Ordering is not available right now.";
    } catch (e) { checkoutStatus.textContent = e.message; }
}

function loadRazorpayScript() {
    return new Promise((resolve, reject) => {
        if (window.Razorpay) return resolve();
        const script = document.createElement("script");
        script.src = "https://checkout.razorpay.com/v1/checkout.js";
        script.onload = () => resolve();
        script.onerror = () => reject(new Error("Could not load the payment window. Check your internet connection."));
        document.head.appendChild(script);
    });
}

function minutesLeft(expiresAt) {
    const ms = new Date(expiresAt).getTime() - Date.now();
    return Number.isFinite(ms) ? Math.max(0, Math.ceil(ms / 60000)) : null;
}

function showPaymentPending(orderNumber, expiresAt, reason) {
    pendingOrderNumber = orderNumber;
    payNowButton.hidden = false;
    const left = minutesLeft(expiresAt);
    const time = left === null ? "" : ` within ${left} minute${left === 1 ? "" : "s"}`;
    checkoutStatus.textContent = `${reason ? reason + " " : ""}Order ${orderNumber} is waiting for payment. ` +
        `Click Pay now${time}; after that the items go back to your cart.`;
}

async function openPayment(orderNumber, payment) {
    await loadRazorpayScript();
    const checkout = new window.Razorpay({
        key: payment.key_id,
        order_id: payment.razorpay_order_id,
        amount: payment.amount,
        currency: payment.currency,
        name: payment.name,
        description: payment.description,
        prefill: payment.prefill,
        handler: async response => {
            checkoutStatus.textContent = "Confirming your payment...";
            try {
                const result = await readResponse(await fetch("/api/payments/verify", {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({order_number: orderNumber, ...response})
                }));
                pendingOrderNumber = null;
                payNowButton.hidden = true;
                checkoutStatus.textContent = result.payment_status === "paid"
                    ? `Payment received. Order ${orderNumber} is confirmed. Keep the order number to track it.`
                    : `Payment received for order ${orderNumber}, but the order could not be filled. The shop will refund you.`;
            } catch (e) {
                checkoutStatus.textContent = `We could not confirm the payment yet (${e.message}). ` +
                    `If money was taken, the order is confirmed automatically within a few minutes.`;
            }
        },
        modal: {ondismiss: () => showPaymentPending(orderNumber, payment.expires_at, "Payment not completed.")}
    });
    checkout.on("payment.failed", response =>
        showPaymentPending(orderNumber, payment.expires_at, response.error?.description || "Payment failed."));
    checkout.open();
}

payNowButton.addEventListener("click", async () => {
    if (!pendingOrderNumber) return;
    try {
        const params = new URLSearchParams({session_id: sessionId});
        const payment = await readResponse(await fetch(
            `/api/payments/${encodeURIComponent(pendingOrderNumber)}/options?${params}`));
        await openPayment(pendingOrderNumber, payment);
    } catch (e) {
        checkoutStatus.textContent = e.message;
        payNowButton.hidden = true;
        pendingOrderNumber = null;
        refreshCart();
    }
});

document.getElementById("checkout-form").addEventListener("submit", async event => {
    event.preventDefault();
    const checkoutForm = event.currentTarget;
    const payload = Object.fromEntries(new FormData(checkoutForm).entries());
    payload.session_id = sessionId;
    payload.whatsapp_updates = checkoutForm.elements.whatsapp_updates.checked;
    checkoutStatus.textContent = "Placing your order...";
    placeOrderButton.disabled = true;
    try {
        const order = await readResponse(await fetch("/api/checkout", {
            method:"POST", headers:{"Content-Type":"application/json", ...accountHeaders()},
            body:JSON.stringify(payload)
        }));
        checkoutForm.reset();
        await refreshCart();
        if (customerCsrf) loadAccount();
        if (order.payment) {
            showPaymentPending(order.order_number, order.payment_expires_at);
            await openPayment(order.order_number, order.payment);
        } else {
            checkoutStatus.textContent = `Order ${order.order_number} received. Total ₹${order.total}, ` +
                `to be paid by cash on delivery. Keep the order number to track it.`;
        }
    } catch (e) {
        checkoutStatus.textContent = e.message;
        refreshCart();
    } finally {
        placeOrderButton.disabled = false;
        loadPaymentOptions();
    }
});

document.getElementById("track-order-form").addEventListener("submit", async event => {
    event.preventDefault();
    const number = document.getElementById("track-order-number").value.trim();
    const phone = document.getElementById("track-order-phone").value.trim();
    const output = document.getElementById("order-track-status");
    output.textContent = "Checking order...";
    try {
        const params = new URLSearchParams({phone});
        const order = await readResponse(await fetch(`/api/order/${encodeURIComponent(number)}?${params}`));
        const payment = {paid: "paid", cod: "cash on delivery", pending: "waiting for payment",
                         failed: "payment failed", refund_due: "refund due", cancelled: "cancelled"}[order.payment_status] || "";
        output.textContent = `Order ${order.order_number}: ${order.status} · Total ₹${order.total}` +
            (payment ? ` · Payment: ${payment}` : "");
    } catch (e) { output.textContent = e.message; }
});

window.addEventListener("beforeunload", () => {
    if (recorder && recorder.state !== "inactive") recorder.stop();
    stopMicrophoneTracks();
});
window.speechSynthesis?.addEventListener?.("voiceschanged", () => {});
// ------------------------------ Customer account ------------------------------
// The session is an HttpOnly cookie. The CSRF token stays in memory and is sent
// with every change made while signed in.
let customerCsrf = "";
let codePhone = "";
const accountSection = document.getElementById("account-section");
const accountStatus = document.getElementById("account-status");
const savedAddressSelect = document.getElementById("saved-address");
function accountHeaders() { return customerCsrf ? {"X-CSRF-Token": customerCsrf} : {}; }
async function accountApi(url, method = "GET", payload) {
    const options = {method, headers: {...accountHeaders()}, credentials: "same-origin"};
    if (payload !== undefined) { options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(payload); }
    return readResponse(await fetch(url, options));
}
function listItem(title, detail, action) {
    const li = document.createElement("li");
    const text = document.createElement("div");
    const strong = document.createElement("strong"); strong.textContent = title;
    const small = document.createElement("small"); small.textContent = detail;
    text.append(strong, small); li.append(text);
    if (action) li.append(action);
    return li;
}
function showAccountSignedOut() {
    customerCsrf = "";
    document.getElementById("account-signed-out").hidden = false;
    document.getElementById("account-signed-in").hidden = true;
    savedAddressSelect.hidden = true;
}
async function loadAccount() {
    const data = await accountApi("/api/account");
    document.getElementById("account-signed-out").hidden = true;
    document.getElementById("account-signed-in").hidden = false;
    document.getElementById("account-phone").textContent = `Signed in as ${data.customer.name || data.customer.phone}`;
    const orders = document.getElementById("account-orders"); orders.replaceChildren();
    if (!data.orders.length) orders.append(listItem("No orders yet", "Orders you place while signed in appear here."));
    data.orders.forEach(o => {
        const items = o.items.map(i => `${i.product_name}${i.size ? ` (${i.size})` : ""} ×${i.quantity}`).join(", ");
        orders.append(listItem(`${o.order_number} · ${o.status} · ₹${o.total}`,
            `${new Date(o.created_at).toLocaleDateString()} · ${items}`));
    });
    const list = document.getElementById("account-addresses"); list.replaceChildren();
    savedAddressSelect.replaceChildren(new Option("Use a saved address…", ""));
    data.addresses.forEach(a => {
        const remove = document.createElement("button");
        remove.type = "button"; remove.className = "secondary"; remove.textContent = "Remove";
        remove.addEventListener("click", async () => {
            try { await accountApi(`/api/account/addresses/${a.id}`, "DELETE"); await loadAccount(); }
            catch (e) { accountStatus.textContent = e.message; }
        });
        list.append(listItem(a.label || "Address", a.address, remove));
        savedAddressSelect.append(new Option(`${a.label || "Address"}: ${a.address.slice(0, 40)}`, a.address));
    });
    savedAddressSelect.hidden = !data.addresses.length;
    const checkout = document.getElementById("checkout-form").elements;
    if (!checkout.phone.value) checkout.phone.value = data.customer.phone;
    if (!checkout.customer_name.value && data.customer.name) checkout.customer_name.value = data.customer.name;
}
async function checkCustomerSession() {
    try {
        const s = await accountApi("/api/auth/customer/status");
        if (!s.signed_in && !s.available) return;           // sign-in not set up on this server
        accountSection.hidden = false;
        document.getElementById("account-toggle").hidden = false;
        if (s.signed_in) { customerCsrf = s.csrf_token; await loadAccount(); } else showAccountSignedOut();
    } catch (e) { /* the shop works without accounts */ }
}
document.getElementById("account-toggle").addEventListener("click", () => {
    cartPanel.hidden = false; refreshCart();
    accountSection.scrollIntoView({behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
});
document.getElementById("code-request-form").addEventListener("submit", async event => {
    event.preventDefault();
    codePhone = event.currentTarget.elements.phone.value.trim();
    accountStatus.textContent = "Sending code...";
    try {
        const r = await accountApi("/api/auth/customer/request-code", "POST", {phone: codePhone});
        accountStatus.textContent = `Code sent by ${r.channel}. It expires in 10 minutes.`;
        const verify = document.getElementById("code-verify-form");
        verify.hidden = false; verify.elements.code.focus();
    } catch (e) { accountStatus.textContent = e.message; }
});
document.getElementById("code-verify-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
        const r = await accountApi("/api/auth/customer/verify", "POST", {phone: codePhone, code: form.elements.code.value});
        customerCsrf = r.csrf_token; form.reset(); form.hidden = true;
        accountStatus.textContent = "You're signed in.";
        await loadAccount();
    } catch (e) { accountStatus.textContent = e.message; }
});
document.getElementById("account-logout").addEventListener("click", async () => {
    try { await accountApi("/api/auth/customer/logout", "POST"); } catch (e) { /* already signed out */ }
    showAccountSignedOut(); accountStatus.textContent = "Signed out.";
});
document.getElementById("address-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
        await accountApi("/api/account/addresses", "POST", Object.fromEntries(new FormData(form).entries()));
        form.reset(); accountStatus.textContent = "Address saved."; await loadAccount();
    } catch (e) { accountStatus.textContent = e.message; }
});
savedAddressSelect.addEventListener("change", () => {
    if (savedAddressSelect.value) document.getElementById("checkout-form").elements.address.value = savedAddressSelect.value;
});

refreshCart();
loadWishlist();
checkCustomerSession();

loadFilterOptions();
loadPaymentOptions();
loadAllProducts().catch(e => setStatus(e.message));
