// Pay page opened from a WhatsApp payment link: /pay.html?order=FS...&token=...
const params = new URLSearchParams(location.search);
const orderNumber = params.get("order") || "";
const token = params.get("token") || "";
const summary = document.getElementById("pay-summary");
const statusBox = document.getElementById("pay-status");
const payButton = document.getElementById("pay-button");

async function readJson(response) {
  const data = await response.json().catch(() => ({detail: "Invalid server response"}));
  if (!response.ok) throw new Error(data.detail || "Request failed");
  return data;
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

async function fetchOptions() {
  const query = new URLSearchParams({token});
  return readJson(await fetch(`/api/payments/${encodeURIComponent(orderNumber)}/link-options?${query}`));
}

async function pay() {
  payButton.disabled = true;
  statusBox.textContent = "";
  try {
    const payment = await fetchOptions();
    await loadRazorpayScript();
    const checkout = new window.Razorpay({
      key: payment.key_id, order_id: payment.razorpay_order_id, amount: payment.amount,
      currency: payment.currency, name: payment.name, description: payment.description,
      prefill: payment.prefill,
      handler: async response => {
        statusBox.textContent = "Confirming your payment...";
        try {
          const result = await readJson(await fetch("/api/payments/verify", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({order_number: orderNumber, ...response})
          }));
          payButton.hidden = true;
          statusBox.textContent = result.payment_status === "paid"
            ? `Payment received. Order ${orderNumber} is confirmed. You can close this page.`
            : `Payment received, but the order could not be filled. The shop will refund you.`;
        } catch (e) {
          statusBox.textContent = `We could not confirm the payment yet (${e.message}). ` +
            "If money was taken, the order is confirmed automatically within a few minutes.";
        }
      },
      modal: {ondismiss: () => { payButton.disabled = false; statusBox.textContent = "Payment not completed."; }}
    });
    checkout.on("payment.failed", r => { payButton.disabled = false; statusBox.textContent = r.error?.description || "Payment failed."; });
    checkout.open();
  } catch (e) {
    statusBox.textContent = e.message;
    payButton.disabled = false;
  }
}

(async () => {
  if (!orderNumber || !token) { summary.textContent = "This payment link is incomplete."; return; }
  try {
    const payment = await fetchOptions();
    summary.textContent = `Order ${payment.order_number} · Total ₹${payment.total}. ` +
      "Pay with UPI, card or netbanking.";
    document.getElementById("pay-test-note").hidden = !payment.key_id.startsWith("rzp_test_");
    payButton.hidden = false;
    payButton.addEventListener("click", pay);
  } catch (e) {
    summary.textContent = e.message;
  }
})();
